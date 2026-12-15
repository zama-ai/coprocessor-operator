"""Read-only checks for the draft static-auth values. Run once per workload identity."""

import argparse
import os
import re
import socket
import ssl
import subprocess
import tempfile
from urllib.parse import unquote_to_bytes


LOGIN = """
SELECT current_database() = :'database' AND current_user = :'login'
  AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
  AND NOT pg_is_in_recovery() AND has_schema_privilege('public', 'USAGE')
  AND (SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid())
FROM pg_roles WHERE rolname = current_user;
"""
CORE = """
SELECT current_setting('server_version_num')::int >= 160000
  AND NOT has_database_privilege(current_database(), 'CREATE')
  AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = current_user::regrole)
  AND has_schema_privilege('public', 'CREATE');
"""
SCHEMA = {
    'fresh-core': "SELECT NOT EXISTS (SELECT FROM pg_tables WHERE schemaname = 'public');",
    'core': """
        SELECT count(*) = 3 AND bool_and(success) FROM public._sqlx_migrations
          WHERE version IN (20260224175428, 20260827120000, 20260922000000);
        SELECT chain_id, block_hash, status FROM public.blocks LIMIT 0;
        SELECT chain_id, consumer_id, filter_type FROM public.filters WHERE filter_type = 'FINAL' LIMIT 0;
        SELECT chain_id, block_number, block_hash FROM public.final_blocks LIMIT 0;
        SELECT chain_id, catchup_id, covered, fanned_end FROM public.catchup_requests LIMIT 0;
        SELECT to_regclass('public.idx_blocks_unique_canonical_per_number') IS NOT NULL
          AND to_regclass('public.idx_filters_unique_chain_consumer_from_to_type') IS NOT NULL
          AND to_regclass('public.idx_final_blocks_unique_chain_number') IS NOT NULL;
    """,
    'consumer': """
        SELECT count(*) = 3 AND bool_and(success) FROM public._sqlx_migrations
          WHERE version IN (20260512121000, 20261015120000, 20261103120000);
        SELECT chain_id, block_hash, stats_processed FROM public.host_chain_consumer_blocks LIMIT 0;
        SELECT chain_id, consumer_id, block_start, block_end, observed_head, failure_reason,
               request_pending, cancel_pending, owner_id, lease_until FROM public.host_consumer_catchups LIMIT 0;
        SELECT to_regclass('public.host_consumer_catchups_ongoing_request') IS NOT NULL
          AND bool_and(has_table_privilege(tbl, priv))
          FROM unnest(ARRAY['public.host_chain_consumer_blocks','public.host_consumer_catchups']) AS t(tbl)
          CROSS JOIN unnest(ARRAY['INSERT','UPDATE']) AS p(priv);
    """,
}


def required(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SystemExit(f'Missing {name}')
    return value


def check_database(mode: str) -> None:
    core = mode != 'consumer'
    db = 'listener' if core else 'coprocessor'
    endpoint = required('LISTENER_DATABASE_ENDPOINT' if core else 'DATABASE_ENDPOINT')
    url = required('APP_DATABASE__DB_URL' if core else 'DATABASE_URL')
    password = required('APP_DATABASE__DB_PASSWORD' if core else 'PGPASSWORD')
    if not re.fullmatch(r'[a-zA-Z0-9.-]+:[0-9]{1,5}', endpoint) or url != (
        f'postgresql://{db}_user@{endpoint}/{db}?sslmode=verify-full'
    ):
        raise SystemExit('Unexpected database URL, account, endpoint or TLS mode')
    host, port = endpoint.split(':')
    # SQLx accepts inline PEM. libpq needs it in a file.
    with tempfile.NamedTemporaryFile(mode='w') as ca:
        ca.write(required('PGSSLROOTCERT'))
        ca.flush()
        env = dict(PATH=os.environ['PATH'], PGHOST=host, PGPORT=port, PGDATABASE=db,
                   PGUSER=f'{db}_user', PGPASSWORD=password, PGCONNECT_TIMEOUT='8',
                   PGSSLMODE='verify-full', PGSSLROOTCERT=ca.name,
                   PGOPTIONS='-c default_transaction_read_only=on -c search_path=pg_catalog')
        sql = LOGIN + (CORE if core else '') + SCHEMA[mode]
        result = subprocess.run(
            ['psql', '-XwqAt', '-v', 'ON_ERROR_STOP=1', '-v', f'database={db}', '-v', f'login={db}_user'],
            env=env, input=sql, text=True, capture_output=True, timeout=20,
        )
    expected = {'fresh-core': 3, 'core': 4, 'consumer': 3}
    if result.returncode or result.stdout.splitlines() != ['t'] * expected[mode]:
        raise SystemExit(f'{mode}: check DB TLS, login, grants and migration state')


def check_broker(mode: str) -> None:
    url = required('BROKER_URL' if mode == 'consumer' else 'APP_BROKER__BROKER_URL')
    match = re.fullmatch(r'rediss://:((?:[A-Za-z0-9._~-]|%[0-9a-fA-F]{2})+)@([A-Za-z0-9.-]+):([0-9]{1,5})/?', url)
    if not match:
        raise SystemExit('Expected TLS primary endpoint with percent-encoded static token')
    token, host, port = match.groups()
    password = unquote_to_bytes(token)
    context = ssl.create_default_context()
    with socket.create_connection((host, int(port)), timeout=8) as tcp, \
            context.wrap_socket(tcp, server_hostname=host) as conn, conn.makefile('rb') as reply:
        conn.sendall(b'PING\r\n')
        if not reply.readline(1024).startswith(b'-NOAUTH '):
            raise SystemExit('Expected unauthenticated broker PING to be denied')
        # RESP bulk strings keep the decoded token out of argv and command syntax.
        conn.sendall(b'*2\r\n$4\r\nAUTH\r\n$%d\r\n%s\r\n' % (len(password), password))
        if reply.readline(1024) != b'+OK\r\n':
            raise SystemExit('Broker authentication failed')
        conn.sendall(b'PING\r\n')
        if reply.readline(1024) != b'+PONG\r\n':
            raise SystemExit('Authenticated broker PING failed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=SCHEMA)
    mode = parser.parse_args().mode
    for check in (check_database, check_broker):
        try:
            check(mode)
        except (OSError, ValueError, OverflowError, subprocess.TimeoutExpired):
            # Never include the raw exception, connection strings or server replies.
            raise SystemExit(f'{check.__name__} failed: check tooling, endpoint and TLS trust') from None
        print(f'{mode}: {check.__name__} passed')

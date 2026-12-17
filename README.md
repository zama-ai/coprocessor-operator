# Zama Coprocessor Operator Tooling

This repo contains Helm charts and scripts to deploy a Zama Coprocessor node on EKS, including:

* RDS PostgreSQL user provisioning
* EKS secret provisioning
* Coprocessor Helm releases
* Coprocessor infrastructure checks

## Requirements

* EKS cluster following base requirements
* [Zama Coprocessor Terraform Modules](https://github.com/zama-ai/terraform-coprocessor-modules)

## Charts

* [coprocessor-operator-check](charts/coprocessor-operator-check/)
* [coprocessor-rds-postgres-jobs](charts/coprocessor-rds-postgres-jobs/)

## RDS IAM authentication

On testnet, the coprocessor services log in to RDS as `coprocessor_user` with IAM tokens instead of a password. Mainnet values still use the password. To switch an existing testnet deployment:

1. Upgrade `terraform-coprocessor-modules` to a release with RDS IAM support, set `k8s_coprocessor_deps.rds_iam_auth.enabled = true`, and apply. This creates the IAM roles and ServiceAccounts, and adds `DATABASE_RDS_HOSTNAME` and `AWS_REGION` to `coprocessor-config`. No login changes yet.
2. In the cutover window, uninstall every coprocessor release (workers, gw-coprocessor, listeners) and confirm no `coprocessor_user` sessions remain.
3. Run `coprocessor-db-iam-cutover` in the `coproc-admin` namespace with `helm-values/utils/rds-coprocessor-db-iam-cutover.yaml`. It grants `rds_iam` to `coprocessor_user` and removes the master user's membership in it. Require `master password login OK` in its logs.
4. Redeploy db-migration, then the workers, gw-coprocessor and listeners, with this repository's `helm-values/testnet/coprocessor/` values. With Argo CD, delete the existing db-migration Job first: its name is fixed, so the sync otherwise fails with `field is immutable`. Check that pods connect and `pg_stat_activity` shows `coprocessor_user` sessions.

Keep the `coprocessor-user-rds-credentials` Secrets: `rds-user-creation.yaml` and `coprocessor-operator-check` still read them. Once `coprocessor_user` uses IAM, `rds-user-creation.yaml` skips its password and schema grants.

## License

This software is distributed under the **BSD-3-Clause-Clear** license. Read [this](LICENSE) for more details.

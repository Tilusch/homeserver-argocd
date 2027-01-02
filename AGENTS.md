# Working on homeserver-argocd

This repository is retained for rollback. Use [Tilusch/homeserver/argocd](https://github.com/Tilusch/homeserver/tree/main/argocd) and [the Application manifests](https://github.com/Tilusch/homeserver/tree/main/apps) for platform changes and follow the active repository’s `AGENTS.md`. Edit this copy only for explicitly requested rollback maintenance.

## Before editing

- Create a fresh branch from `main` using GitVersion naming conventions (e.g. `feature/<name>` or `hotfix/<name>`).
- State what should work, how to check it and which rendered resources may change. Include a failure case for a bug fix.
- Keep the Application sources in sync with [the integration checks](https://github.com/Tilusch/homeserver-ci/blob/main/rules/integrations.py) in `homeserver-ci`. Check each referenced repo and chart path before changing an Application. Review automatic pruning and game PVC retention.
- Prefer native features and maintained tools. Use configuration where possible. Add custom code only for a real gap, explain it in the PR and test the behavior.

## Chart and access rules

- Prefer a maintained chart with an exact dependency version and committed lockfile. Keep overrides in values files. Argo CD Applications only point to them.
- Share repeated templates in a library chart. Keep app-specific files under the chart's `files/` directory. Use Helm schemas for settings we own.
- Reserve enough resources through requests. Never set CPU limits. A memory limit needs its own README row explaining the runtime or known growth problem.
- Never commit Secrets or credentials. Reference an existing Secret and document its name and required keys. Agents and sandboxes get no access to Secrets.
- Scope RBAC to named API groups, resources and verbs. Never use wildcards. Prefer a namespaced Role and grant cluster-wide access only when necessary.
- Document installation and the reason for each setting in the README. Group related values. Use `?` for unknown reasons. Report one-time migrations in the PR. Keep YAML readable and comments useful.

## Verification and delivery

- Follow the [local verification steps](https://github.com/Tilusch/homeserver-ci#local-verification) to fetch and review the `homeserver-ci` commit pinned in `.github/workflows/helm-template.yaml` and set `checker` to its checkout. Set it again in every new shell.
- Review the workflow commands, tests and mise configuration before trusting them. Run these commands from the repo root.

```bash
mise trust "$checker/rules/mise.toml"
git fetch origin main
mise -C "$checker/rules" run --locked verify
```

- Inspect the rendered comparison. Use `EXPECTED_DIFF=none` for changes that should leave manifests untouched. On `feature/*` PRs opened through a user account, the `Rendered diff` line is optional. Other agent PRs must include exactly one declaration. CI checks any supplied `none`, `versions` or object expectation, e.g. `Rendered diff: Deployment web`. Field pointers are optional.
- Open a PR and report test results and any live checks still needed. Coding agents must never push to main, merge or deploy. The owner reviews and merges.

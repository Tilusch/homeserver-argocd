# homeserver-argocd

GitOps root for the k3s homeserver. Argo CD manages itself, and every other app, using the app-of-apps pattern.

```
apps/
  root.yaml          # app of apps: syncs everything in apps/, including itself
  argocd.yaml        # Argo CD's own Helm release (values: argocd/values.yaml)
  cert-manager.yaml  # cert-manager chart + ClusterIssuers from homeserver-cert-manager
  monitoring.yaml    # Prometheus + Grafana (Dex login) from homeserver-monitoring
  dex.yaml           # Dex, the GitHub OIDC login, from homeserver-dex
  games.yaml         # ApplicationSet: one app per game in homeserver-games
  website.yaml       # the static site from homeserver-cv
argocd/              # wrapper chart around the upstream argo-cd chart
  Chart.yaml         # pins argo-cd chart version (dependency)
  values.yaml        # values under `argo-cd:` (non-HA, Traefik ingress, Let's Encrypt cert)
.github/workflows/helm-template.yaml   # checks this chart and apps/ with the shared action
.github/workflows/renovate-lookup.yaml # calls the shared dependency lookup on PRs and nightly
```

Each component is a **wrapper Helm chart**. A `Chart.yaml` lists the upstream chart as a dependency, upstream values sit under its key in `values.yaml`, and extra manifests go in `templates/`. Each Application is a single Git source.

To add an app, put a new `Application` manifest in `apps/`, verify its chart exists on the target revision and update [the integration checks](https://github.com/Tilusch/homeserver-ci/blob/main/rules/integrations.py) in `homeserver-ci`. Review the new checker revision and pin it in the same pull request as the Application change. The root app picks it up after merge.

## Applications

Every Application syncs by itself, with `prune` and `selfHeal`. Each one except `root` and `argocd` creates its own namespace (`CreateNamespace=true`).

`games.yaml` is an ApplicationSet. It creates one Application per folder in `games/` of [homeserver-games](https://github.com/Tilusch/homeserver-games), rendered from the chart in `charts/<game>/` with the settings in `games/<game>/values.yaml`. Adding a folder adds a game.

Some Applications carry a setting of their own:

| Application | Setting | Why |
|---|---|---|
| `argocd` | `ServerSideApply=true` | Argo CD's CRDs are too large for client-side apply. |
| `monitoring` | `ServerSideApply=true` | The Prometheus Operator CRDs are too big for client-side apply. |
| `cert-manager` | `ServerSideApply=true` | Its CRDs can get too large for client-side apply. |
| `cert-manager` | `SkipDryRunOnMissingResource=true` | The ClusterIssuer CRD doesn't exist until the chart is applied. |
| `games` | `preserveResourcesOnDeletion: true`, no finalizer | Removing a game's folder deletes its Application but keeps its resources. |

## Values

`argocd/values.yaml` only sets what differs from the defaults of the argo-cd chart. Each value has a row here that says why it is set:

| `argocd/values.yaml` | Why it is set |
|---|---|
| `argo-cd.global.domain` | The hostname Argo CD is served at. The chart uses it for the ingress host and for Argo CD's own URL. |
| `argo-cd.configs.params."server.insecure"` | Traefik terminates TLS, so argocd-server serves plain HTTP behind it. |
| `argo-cd.configs.cm."application.resourceTrackingMethod"` | ? Tracks which resources belong to an Application by annotation, not by label. Argo CD 3 does this by default, so the line only pins it. |
| `argo-cd.configs.cm."oidc.config"` | Sign-in goes through the standalone Dex at `https://dex.tilheini.ch`, as client `argocd`. The client secret comes from the `argocd-oidc` Secret, key `clientSecret`, see [GitHub login (Dex)](#github-login-dex). |
| `argo-cd.configs.rbac.scopes` | Argo CD requests no `groups` scope from Dex, so permissions are matched on the `email` claim, not on the chart's default `groups`. |
| `argo-cd.configs.rbac."policy.csv"` | Gives the listed email address `role:admin`. Everyone else who signs in has no permissions. |
| `argo-cd.server.ingress` | Serves the UI at the domain through Traefik, with a Let's Encrypt certificate from the `letsencrypt-prod` ClusterIssuer. |
| `argo-cd.dex.enabled` | The bundled Dex is off: Argo CD logs in through the standalone Dex (see `oidc.config`). |

A `?` marks an unknown reason. Missing explanations are reminders. A memory limit always needs a reason on its own row.

Nothing is set for high availability. The chart's defaults already run one replica of each component, without redis-ha and without autoscaling.

## Rules

Read [AGENTS.md](AGENTS.md) before editing. State the expected change and how to check it. The [shared checks](https://github.com/Tilusch/homeserver-ci#rules) run here against the actual Argo CD chart and Applications. Add regression tests for new rules in `homeserver-ci`, where the checker tests and end-to-end fixtures run.

Helm checks dependencies, subcharts and `values.schema.json` during lint and rendering. Wrapper schemas check the dependency names and our own settings. Upstream charts keep responsibility for their internal options. yamllint checks duplicate keys and block mappings in plain YAML. Comments are fine. Helm handles templates.

The source check rejects floating dependencies, inline Argo CD settings, committed Secret manifests and CPU limits. Keep resource limits in values files. Each exception needs a README reason for its exact path. Other missing explanations are reminders, and a group can describe a whole subtree. Upstream charts may generate Secrets and limits.

Each repo checks its chart path and rendered configuration against [the integration checks](https://github.com/Tilusch/homeserver-ci/blob/main/rules/integrations.py) at its pinned revision.

- Argo CD checks the app sources, revisions and chart paths, including the game directory mapping. Verify the actual remote branch when changing a source. PR checks use local files and never need a cluster login.
- Dex and its consumers check client IDs, callbacks and sign-in URLs. Grafana's default datasource must reach the HTTP port of a rendered Prometheus Service.
- cert-manager checks both ACME endpoints. The public Ingresses check the production issuer and expected host.
- Games compare the rendered mod pack with the values and check requested changes by mod ID. The website's separate build job tests the running container.

CI checks the source, scans Git history with gitleaks, and validates the rendered manifests. It stops before running the comparison or posting a report if the scan fails. Rotate real credentials immediately. For a false positive, review the reported fingerprint before adding it to `.gitleaksignore`.

Kubeconform validates each object against the Kubernetes schemas, the CRDs in the render, or the public CRD catalog. The CRD definitions themselves are skipped. A missing schema for another kind, incomplete results or a validator error fails the job.

### Expected changes

Every pull request gets a comparison with the base commit recorded in its event. The job summary and PR comment show removed values with `-` and added values with `+`. Secret contents stay hidden. Check the commit listed in the comment. A failed render or comparison fails the job.

For a human PR the declaration is optional. Agents must add one line to the description, including on GitVersion branches such as `feature/<name>` and `hotfix/<name>`. A GitVersion branch name alone does not identify an agent. CI requires it on `codex/`, `claude/` and `agent/` branches and PRs with the Claude Code generator footer, including PRs opened through a personal account. Editing the description reruns CI.

- `Rendered diff: none` requires identical objects, ignoring comments and mapping order.
- `Rendered diff: versions` allows only the version updates and CRD help text described below.
- `Rendered diff: Deployment web, ConfigMap settings` checks exactly which objects changed, appeared or disappeared. Include the namespace when names are ambiguous.
- `Rendered diff: Deployment site/web /spec/replicas, ConfigMap settings` also checks that only the replica count changed on the Deployment. If you supply [JSON pointers](https://www.rfc-editor.org/rfc/rfc6901), list every changed path for that object, separated by spaces. Copy the paths from the report. A slash inside a key becomes `~1`, a tilde becomes `~0`, and spaces and commas become `%20` and `%2C`.

Bots and `renovate/` branches default to `versions` and can only declare `versions` or `none`. Renovate decides which upgrades may merge automatically. The comparison allows changes to the following fields on existing objects.

- Numeric version tags, commit tags or digests of the same container image, the `chart`, `helm.sh/chart` and `app.kubernetes.io/version` labels, and hexadecimal `checksum/` annotations.
- Image references in the Deployment flags `--acme-http01-solver-image`, `--prometheus-config-reloader` and `--thanos-default-base-image`, with the flag and image repository unchanged.
- The image tag or digest and version of a `monitoring.coreos.com/v1` Prometheus resource.
- A numeric `major.minor.patch` change to `GAME_VERSION` in the `vintage-story` Deployment's `server` container on the stable branch. Game updates still require a manual merge.
- Changes to existing help text in the OpenAPI schema of a v1 CRD. Validation, defaults and examples still require human review.

For same-repository PRs opened by `renovate[bot]` on `renovate/` branches, a broader diff requires manual review. Check the diff for the current commit before merging. Only the version policy can be sent for review. Explicit `none`, invalid declarations, other bots and agent checks stay strict.

Keep `template` required and `renovate-automerge` optional. The latter fails on broader changes or missing eligibility. Set `platformAutomerge: false` so Renovate checks all jobs before merging. The package rules still decide which upgrades qualify. Only enable `renovate-review` when both the optional job and this Renovate setting are in place. Other callers keep the strict behavior.

Only the separate report job in this workflow gets `pull-requests: write`. Sticky Pull Request Comment maintains one report without a checkout. For read-only tokens or long reports, read the comparison in the template job summary.

### Local verification

From the repository root, follow the [shared verification instructions](https://github.com/Tilusch/homeserver-ci#local-verification) to fetch the exact `homeserver-ci` commit pinned in `.github/workflows/helm-template.yaml`. Set `checker` to the absolute path of that checkout. Inspect the workflow's `prepare` and `render` commands and tests before running them with your local permissions. Use a disposable environment for unfamiliar branches.

After reviewing the checker, trust its configuration once. Refresh the base before each run. The command shows the diff. To assert an expectation locally, prefix it with `EXPECTED_DIFF=none` or `EXPECTED_DIFF=versions`. Use `EXPECTED_DIFF="Deployment web"` to require a change to just that object.

```bash
mise trust "$checker/rules/mise.toml"
git fetch origin main
mise -C "$checker/rules" run --locked verify
```

The task uses actionlint, Gitleaks, Helm, the source checks, kubeconform and the rendered comparison. It reads the same chart commands as CI and uses uv for Python dependencies. Helm reads the repository URLs in each wrapper's `Chart.yaml`. The Argo CD render includes the seven files in `apps/`. Set `BASE_SHA` to a full commit ID to override `origin/main`. Run the separate [service checks](#check) after sync.

### Checking ineffective overrides

[deadvalues](https://github.com/guarnz/deadvalues) is optional. Run it against one resolved dependency at a time, for example from homeserver-monitoring after local verification.

```bash
values=$(mktemp)
yq '.grafana' values.yaml > "$values"
mise x github:guarnz/deadvalues@0.1.9 -- deadvalues check \
  --chart charts/grafana-*.tgz -f "$values" --release monitoring -n monitoring --fail-on none
rm -f "$values"
```

Use the dependency's own values because the wrapper already includes our overrides. Inspect any reported keys before deleting them. Chart conditions, cluster lookups and wrapper logic can affect the result.

### Renovate lookup

The [local workflow](.github/workflows/renovate-lookup.yaml) calls the [shared lookup](https://github.com/Tilusch/homeserver-ci#renovate-lookup) when a PR changes `argocd/Chart.*`, `renovate.json` or a workflow, and daily at 02:37 UTC. It uses read-only access, opens no PRs and leaves the Monday update window unchanged. The shared CI repository checks the installer digest and tool versions.

The lookup fails on dependency warnings, lookup errors, missing GitHub authentication or an empty result. Zero available updates is fine. Use **Actions → Renovate lookup → Run workflow** to retry it independently of the chart checks.

### Protecting main

The [GitHub ruleset](https://github.com/Tilusch/homeserver-ci/blob/main/.github/rulesets/main.json) requires a PR and a passing `template` check from GitHub Actions. It has no bypasses and requires no second reviewer. Committing the file alone has no effect.

An owner can import the JSON under **Settings → Rules → Rulesets** or run the following once with an administrator's GitHub CLI login after [fetching the checker](#local-verification). Omit any repos where this rule already exists.

```bash
for repo in argocd cert-manager ci dex games monitoring; do
  gh api --method POST "repos/Tilusch/homeserver-$repo/rulesets" \
    --input "$checker/.github/rulesets/main.json" --jq '[.name, .enforcement] | @tsv' || break
done
```

Keep this ruleset off homeserver-cv while its tested tag update uses `GITHUB_TOKEN` to push to main. To protect that repo without a second merge, first give only the tag job a dedicated GitHub App identity. Then require `template` and `build` with a bypass restricted to that App. Avoid exempting all of GitHub Actions.

For stronger separation, give coding agents access to a fork and read access to the upstream repo. Keep merge and administration permissions with the owner. Branch names and PR footers are conventions. GitHub cannot distinguish an unmarked agent using the owner's account.

### Shared action

[homeserver-ci](https://github.com/Tilusch/homeserver-ci) provides the checker action, report workflow and Renovate lookup. This repository owns the chart and the commands in [.github/workflows/helm-template.yaml](.github/workflows/helm-template.yaml). The checker renders the Argo CD release with its CRDs and every Application manifest in `apps/`.

The other consumers keep their render commands in `.github/workflows/helm-template.yaml`.

| Repo | What `render` prints |
| --- | --- |
| [homeserver-monitoring](https://github.com/Tilusch/homeserver-monitoring) | the chart, CRDs included |
| [homeserver-dex](https://github.com/Tilusch/homeserver-dex) | the Dex chart used by `apps/dex.yaml` |
| [homeserver-cert-manager](https://github.com/Tilusch/homeserver-cert-manager) | the chart, CRDs included |
| [homeserver-games](https://github.com/Tilusch/homeserver-games) | every chart under `games/` |
| [homeserver-cv](https://github.com/Tilusch/homeserver-cv) | the chart in `chart/` |

Follow the [shared maintenance steps](https://github.com/Tilusch/homeserver-ci#maintaining-the-shared-checks) for changes to the checks or their tools. Keep application-specific guidance in each repository's `AGENTS.md`.

Review the proposed commit on `homeserver-ci`'s `main` branch before approving a pin update in the Dependency Dashboard. The checker and report workflow in `helm-template.yaml` and the lookup in `renovate-lookup.yaml` must all use the same full commit SHA with a trailing `# main` comment. Renovate cannot automatically merge these updates or upgrades to Argo CD itself. Verify a pin-only update with `Rendered diff: none`.

```bash
grep 'uses: Tilusch/homeserver-ci/' .github/workflows/*.yaml
```

## Bootstrap (one time)

Prerequisites: this repo and every repo an Application in `apps/` points at are pushed to GitHub under `Tilusch`, on branch `main`. `argocd.tilheini.ch` resolves to the server (the wildcard record covers it). Port 80 is reachable from the internet so Let's Encrypt can validate.

1. Install Argo CD once from the wrapper chart. This is the same chart the `argocd` Application uses later:

   ```bash
   helm dependency update argocd
   ```
   ```bash
   helm install argocd ./argocd -n argocd --create-namespace
   ```

   Commit the generated `argocd/Chart.lock`. Don't commit `argocd/charts/*.tgz`, which `.gitignore` already excludes.

2. **Private repos only:** give Argo CD read access to the repos. Create a fine-grained GitHub token with read-only **Contents** access to those repos. Store it as a credential template that covers every repo under `https://github.com/Tilusch`. It stays out of Git:

   ```bash
   kubectl -n argocd create secret generic github-tilusch \
     --from-literal=type=git \
     --from-literal=url=https://github.com/Tilusch \
     --from-literal=username=x-access-token \
     --from-literal=password=<YOUR_TOKEN>
   ```
   ```bash
   kubectl -n argocd label secret github-tilusch argocd.argoproj.io/secret-type=repo-creds
   ```

3. Hand control to Git:

   ```bash
   kubectl apply -f apps/root.yaml
   ```

   From now on, `root` syncs `apps/`. The `argocd` Application adopts the Helm-installed release, and `cert-manager` installs the chart and the ClusterIssuers.

4. Optional: Argo CD now owns the release, so delete the leftover Helm bookkeeping so `helm` no longer thinks it does:

   ```bash
   kubectl -n argocd delete secret -l owner=helm,name=argocd
   ```

## Log in

```bash
kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d; echo
```

Open https://argocd.tilheini.ch and log in as `admin`. After changing the password, delete `argocd-initial-admin-secret`.

## GitHub login (Dex)

Argo CD logs in through the standalone Dex in [homeserver-dex](https://github.com/Tilusch/homeserver-dex) at `https://dex.tilheini.ch`. The email address in `configs.rbac.policy.csv` in `argocd/values.yaml` is mapped to `role:admin`. It has to be the primary email of the GitHub account. Dex only lets members of the GitHub organisation `jonesextra` sign in, and any other member gets in but has no permissions.

Argo CD needs the client secret it shares with Dex. Use the same value as `ARGOCD_CLIENT_SECRET` in `dex-secrets`:

```bash
kubectl -n argocd create secret generic argocd-oidc \
  --from-literal=clientSecret="$(kubectl -n dex get secret dex-secrets -o jsonpath='{.data.ARGOCD_CLIENT_SECRET}' | base64 -d)"
```
```bash
kubectl -n argocd label secret argocd-oidc app.kubernetes.io/part-of=argocd
```

Argo CD only reads Secrets that carry the `part-of=argocd` label.

To give more people access, add lines to `configs.rbac.policy.csv`, for example `g, someone@example.com, role:readonly`.

## Check

Check the affected service before and after a rollout. Set `checker` to the reviewed checkout from [local verification](#local-verification). Match the `REVISION` in the first command to the intended commit. A healthy old release can still pass every HTTP check.

```bash
kubectl -n argocd get applications -o custom-columns=NAME:.metadata.name,REVISION:.status.sync.revision,SYNC:.status.sync.status,HEALTH:.status.health.status
mise -C "$checker/rules" run --locked smoke
```

Hurl sends five unauthenticated HTTPS requests. Run it manually from a reviewed checkout. Add `-- --report-junit "$PWD/smoke.xml"` to record pass/fail and timings per service. Keep that evidence with the revision, the user action you checked and any regression. PR jobs never probe the live services.

| What a user does | Automated signal | What to confirm after sync |
|---|---|---|
| Open the website | The health probe returns `ok` and the homepage serves HTML with the expected title | Open the changed page and check the expected content. |
| Sign in to Argo CD | Argo CD answers `/healthz` and Dex publishes the intended issuer and login endpoints | Sign in with GitHub and open an Application. |
| Inspect monitoring | Grafana reports a healthy database | Open the affected dashboard and check for fresh samples. |
| Reach a service over TLS | Hurl verifies the four HTTPS hosts | Check both ClusterIssuers and the affected certificate below. |
| Join a game | Run `kubectl -n <game> rollout status deployment/<game>` for the affected server | Join with a client and check that the expected world and mods load. |

```bash
kubectl -n argocd get applications
```
```bash
kubectl get clusterissuer
```
```bash
kubectl -n argocd get certificate argocd-server-tls
```

All Applications should be `Synced` / `Healthy`, both issuers `READY=True`, and the certificate `READY=True`. If the certificate is stuck, run `kubectl get challenges -A` and `kubectl describe challenge -A`. The usual cause is port 80 being blocked.

## Upgrading

Bump the dependency `version` in the component's `Chart.yaml`, run `helm dependency update`, then commit `Chart.yaml` and `Chart.lock`. To preview the change, run `helm template`:

```bash
helm template argocd ./argocd -n argocd
```

Each version of the argo-cd chart ships one version of Argo CD, its `appVersion`:

```bash
helm show chart argo-cd --repo https://argoproj.github.io/argo-helm --version <chart version>
```

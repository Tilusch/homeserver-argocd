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
rules/
  check.py           # checks the rules a program can decide, see Rules
  .yamllint.yaml     # rules for nonempty inline mappings and duplicate keys
  secrets.sh         # scans the Git history with Gitleaks
  gitleaks.tmpl      # redacted findings and GitHub annotations
  verify.sh          # renders the manifests, validates them (kubeconform), compares them with the base
  schema_check.py    # turns the rendered CRDs into schemas and reports what kubeconform found
  render_diff.py     # compares the rendered manifests of a pull request with its base and with what its description declares
  rendered.py        # reads rendered manifests for the two programs above
  tools.sh           # the pinned versions of gitleaks and kubeconform
  selftest.sh        # proves in CI that both tools fail on a broken manifest and on a leaked token (fixtures/)
  test_*.py          # the tests of the Python programs
  requirements.txt   # pins PyYAML and yamllint
  action.yml         # lets the workflows of every homeserver repo run all of it
.github/workflows/helm-template.yaml   # CI: lints and renders the chart, runs the rule check
.github/workflows/report.yaml          # updates the bot's report without checking out PR code
```

Each component is a **wrapper Helm chart**. A `Chart.yaml` lists the upstream chart as a dependency, upstream values sit under its key in `values.yaml`, and extra manifests go in `templates/`. Each Application is a single Git source.

To add an app, put a new `Application` manifest in `apps/`, then open a pull request. The root app picks it up after merge.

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

A row that starts with `?` says what the value does, because nothing records why it is set. The check lets such a row pass and lists it as a warning until somebody fills in the reason.

Nothing is set for high availability. The chart's defaults already run one replica of each component, without redis-ha and without autoscaling.

## Rules

Read [AGENTS.md](AGENTS.md) before editing. Run `python3 rules/check.py --list` to see the checks. Add tests for each new rule and run `python3 -B -m unittest discover -s rules`.

Use existing tools first. Helm lints dependencies with `--with-subcharts`. The checker uses yamllint for mapping style and plain YAML duplicate keys. Helm branches can repeat keys in mutually exclusive blocks. The checker handles template syntax, chart defaults across nested dependencies, README coverage and the expected rendered changes. It checks for Secret manifests in source because upstream charts can generate their own Secrets.

CI checks the source, scans Git history with gitleaks, and validates the rendered manifests. It stops before running the comparison or posting a report if the scan fails. Rotate real credentials immediately. For a false positive, review the reported fingerprint before adding it to `.gitleaksignore`.

Kubeconform validates each object against the Kubernetes schemas, the CRDs in the render, or the public CRD catalog. The CRD definitions themselves are skipped. A missing schema for another kind, incomplete results or a validator error fails the job.

### Expected changes

Include one line in the pull request description. Editing the description reruns CI.

- `Rendered diff: none` requires identical objects, ignoring comments and mapping order.
- `Rendered diff: versions` also allows changes to numeric version tags, commit tags or digests of the same container image, the `helm.sh/chart` and `app.kubernetes.io/version` labels, and hexadecimal `checksum/` annotations. Changes to arguments, resource requests, addresses or arbitrary configuration require review.
- `Rendered diff: Deployment web, ConfigMap settings` requires exactly those objects to differ. Qualify names with their namespace when needed. Review the changed fields within each object separately.

Bot accounts and `renovate/` branches default to `versions` and may only declare `versions` or `none`. Put intentional changes outside that scope in a separate human-reviewed pull request.

CI compares against the base commit recorded in the event. If either render or the comparison fails, the job fails. The job summary and pull request comment show object names and changed field paths. Render locally to inspect the values. Check the commit listed in the comment before relying on it.

Only the separate report job gets `pull-requests: write`. It uses Find Comment to locate a report left by the previous checker and Sticky Pull Request Comment to maintain one report. For read-only tokens or long reports, read the full comparison in the template job summary.

### Local verification

Use Bash, Git, Helm, Python 3 and Mike Farah's yq v4. Install kubeconform and Gitleaks locally, or let the scripts download the Linux x86-64 releases and check their SHA-256 hashes. CI always checks the downloads. On a trusted branch, inspect the workflow's `render` commands before running them. The same commands run in the working tree and at the base commit.

From any of the six repository roots, fetch the intended base and select the checker. For a consumer, use a temporary checkout of its exact pin. The Argo CD repo uses its working copy.

```bash
git fetch origin main
workflow=.github/workflows/helm-template.yaml
checker="$PWD"
action=$(yq -r '.jobs.template.steps[] | select(.id == "checks") | .uses' "$workflow")
if [[ "$action" == *@* ]]; then
  pin=${action##*@}
  checker=$(mktemp -d)
  git init -q "$checker"
  git -C "$checker" fetch --depth=1 https://github.com/Tilusch/homeserver-argocd.git "$pin"
  git -C "$checker" checkout -q --detach "$pin"
fi
```

Install the requirements in your Python environment. Add the chart repositories from the workflow's `Add chart repositories` step if it has one. Set `EXPECTED_DIFF` to the change you intend, for example `none` for a documentation edit.

```bash
python3 -m pip install -r "$checker/rules/requirements.txt"
export RENDER="$(yq -r '.jobs.template.steps[] | select(.name == "Check the rules") | .with.render' "$workflow")"
BASE_SHA="$(git rev-parse origin/main)" EXPECTED_DIFF=none bash "$checker/rules/verify.sh"
python3 -B "$checker/rules/check.py" --require-dependencies
bash "$checker/rules/secrets.sh"
```

The render builds the chart dependencies and includes the seven Applications and ApplicationSets in `apps/` for Argo CD. Without `BASE_SHA`, local verification only validates the current render. Run the lint and project tests from the workflow before opening the pull request.

### Shared action

The other homeserver repos run the same checks. `rules/action.yml` makes them one step in their workflows, pinned to one commit of this repo. `render` holds the commands that print that repo's manifests:

```yaml
- uses: Tilusch/homeserver-argocd/rules@<commit>
  with:
    render: |
      helm dependency build . > /dev/null
      helm template dex . -n dex
```

These repos use it, each in `.github/workflows/helm-template.yaml`:

| Repo | What `render` prints |
| --- | --- |
| [homeserver-monitoring](https://github.com/Tilusch/homeserver-monitoring) | the chart, CRDs included |
| [homeserver-dex](https://github.com/Tilusch/homeserver-dex) | the chart, CRDs included |
| [homeserver-cert-manager](https://github.com/Tilusch/homeserver-cert-manager) | the chart, CRDs included |
| [homeserver-games](https://github.com/Tilusch/homeserver-games) | every chart under `games/` |
| [homeserver-cv](https://github.com/Tilusch/homeserver-cv) | the chart in `chart/` |

The checker and the reusable report workflow use the same commit. With the repos cloned next to each other, list both pins per consumer with:

```bash
grep 'uses: Tilusch/homeserver-argocd/' ../homeserver-*/.github/workflows/helm-template.yaml
```

`AGENTS.md` is the same file in every repo. The check fails in a repo whose copy differs from the one at its pinned commit.

Renovate tracks the release versions and checksums in `rules/tools.sh` and the two report actions. These updates require review. In each consumer, `# main` tells Renovate which branch to track for both commit pins.

1. Merge the change in this repo.
2. Check the proposed commit in the consumer's Renovate dashboard before approving an update. The current tip of `main` can be older than a pin from an open pull request.
3. Review both `uses:` lines together and copy `AGENTS.md` from that commit in the same pull request. Verify that no manifests changed. For a manual update declare `Rendered diff: none`.

A repo that stays on an older commit keeps passing with the older checker. A new repo that uses the action gets a row in the table above.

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

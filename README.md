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
  secrets.sh         # scans the Git history for secrets (gitleaks), with secret_report.py
  verify.sh          # renders the manifests, validates them (kubeconform), compares them with the base
  schema_check.py    # turns the rendered CRDs into schemas and reports what kubeconform found
  render_diff.py     # compares the rendered manifests of a pull request with its base and with what its description declares
  pr_comment.py      # writes that comparison into one comment on the pull request
  rendered.py        # reads rendered manifests for the two programs above
  tools.sh           # the pinned versions of gitleaks and kubeconform
  selftest.sh        # proves in CI that both tools fail on a broken manifest and on a leaked token (fixtures/)
  test_*.py          # the tests of the Python programs
  requirements.txt   # what the Python programs need (PyYAML)
  action.yml         # lets the workflows of every homeserver repo run all of it
.github/workflows/helm-template.yaml   # CI: lints and renders the chart, runs the rule check
```

Each component is a **wrapper Helm chart**. A `Chart.yaml` lists the upstream chart as a dependency, upstream values sit under its key in `values.yaml`, and extra manifests go in `templates/`. Each Application is a single Git source.

To add an app, put a new `Application` manifest in `apps/`, then commit and push. The root app picks it up.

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

`AGENTS.md` holds the rules that need judgment. The rules a program can decide are in `rules/check.py`. It reads the YAML files, the Helm templates, the ignore files and the table above, and each finding names the file, the line and what to change.

```bash
pip install -r rules/requirements.txt
```
```bash
helm dependency build argocd
```
```bash
python3 rules/check.py
```

The check compares `argocd/values.yaml` with the defaults of the chart that `helm dependency build` downloads into `argocd/charts/`. Without that download it skips the comparison and says so.

To see the rules, run `python3 rules/check.py --list`. A new rule goes into `rules/check.py` with a test in `rules/test_check.py` and a line in `AGENTS.md`. Run the tests with:

```bash
python3 -m unittest discover -s rules
```

CI (`.github/workflows/helm-template.yaml`) runs the check and its tests on every pull request, after it has linted and rendered the chart. It first adds every chart repository from `Chart.yaml`, because `helm dependency build` only downloads from repositories that Helm knows. In CI a missing download is a failure, not a skip.

CI runs three more verifications. Each one reports in the summary of the run and as an annotation.

- **Secrets:** gitleaks scans the whole Git history. A finding fails the run. If it is real, replace the secret. If it is not one, the message names the line to add to `.gitleaksignore`.
- **Schemas:** kubeconform validates every rendered object in strict mode, so a field that does not exist fails the run. The schemas of Kubernetes come from kubeconform. The schemas of custom resources are taken from the CRDs in the rendered manifests, so they match the installed version. For a kind whose CRD is not rendered here, the public CRDs catalog is the fallback. An object with no schema anywhere is a warning. The CRD objects themselves are not validated.
- **Rendered diff:** on a pull request, the manifests are rendered twice, from the pull request and from its base. What differs goes into one comment on the pull request, which every run updates: the objects that are added, removed or changed, with a diff of each changed one. Comments and the order of keys are not compared. The workflow has the permission `pull-requests: write` for this comment and for nothing else.

The description of a pull request can say in one line what the rendered diff should be. The run then fails when it is another one:

- `Rendered diff: none`: nothing differs.
- `Rendered diff: versions`: existing objects differ only in version numbers, image tags and checksums. Nothing is added or removed.
- `Rendered diff: Deployment web, ConfigMap settings`: exactly these objects are added, removed or changed. A named object that did not change fails too, which is what a mistyped key looks like.

Without the line nothing is checked, and the comment is there to be read before merging. `AGENTS.md` tells agents to always write the line. Editing a description runs the workflow again.

A pull request that merges by itself has no reader. So one that comes from a bot account or from a `renovate/` branch is held to `versions` when its description declares nothing. Renovate also writes `Rendered diff: versions` into its own pull requests (`prBodyNotes` in `renovate.json`). An update that only moves versions passes and can merge by itself. One that does more fails and waits for a look at the diff.

With `helm`, `kubeconform` and `gitleaks` installed, the same two scripts run locally:

```bash
bash rules/secrets.sh
```
```bash
RENDER='helm template argocd ./argocd -n argocd --include-crds' bash rules/verify.sh
```

CI downloads gitleaks and kubeconform in the versions that `rules/tools.sh` pins. Renovate does not track those two yet.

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

The commit is written in one place per repo, the `uses:` line of that workflow, and in no README. With the repos cloned next to each other, this shows which commit each one runs:

```bash
grep -h 'homeserver-argocd/rules@' ../homeserver-*/.github/workflows/helm-template.yaml
```

`AGENTS.md` is the same file in every repo. The check fails in a repo whose copy differs from the one at its pinned commit.

A change to the checker or to `AGENTS.md` reaches another repo only when its commit moves. Renovate does not move it: it skips an action that is pinned to a bare commit, and the version comment that would turn the updates on is a comment. To move it:

1. Merge the change in this repo.
2. In the other repo, put the new commit of `main` into the `uses:` line and copy `AGENTS.md` from this repo, in one pull request. Its description says `Rendered diff: none`.
3. That pull request already runs the new checker, so a passing run means the repo satisfies it.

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

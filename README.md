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
```

Each component is a **wrapper Helm chart**. A `Chart.yaml` lists the upstream chart as a dependency, upstream values sit under its key in `values.yaml`, and extra manifests go in `templates/`. Each Application is a single Git source.

To add an app, put a new `Application` manifest in `apps/`, then commit and push. The root app picks it up.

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

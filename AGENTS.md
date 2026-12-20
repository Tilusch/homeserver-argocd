# Rules for writing my Helm charts

## Checked by a program

`rules/check.py` in homeserver-argocd decides these rules, and CI runs it on every pull request in every homeserver repository. Each finding names the file, the line and what to change, so fix what it reports. The README says how to run it.

- `comment`: No comments in YAML, Helm templates and ignore files except Renovate refs on pinned actions. Reasons live in README.md.
- `flow-mapping`: Mappings are written in block style. Only an empty {} stays inline.
- `key-duplicates`: No duplicate mapping keys in plain YAML.
- `flow-sequence`: An inline list stays on one line.
- `dependency-pin`: Chart dependencies are pinned to one exact version.
- `repeats-default`: No value repeats the default of the upstream chart.
- `unused-key`: No top-level values key that no chart reads.
- `unexplained-value`: Every value has a row in its README.md table that says why it is set.
- `table-row`: Every row of a README.md values table names one value that exists and says why.
- `inline-app-values`: An Argo CD Application carries no Helm values.
- `secret-manifest`: No Secret manifests in Git.
- `resource-limits`: No CPU limits. A memory limit has its own README.md row that says why.
- `agents-file`: AGENTS.md is the copy from the repository that holds the checker.

CI runs two more verifications on every pull request: it scans the Git history for secrets, and it validates the rendered manifests against the schemas of Kubernetes and of the CRDs. Both fail the run and say what to do.

When a correction recurs, first check whether an existing tool can prevent it. Add a regression test and list the check here. Use `rules/check.py` only for gaps in the available tools.

## Reuse existing tools

- Check native features and maintained tools before writing a script. Prefer configuration when it covers the required behavior.
- Keep custom code limited to the missing behavior. Explain the gap in the pull request and test that the change preserves existing safeguards.

## Structure

- Prefer a maintained upstream chart over custom templates. Custom code needs a stated reason.
- Wrap the upstream chart: declare it as a dependency in Chart.yaml, and put my settings under its key in values.yaml.
- Shared logic for several similar charts goes into a library chart. Files that belong to one app stay in that app's chart.
- Generate ConfigMaps from the chart's files/ folder instead of pasting file content into templates or values.
- Size a resource request so that it reserves what the component needs at least.
- A memory limit is the exception. Set one only where a runtime sizes itself from the limit or a server is known to balloon.

## Secrets

- No secret values in values.yaml, templates or Argo CD Application specs.
- Reference a Secret that I create by hand (existingSecret or secretKeyRef), and name it and its keys in the README.

## Permissions

- List exactly what is allowed: named API groups, resources and verbs.
- No wildcards.
- Agents and their sandboxes never get RBAC access to Secrets. Deterministic, mostly trusted tools may have it when they need it.
- Use a namespaced Role when the resources live in one namespace. Use a ClusterRole only when the access must be cluster-wide.

## Documentation

- The README covers first install and configuration: what is needed, the steps in order, and which Secrets to create.
- The README says why each value is set, in the row of that value, so that I can defend every line.
- Never invent a reason. When nothing says why a value is set, start its row with `?` and say what the value does. The check passes and reports the row, and I fill in the reason.
- One-time migration steps and development history do not go in the README. Report them back to me separately.

## Delivery

- Before changing anything, say how to verify it and what the rendered diff should show. Inspect the actual diff. A PR can optionally assert `Rendered diff: none`, `Rendered diff: versions` or the exact set of objects, for example `Rendered diff: Deployment web, ConfigMap settings`. Add JSON pointers only when checking specific fields.
- Deliver changes as a pull request on a fresh branch off main.
- Coding agents must never push to main, merge or deploy. I review and merge the PRs myself.
- Only the `homeserver-cv` build workflow may commit the website image tag directly to main. It may change only `image.tag` in `chart/values.yaml` after testing and publishing the image built from main.
- Before opening a PR, follow the README to select and review the pinned checker. From the repository root run `git fetch origin main` and `mise -C "$checker/rules" run --locked verify`. In homeserver-argocd set `checker="$PWD"`. Report what passed, what failed and what needs a live check.

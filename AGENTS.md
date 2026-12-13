# Rules for writing my Helm charts

## Structure

- Prefer a maintained upstream chart over custom templates. Custom code needs a stated reason.
- Wrap the upstream chart: declare it as a dependency in Chart.yaml with a pinned version, and put my settings under its key in values.yaml.
- Keep upstream defaults. Set only the values that differ, and never copy the upstream values.yaml.
- Shared logic for several similar charts goes into a library chart. Files that belong to one app stay in that app's chart.
- Generate ConfigMaps from the chart's files/ folder instead of pasting file content into templates or values.

## YAML style

- Write mappings in block style, one key per line.
- Never use inline { key: value } mappings.
- Empty mappings (emptyDir: {}) and short inline lists (verbs: [get, list]) are fine.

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
- One-time migration steps and development history do not go in the README. Report them back to me separately.

## Delivery

- Deliver changes as a pull request on a fresh branch off main.
- Never push to main, never merge, never deploy. I review and merge myself.
- Before opening the pull request, run helm dependency build, helm lint and helm template, and say what was run.
- Explain why each non-default value is set, so that I can defend every line.

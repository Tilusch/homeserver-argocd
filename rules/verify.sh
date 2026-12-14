#!/usr/bin/env bash
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/tools.sh"

work="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rules-render"
base="$work/base"
schemas="$work/schemas"
catalog='https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'
git worktree remove --force "$base" > /dev/null 2>&1
rm -rf "$work"
mkdir -p "$work"

comment() {
  printf '### Rendered manifests\n\n%s\n' "$1" > "$work/comment.md"
}

if ! bash -euo pipefail -c "$RENDER" > "$work/head.yaml" 2> "$work/head.log"; then
  comment "The manifests of the pull request do not render, so there is nothing to compare."
  fail "Rendered manifests" "the manifests do not render. $(tail -n 3 "$work/head.log" | tr '\n' ' ')"
fi

not_compared() {
  warn "Rendered manifests" "not compared with the base: $1"
  comment "Not compared with the base: $1"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    printf '### Rendered manifests\n\nNot compared with the base: %s\n' "$1" >> "$GITHUB_STEP_SUMMARY"
  fi
}

compare() {
  [ -n "${GITHUB_BASE_REF:-}" ] || return 0
  local depth=()
  if [ "$(git rev-parse --is-shallow-repository)" = "true" ]; then
    depth=(--depth=1)
  fi
  git fetch --quiet "${depth[@]}" origin "$GITHUB_BASE_REF" || { not_compared "the base branch could not be fetched."; return 0; }
  git worktree add --quiet --detach "$base" FETCH_HEAD || { not_compared "the base branch could not be checked out."; return 0; }
  (cd "$base" && bash -euo pipefail -c "$RENDER") > "$work/base.yaml" 2> "$work/base.log" \
    || { not_compared "the base branch does not render. $(tail -n 3 "$work/base.log" | tr '\n' ' ')"; return 0; }
  python3 -B "$here/render_diff.py" --comment "$work/comment.md" "$work/base.yaml" "$work/head.yaml"
  local code=$?
  if [ "$code" -eq 3 ]; then
    return 1
  fi
  if [ "$code" -ne 0 ]; then
    not_compared "the rendered manifests could not be read."
  fi
  return 0
}

validate() {
  tool kubeconform "https://github.com/yannh/kubeconform/releases/download/${KUBECONFORM_VERSION}/kubeconform-linux-amd64.tar.gz" \
    || fail "Schema validation" "kubeconform ${KUBECONFORM_VERSION} could not be downloaded, so the manifests were not validated."
  python3 -B "$here/schema_check.py" crds "$work/head.yaml" "$schemas" \
    || fail "Schema validation" "the CRDs in the rendered manifests could not be turned into schemas."
  "$TOOL" -strict -verbose -output json -ignore-missing-schemas -skip CustomResourceDefinition \
    -schema-location default \
    -schema-location "$schemas/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json" \
    -schema-location "$catalog" \
    "$work/head.yaml" > "$work/schema.json" 2> "$work/schema.log"
  python3 -B "$here/schema_check.py" report "$work/schema.json" \
    || exit 1
}

(compare)
compared=$?
(validate)
validated=$?
[ "$compared" -eq 0 ] && [ "$validated" -eq 0 ]

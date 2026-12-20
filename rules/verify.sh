#!/usr/bin/env bash
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

fail() {
  echo "::error title=$1::$2"
  exit 1
}

work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rules-render.XXXXXXXX")" || exit 1
base="$work/base"
schemas="$work/schemas"
catalog='https://raw.githubusercontent.com/datreeio/CRDs-catalog/main/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json'

cleanup() {
  if [ -d "$base" ]; then
    git worktree remove --force "$base" > /dev/null 2>&1
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT

comment="$work/comment.md"
if [ "${GITHUB_EVENT_NAME:-}" = pull_request ] && [ -n "${RUNNER_TEMP:-}" ]; then
  mkdir -p "$RUNNER_TEMP/rules-render" || exit 1
  comment="$RUNNER_TEMP/rules-render/comment.md"
  : > "$comment" || exit 1
fi

comparison_failed() {
  printf '### Rendered manifests\n\n%s\n' "$1" > "$comment"
  if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
    cat "$comment" >> "$GITHUB_STEP_SUMMARY"
  fi
  fail "Rendered manifests" "$1"
}

if [ -z "${RENDER:-}" ] || ! bash -euo pipefail -c "$RENDER" > "$work/head.yaml" 2> /dev/null; then
  comparison_failed "The manifests do not render. Run the render command locally to diagnose it."
fi

compare() {
  if [ "${GITHUB_EVENT_NAME:-}" != pull_request ] && [ -z "${GITHUB_BASE_REF:-}${BASE_SHA:-}${EXPECTED_DIFF:-}" ]; then
    return 0
  fi
  [[ ${BASE_SHA:-} =~ ^[0-9a-f]{40}$ ]] || comparison_failed "Set BASE_SHA to the exact commit to compare against."
  if ! git cat-file -e "$BASE_SHA^{commit}" 2> /dev/null; then
    git fetch --quiet --no-tags origin "$BASE_SHA" 2> /dev/null \
      || comparison_failed "Could not fetch base commit $BASE_SHA. Check repository access and rerun."
  fi
  git worktree add --quiet --detach "$base" "$BASE_SHA" 2> /dev/null \
    || comparison_failed "Could not check out base commit $BASE_SHA."
  (cd "$base" && bash -euo pipefail -c "$RENDER") > "$work/base.yaml" 2> /dev/null \
    || comparison_failed "The base commit $BASE_SHA does not render. Run the render command at that commit."
  python3 -B "$here/render_diff.py" --comment "$comment" "$work/base.yaml" "$work/head.yaml" 2> /dev/null
  local code=$?
  if [ "$code" -eq 3 ]; then
    return 1
  fi
  if [ "$code" -ne 0 ]; then
    comparison_failed "The comparison failed. Check the pull request metadata and both rendered YAML files."
  fi
  return 0
}

validate() {
  command -v kubeconform >/dev/null || fail "Schema validation" "Missing kubeconform. Run the shared mise verify task."
  python3 -B "$here/schema_check.py" crds "$work/head.yaml" "$schemas" 2> /dev/null \
    || fail "Schema validation" "the CRDs in the rendered manifests could not be turned into schemas."
  local status=0
  kubeconform -strict -verbose -output json -skip CustomResourceDefinition \
    -schema-location default \
    -schema-location "$schemas/{{.Group}}/{{.ResourceKind}}_{{.ResourceAPIVersion}}.json" \
    -schema-location "$catalog" \
    "$work/head.yaml" > "$work/schema.json" 2> /dev/null || status=$?
  python3 -B "$here/schema_check.py" report "$work/schema.json" "$work/head.yaml" \
    || exit 1
  [ "$status" -eq 0 ] || fail "Schema validation" "kubeconform exited with status $status. Rerun schema validation."
}

(compare)
compared=$?
(validate)
validated=$?
# Only the isolated schema fixtures in selftest.sh run without a repository.
if [ "$#" -gt 0 ]; then
  python3 -B "$here/integrations.py" "$1" "$work/head.yaml" || exit 1
fi
[ "$compared" -eq 0 ] && [ "$validated" -eq 0 ]

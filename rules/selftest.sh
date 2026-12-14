#!/usr/bin/env bash
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export TOOLS_DIR="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rules-tools"
scratch="$(mktemp -d)"
failed=0

expect() {
  local title="$1" wanted="$2" needle="$3"
  shift 3
  local output status
  output="$(GITHUB_ACTIONS=false GITHUB_STEP_SUMMARY= GITHUB_BASE_REF= RUNNER_TEMP="$scratch" "$@" 2>&1)"
  status=$?
  if [ "$status" -eq "$wanted" ] && printf '%s' "$output" | grep -q -- "$needle"; then
    echo "ok: $title"
  else
    echo "::error title=Self-test::$title: wanted exit $wanted and the text '$needle', got exit $status. $(printf '%s' "$output" | tail -n 3 | tr '\n' ' ')"
    failed=1
  fi
}

render() {
  RENDER="cat '$here/fixtures/$1'" bash "$here/verify.sh"
}

expect "valid manifests pass the schema validation" 0 "0 invalid" render valid.yaml
expect "a field that does not exist in a Deployment fails" 1 "Deployment web" render unknown-field-in-deployment.yaml
expect "a field that does not exist in a custom resource fails" 1 "Widget one" render unknown-field-in-custom-resource.yaml

repository="$scratch/repository"
git init --quiet "$repository"
echo "name: clean" > "$repository/config.yaml"
git -C "$repository" add config.yaml
git -C "$repository" -c user.name=selftest -c user.email=selftest@example.com commit --quiet -m "clean"
scan() {
  (cd "$repository" && bash "$here/secrets.sh")
}
expect "a history without secrets passes the secret scan" 0 "no findings" scan

token="ghp_$(head -c 400 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 36)"
echo "token: $token" > "$repository/config.yaml"
git -C "$repository" -c user.name=selftest -c user.email=selftest@example.com commit --quiet -am "leak"
echo "name: clean" > "$repository/config.yaml"
git -C "$repository" -c user.name=selftest -c user.email=selftest@example.com commit --quiet -am "remove it again"
expect "a token that was committed once fails the secret scan, even after its removal" 1 "possible secret" scan

rm -rf "$scratch"
exit "$failed"

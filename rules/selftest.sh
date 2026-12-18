#!/usr/bin/env bash
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export TOOLS_DIR="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rules-tools"
scratch="$(mktemp -d)" || exit 1
trap 'rm -rf -- "$scratch"' EXIT
failed=0

expect() {
  local title="$1" wanted="$2" needle="$3"
  shift 3
  local output status
  output="$(GITHUB_ACTIONS=false GITHUB_STEP_SUMMARY= GITHUB_EVENT_NAME= GITHUB_EVENT_PATH= \
    GITHUB_BASE_REF= BASE_SHA= EXPECTED_DIFF= RUNNER_TEMP="$scratch" "$@" 2>&1)"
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

missing_schema() {
  RENDER="printf 'apiVersion: selftest.example/v1\\nkind: Unregistered\\nmetadata:\\n  name: example\\n'" bash "$here/verify.sh"
}
expect "a missing schema fails validation" 1 "Unregistered" missing_schema

failed_validator() {
  kubeconform() {
    echo '{"resources":[{"kind":"ConfigMap","name":"web","version":"v1","status":"statusValid"}]}'
    return 9
  }
  export -f kubeconform
  RENDER="printf 'apiVersion: v1\\nkind: ConfigMap\\nmetadata:\\n  name: web\\n'" bash "$here/verify.sh"
}
expect "a nonzero exit fails even with a valid report" 1 "kubeconform exited with status 9" failed_validator

repository="$scratch/repository"
git init --quiet "$repository"
echo "name: clean" > "$repository/config.yaml"
git -C "$repository" add config.yaml
git -C "$repository" -c user.name=selftest -c user.email=selftest@example.com commit --quiet -m "clean"

compare() {
  (cd "$repository" && GITHUB_EVENT_NAME=pull_request GITHUB_BASE_REF=main BASE_SHA="$1" \
    RENDER='cat app.yaml' bash "$here/verify.sh")
}
cp "$here/fixtures/valid.yaml" "$repository/app.yaml"
expect "a pull request needs its exact base commit" 1 "BASE_SHA" compare ""
expect "a broken base render fails the comparison" 1 "does not render" compare "$(git -C "$repository" rev-parse HEAD)"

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

annotation() {
  local report
  report="$(GITHUB_ACTIONS=true scan)"
  [ "$?" -eq 1 ] && [[ "$report" != *"$token"* ]] && \
    [[ "$report" == *"::error file=config.yaml,line=1,title=secret::possible secret"* ]] && \
    [[ "$report" == *".gitleaksignore: $(git -C "$repository" rev-parse HEAD~1):config.yaml:"* ]] && echo "safe annotation"
}
expect "the annotation includes the fingerprint and hides the token" 0 "safe annotation" annotation

exit "$failed"

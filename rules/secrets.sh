#!/usr/bin/env bash
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/tools.sh"

work="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rules-secrets"
mkdir -p "$work"
rm -f "$work/report.json"

tool gitleaks "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" "$GITLEAKS_SHA256" \
  || fail "Secret scan" "gitleaks ${GITLEAKS_VERSION} could not be downloaded, so the history was not scanned."

if [ "$(git rev-parse --is-shallow-repository)" = "true" ]; then
  git fetch --quiet --unshallow origin \
    || fail "Secret scan" "the full Git history could not be fetched, so it was not scanned."
fi

"$TOOL" git --redact --no-banner --exit-code 0 --report-format json --report-path "$work/report.json" . > "$work/gitleaks.log" 2>&1 \
  || fail "Secret scan" "gitleaks did not run. $(tail -n 2 "$work/gitleaks.log" | tr '\n' ' ')"

python3 -B "$here/secret_report.py" "$work/report.json" "$(git rev-list --all --count)"

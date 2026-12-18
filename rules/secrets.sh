#!/usr/bin/env bash
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/tools.sh"

tool gitleaks "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz" "$GITLEAKS_SHA256" \
  || fail "Secret scan" "gitleaks ${GITLEAKS_VERSION} could not be downloaded, so the history was not scanned."

if [ "$(git rev-parse --is-shallow-repository)" = "true" ]; then
  git fetch --quiet --unshallow origin \
    || fail "Secret scan" "the full Git history could not be fetched, so it was not scanned."
fi

status=0
"$TOOL" git --redact --no-banner --exit-code 3 --log-opts=--all \
  --report-format template --report-template "$here/gitleaks.tmpl" --report-path - . 2>/dev/null || status=$?
case "$status" in
  0) echo "::notice title=Secret scan::no findings in $(git rev-list --all --count) commits" ;;
  3) exit 1 ;;
  *) fail "Secret scan" "gitleaks exited with status $status. Check its configuration and retry." ;;
esac

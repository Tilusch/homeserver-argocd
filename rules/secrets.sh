#!/usr/bin/env bash
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "$(git rev-parse --is-shallow-repository)" = "true" ]; then
  git fetch --quiet --unshallow origin || {
    echo "::error title=Secret scan::the full Git history could not be fetched, so it was not scanned."
    exit 1
  }
fi

# Gitleaks 8.30.1 removed environment access from report templates.
template="$here/gitleaks.tmpl"
if [ "${GITHUB_ACTIONS:-}" = true ]; then
  template="$here/gitleaks-actions.tmpl"
fi

status=0
gitleaks git --redact --no-banner --exit-code 3 --log-opts=--all \
  --report-format template --report-template "$template" --report-path - . 2>/dev/null || status=$?
case "$status" in
  0) echo "::notice title=Secret scan::no findings in $(git rev-list --all --count) commits" ;;
  3) exit 1 ;;
  *) echo "::error title=Secret scan::gitleaks exited with status $status. Check the installation and retry with mise."; exit 1 ;;
esac

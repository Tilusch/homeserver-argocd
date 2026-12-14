#!/usr/bin/env bash
set -uo pipefail

work="$RUNNER_TEMP/rules-render"
base="$work/base"
mkdir -p "$work"

give_up() {
  echo "::warning title=Rendered manifests::not compared: $1"
  printf '### Rendered manifests\n\nNot compared: %s\n' "$1" >> "$GITHUB_STEP_SUMMARY"
  exit 0
}

git fetch --quiet --depth=1 origin "$GITHUB_BASE_REF" || give_up "the base branch could not be fetched."
git worktree add --quiet --detach "$base" FETCH_HEAD || give_up "the base branch could not be checked out."

(cd "$base" && bash -euo pipefail -c "$RENDER") > "$work/base.yaml" 2> "$work/base.log" \
  || give_up "the base branch does not render. $(tail -n 3 "$work/base.log" | tr '\n' ' ')"
bash -euo pipefail -c "$RENDER" > "$work/head.yaml" 2> "$work/head.log" \
  || give_up "the pull request does not render. $(tail -n 3 "$work/head.log" | tr '\n' ' ')"

python3 -B "$GITHUB_ACTION_PATH/render_diff.py" "$work/base.yaml" "$work/head.yaml" \
  || give_up "the rendered manifests could not be read."

KUBECONFORM_VERSION="v0.7.0"
GITLEAKS_VERSION="8.26.0"
TOOLS_DIR="${TOOLS_DIR:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rules-tools}"

fail() {
  echo "::error title=$1::$2"
  exit 1
}

warn() {
  echo "::warning title=$1::$2"
}

tool() {
  local name="$1" url="$2"
  if command -v "$name" > /dev/null 2>&1; then
    TOOL="$(command -v "$name")"
    return 0
  fi
  mkdir -p "$TOOLS_DIR"
  if [ ! -x "$TOOLS_DIR/$name" ]; then
    curl -sSfL "$url" | tar -xz -C "$TOOLS_DIR" "$name" || return 1
  fi
  TOOL="$TOOLS_DIR/$name"
}

KUBECONFORM_VERSION="v0.7.0"
KUBECONFORM_SHA256="c31518ddd122663b3f3aa874cfe8178cb0988de944f29c74a0b9260920d115d3"
GITLEAKS_RELEASE="v8.26.0"
GITLEAKS_SHA256="32faa8a77f6ce4b483921072ea89f78a794ad1d96471f2ad6e01ad3b0ebafa00"
GITLEAKS_VERSION="${GITLEAKS_RELEASE#v}"
TOOLS_DIR="${TOOLS_DIR:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}/rules-tools}"

fail() {
  echo "::error title=$1::$2"
  exit 1
}

tool() {
  local name="$1" url="$2" checksum="$3"
  if [ "${GITHUB_ACTIONS:-}" != true ] && command -v "$name" > /dev/null 2>&1; then
    TOOL="$(command -v "$name")"
    return 0
  fi
  local dir="$TOOLS_DIR/$checksum"
  mkdir -p "$dir" || return 1
  if [ "${GITHUB_ACTIONS:-}" = true ] || [ ! -x "$dir/$name" ]; then
    curl -fsSL --retry 2 "$url" -o "$dir/archive.tar.gz" || return 1
    printf '%s  %s\n' "$checksum" "$dir/archive.tar.gz" | sha256sum --check --quiet || return 1
    tar -xzf "$dir/archive.tar.gz" -C "$dir" "$name" || return 1
  fi
  TOOL="$dir/$name"
}

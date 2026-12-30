#!/bin/sh
# Install a prebuilt standalone c2blood binary from GitHub Releases (or a local directory).
# Usage:
#   curl -fsSL https://raw.githubusercontent.com/Steven-N/c2blood/main/install.sh | sh
#   C2BLOOD_VERSION=0.1.0-rc.2 C2BLOOD_INSTALL="$HOME/.local/bin" ./install.sh
#   ./install.sh --from-dir ./dist-release
set -eu

REPO="${C2BLOOD_REPO:-Steven-N/c2blood}"
VERSION="${C2BLOOD_VERSION:-}"
INSTALL_DIR="${C2BLOOD_INSTALL:-${HOME:-}/.local/bin}"
FROM_DIR=""

usage() {
    cat <<'EOF'
Install a prebuilt standalone c2blood binary.

Usage:
  install.sh [OPTIONS]

Options:
  --from-dir DIR   Install offline from a local directory containing a release
                   tarball and SHA256SUMS (for local testing and air-gapped use)
  --version VER    Install a specific release version (overrides C2BLOOD_VERSION)
  --dir DIR        Installation directory (overrides C2BLOOD_INSTALL)
  -h, --help       Show this help text

Environment variables:
  C2BLOOD_VERSION  Release version to install (e.g. 0.1.0-rc.2; default: latest)
  C2BLOOD_INSTALL  Destination directory (default: $HOME/.local/bin)
  C2BLOOD_REPO     GitHub repository owner/name (default: Steven-N/c2blood)
EOF
}

die() {
    printf 'c2blood install: %s\n' "$1" >&2
    exit 1
}

need_cmd() {
    command -v "$1" >/dev/null 2>&1 || die "missing required tool: $1"
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --from-dir)
            [ "$#" -ge 2 ] || die "--from-dir requires a directory argument"
            FROM_DIR="$2"
            shift 2
            ;;
        --from-dir=*)
            FROM_DIR="${1#--from-dir=}"
            shift
            ;;
        --version)
            [ "$#" -ge 2 ] || die "--version requires a version argument"
            VERSION="$2"
            shift 2
            ;;
        --version=*)
            VERSION="${1#--version=}"
            shift
            ;;
        --dir)
            [ "$#" -ge 2 ] || die "--dir requires a directory argument"
            INSTALL_DIR="$2"
            shift 2
            ;;
        --dir=*)
            INSTALL_DIR="${1#--dir=}"
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            die "unknown argument: $1 (run with --help for usage)"
            ;;
    esac
done

[ -n "$INSTALL_DIR" ] || die "cannot determine install directory (set C2BLOOD_INSTALL or pass --dir DIR)"
case "$INSTALL_DIR" in
    /) ;;
    */) INSTALL_DIR="${INSTALL_DIR%/}" ;;
esac

detect_target() {
    os=$(uname -s)
    arch=$(uname -m)
    case "$os" in
        Darwin)
            case "$arch" in
                arm64|aarch64)
                    printf 'macos-arm64'
                    ;;
                x86_64)
                    translated=$(sysctl -n sysctl.proc_translated 2>/dev/null || printf '0')
                    if [ "$translated" = "1" ]; then
                        printf 'macos-arm64'
                    else
                        die "unsupported macOS architecture: x86_64 (Intel). Prebuilt c2blood binaries match Blood 0.0.28 official targets (macos-arm64, linux-x86_64, linux-arm64). See https://github.com/${REPO} to build from source."
                    fi
                    ;;
                *)
                    die "unsupported macOS architecture: ${arch}. Supported targets: macos-arm64, linux-x86_64, linux-arm64."
                    ;;
            esac
            ;;
        Linux)
            case "$arch" in
                x86_64|amd64)
                    printf 'linux-x86_64'
                    ;;
                aarch64|arm64)
                    printf 'linux-arm64'
                    ;;
                *)
                    die "unsupported Linux architecture: ${arch}. Supported targets: macos-arm64, linux-x86_64, linux-arm64."
                    ;;
            esac
            ;;
        *)
            die "unsupported operating system: ${os}. Supported targets: macos-arm64, linux-x86_64, linux-arm64. See https://github.com/${REPO} for build instructions."
            ;;
    esac
}

sha256_file() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | awk '{print tolower($1)}'
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$1" | awk '{print tolower($1)}'
    else
        die "missing required SHA-256 tool: install sha256sum or shasum"
    fi
}

curl_https() {
    curl --disable --proto '=https' --proto-redir '=https' \
        --fail --silent --show-error --location --retry 3 "$@"
}

lookup_checksum() {
    sums_file="$1"
    asset_name="$2"
    awk -v target="$asset_name" '
        NF >= 2 {
            name = $2
            sub(/^\*/, "", name)
            sub(/^\.\//, "", name)
            if (name == target) {
                print tolower($1)
                found++
            }
        }
        END {
            if (found != 1) exit 1
        }
    ' "$sums_file"
}

need_cmd tar
if command -v sha256sum >/dev/null 2>&1 || command -v shasum >/dev/null 2>&1; then
    :
else
    die "missing required SHA-256 tool: install sha256sum or shasum"
fi

TARGET=$(detect_target)

TMPDIR_WORK=$(mktemp -d "${TMPDIR:-/tmp}/c2blood-install.XXXXXX")
TMP_DEST=""
cleanup() {
    rm -rf "$TMPDIR_WORK"
    if [ -n "$TMP_DEST" ] && [ -e "$TMP_DEST" ]; then
        rm -f "$TMP_DEST"
    fi
}
trap cleanup EXIT HUP INT TERM

SUMS_FILE="${TMPDIR_WORK}/SHA256SUMS"
ARCHIVE=""
ARCHIVE_PATH=""

if [ -n "$FROM_DIR" ]; then
    [ -d "$FROM_DIR" ] || die "release directory not found: ${FROM_DIR}"
    [ -f "${FROM_DIR}/SHA256SUMS" ] || die "missing SHA256SUMS in ${FROM_DIR}"
    cp "${FROM_DIR}/SHA256SUMS" "$SUMS_FILE"
    if [ -n "$VERSION" ] && [ "$VERSION" != "latest" ]; then
        CLEAN_VER="${VERSION#v}"
        case "$CLEAN_VER" in
            *[!A-Za-z0-9._+-]*|"") die "invalid version: ${VERSION}" ;;
        esac
        ARCHIVE="c2blood-${CLEAN_VER}-${TARGET}.tar.gz"
    else
        MATCHES=$(awk -v suffix="-${TARGET}.tar.gz" '
            NF >= 2 {
                name = $2
                sub(/^\*/, "", name)
                sub(/^\.\//, "", name)
                if (index(name, "c2blood-") == 1 && substr(name, length(name) - length(suffix) + 1) == suffix) {
                    print name
                }
            }
        ' "$SUMS_FILE")
        COUNT=$(printf '%s\n' "$MATCHES" | awk 'NF {c++} END {print c+0}')
        if [ "$COUNT" -eq 0 ]; then
            die "no c2blood archive for target ${TARGET} listed in ${FROM_DIR}/SHA256SUMS"
        elif [ "$COUNT" -gt 1 ]; then
            die "multiple archives for target ${TARGET} in ${FROM_DIR}/SHA256SUMS; pass --version VER"
        fi
        ARCHIVE="$MATCHES"
    fi
    ARCHIVE_PATH="${FROM_DIR}/${ARCHIVE}"
    [ -f "$ARCHIVE_PATH" ] || die "archive not found: ${ARCHIVE_PATH}"
else
    need_cmd curl
    case "$REPO" in
        */*) ;;
        *) die "invalid C2BLOOD_REPO (expected owner/repo): ${REPO}" ;;
    esac
    if [ -z "$VERSION" ] || [ "$VERSION" = "latest" ]; then
        LATEST_URL=$(curl_https -o /dev/null -w '%{url_effective}' "https://github.com/${REPO}/releases/latest")
        case "$LATEST_URL" in
            */releases/tag/*)
                TAG="${LATEST_URL##*/releases/tag/}"
                ;;
            *)
                die "no stable release found for ${REPO}; set C2BLOOD_VERSION=<version> (for example, a prerelease tag)"
                ;;
        esac
    else
        CLEAN_VER="${VERSION#v}"
        case "$CLEAN_VER" in
            *[!A-Za-z0-9._+-]*|"") die "invalid version: ${VERSION}" ;;
        esac
        TAG="v${CLEAN_VER}"
    fi
    CLEAN_VER="${TAG#v}"
    case "$CLEAN_VER" in
        *[!A-Za-z0-9._+-]*|"") die "invalid resolved release version: ${TAG}" ;;
    esac
    ARCHIVE="c2blood-${CLEAN_VER}-${TARGET}.tar.gz"
    BASE_URL="https://github.com/${REPO}/releases/download/${TAG}"
    printf 'Downloading %s (%s)...\n' "$ARCHIVE" "$TAG"
    curl_https -o "$SUMS_FILE" "${BASE_URL}/SHA256SUMS"
    ARCHIVE_PATH="${TMPDIR_WORK}/${ARCHIVE}"
    curl_https -o "$ARCHIVE_PATH" "${BASE_URL}/${ARCHIVE}"
fi

EXPECTED_SHA=$(lookup_checksum "$SUMS_FILE" "$ARCHIVE") || die "checksum entry missing or ambiguous for ${ARCHIVE} in SHA256SUMS"
case "$EXPECTED_SHA" in
    *[!0-9a-f]*) die "invalid SHA-256 digest in SHA256SUMS: ${EXPECTED_SHA}" ;;
esac
[ "${#EXPECTED_SHA}" -eq 64 ] || die "invalid SHA-256 length in SHA256SUMS: ${EXPECTED_SHA}"

ACTUAL_SHA=$(sha256_file "$ARCHIVE_PATH")
if [ "$ACTUAL_SHA" != "$EXPECTED_SHA" ]; then
    die "SHA-256 mismatch for ${ARCHIVE}: expected ${EXPECTED_SHA}, got ${ACTUAL_SHA}"
fi
printf 'Verified SHA-256 for %s\n' "$ARCHIVE"

EXTRACT_DIR="${TMPDIR_WORK}/extract"
mkdir -p "$EXTRACT_DIR"
tar -xzf "$ARCHIVE_PATH" -C "$EXTRACT_DIR"

BIN_SRC=""
if [ -f "${EXTRACT_DIR}/c2blood" ] && [ ! -L "${EXTRACT_DIR}/c2blood" ]; then
    BIN_SRC="${EXTRACT_DIR}/c2blood"
else
    for cand in "${EXTRACT_DIR}"/*/c2blood; do
        if [ -f "$cand" ] && [ ! -L "$cand" ]; then
            BIN_SRC="$cand"
            break
        fi
    done
fi
[ -n "$BIN_SRC" ] || die "extracted archive ${ARCHIVE} does not contain a c2blood executable"

mkdir -p "$INSTALL_DIR"
[ ! -L "${INSTALL_DIR}/c2blood" ] || die "refusing to overwrite symlink at ${INSTALL_DIR}/c2blood"

TMP_DEST="${INSTALL_DIR}/.c2blood.tmp.$$"
cp "$BIN_SRC" "$TMP_DEST"
chmod 755 "$TMP_DEST"
mv -f "$TMP_DEST" "${INSTALL_DIR}/c2blood"
TMP_DEST=""

BIN_DIR="${BIN_SRC%/*}"
for wrapper in c2blood-cc c2blood-ar; do
    WRAP_SRC=""
    if [ -f "${BIN_DIR}/${wrapper}" ] && [ ! -L "${BIN_DIR}/${wrapper}" ]; then
        WRAP_SRC="${BIN_DIR}/${wrapper}"
    elif [ -f "${BIN_DIR}/tools/wrappers/${wrapper}" ] && [ ! -L "${BIN_DIR}/tools/wrappers/${wrapper}" ]; then
        WRAP_SRC="${BIN_DIR}/tools/wrappers/${wrapper}"
    fi
    if [ -n "$WRAP_SRC" ]; then
        [ ! -L "${INSTALL_DIR}/${wrapper}" ] || die "refusing to overwrite symlink at ${INSTALL_DIR}/${wrapper}"
        TMP_DEST="${INSTALL_DIR}/.${wrapper}.tmp.$$"
        cp "$WRAP_SRC" "$TMP_DEST"
        chmod 755 "$TMP_DEST"
        mv -f "$TMP_DEST" "${INSTALL_DIR}/${wrapper}"
        TMP_DEST=""
        printf 'Installed %s to %s/%s\n' "$wrapper" "$INSTALL_DIR" "$wrapper"
    fi
done

INSTALLED_VER=$("${INSTALL_DIR}/c2blood" --version)
printf 'Installed c2blood %s to %s/c2blood\n' "$INSTALLED_VER" "$INSTALL_DIR"

case ":${PATH:-}:" in
    *":${INSTALL_DIR}:"*) ;;
    *)
        printf '\nNote: %s is not on your PATH. Add it with:\n' "$INSTALL_DIR"
        printf '  export PATH="%s:$PATH"\n' "$INSTALL_DIR"
        ;;
esac

printf '\nChecking toolchain with c2blood doctor:\n'
if ! "${INSTALL_DIR}/c2blood" doctor; then
    printf '\nc2blood is installed, but one or more runtime prerequisites reported above need attention.\n' >&2
fi

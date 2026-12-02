#!/bin/sh
# Install the pinned local runtime without copying it into Git or the release asset.
set -eu
cd -- "$(dirname -- "$0")"
if [ "$(uname -s)" != Darwin ] || [ "$(uname -m)" != arm64 ]; then
    printf '%s\n' "This desktop release requires Apple Silicon macOS." >&2
    exit 1
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else "Python 3.11+ is required")'
if [ ! -x .venv/bin/python3 ]; then
    python3 -m venv .venv
fi
.venv/bin/python3 -m pip install 'mcp==1.27.2' 'PyYAML==6.0.3' 'PyMuPDF==1.26.7'

version=24.23.0
if [ ! -x runtime/node24/bin/node ]; then
    mkdir -p runtime
    archive="node-v$version-darwin-arm64.tar.gz"
    scratch=$(mktemp -d "${TMPDIR:-/tmp}/paper-runtime.XXXXXX")
    trap 'rm -f "$scratch/$archive" "$scratch/SHASUMS256.txt"; rmdir "$scratch" 2>/dev/null || true' EXIT
    base="https://nodejs.org/dist/v$version"
    /usr/bin/curl -fsSL "$base/SHASUMS256.txt" -o "$scratch/SHASUMS256.txt"
    /usr/bin/curl -fsSL "$base/$archive" -o "$scratch/$archive"
    (cd "$scratch"; grep -F "  $archive" SHASUMS256.txt | shasum -a 256 -c -)
    mkdir -p runtime/node24
    tar xzf "$scratch/$archive" -C runtime/node24 --strip-components=1
fi
PATH="$PWD/runtime/node24/bin:$PATH"
export PATH
(
    cd runtime-pnpm
    npm exec --yes --package=pnpm@11.1.2 -- pnpm install --frozen-lockfile
)
sh desktop/install.sh "$@"

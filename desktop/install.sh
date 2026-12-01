#!/bin/sh
set -eu
source=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
project=$(dirname -- "$source")
python="$project/.venv/bin/python3"
if [ ! -x "$python" ]; then
    python=$(command -v python3)
fi
destination="${1:-$HOME/Applications/论文复现.app}"
stage=$(mktemp -d "${TMPDIR:-/tmp}/paper-reproduction-build.XXXXXX")
trap 'rm -f "$stage/app/Contents/Info.plist" "$stage/app/Contents/MacOS/PaperReproduction" "$stage/app/Contents/_CodeSignature/CodeResources"; rmdir "$stage/app/Contents/_CodeSignature" "$stage/app/Contents/MacOS" "$stage/app/Contents" "$stage/app" "$stage" 2>/dev/null || true' EXIT
app="$stage/app"
mkdir -p "$app/Contents/MacOS" "$(dirname -- "$destination")"
cp "$source/Info.plist" "$app/Contents/Info.plist"
/usr/bin/plutil -insert PaperReproductionProject -string "$project" "$app/Contents/Info.plist"
/usr/bin/plutil -insert PaperReproductionPython -string "$python" "$app/Contents/Info.plist"
/usr/bin/xcrun swiftc -parse-as-library -O -target arm64-apple-macos14 \
    "$source/PaperReproduction.swift" "$source/WorkspaceStudio.swift" \
    "$source/GraphCanvas.swift" "$source/GraphPanels.swift" -o "$app/Contents/MacOS/PaperReproduction"
/usr/bin/codesign --force --sign - "$app"
/usr/bin/codesign --verify --strict "$app"
if [ -e "$destination" ]; then
    bundle=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$destination/Contents/Info.plist")
    [ "$bundle" = local.essaycheck.paper-reproduction ]
    /usr/bin/ditto "$app" "$destination"
else
    mv "$app" "$destination"
fi
printf '%s\n' "$destination"

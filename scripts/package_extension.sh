#!/usr/bin/env bash
# Builds the Chrome Web Store zip: dist/competitor-watch-extension-<version>.zip
# Usage: scripts/package_extension.sh https://your-app-address
set -euo pipefail
APP_URL="${1:-}"
if [[ -z "$APP_URL" || "$APP_URL" != https://* ]]; then
  echo "Give the live web app address (https://...), e.g. scripts/package_extension.sh https://app.example.com" >&2
  exit 1
fi
cd "$(dirname "$0")/.."
VERSION=$(python3 -c "import json;print(json.load(open('extension/manifest.json'))['version'])")
BUILD=$(mktemp -d)
cp -R extension "$BUILD/ext"
rm -rf "$BUILD/ext/store/src" "$BUILD/ext/store/"*.png "$BUILD/ext/store/listing.md"
sed -i.bak "s|^const APP_URL = .*|const APP_URL = \"${APP_URL%/}\";|" "$BUILD/ext/config.js" && rm "$BUILD/ext/config.js.bak"
mkdir -p dist
OUT="dist/competitor-watch-extension-$VERSION.zip"
rm -f "$OUT"
(cd "$BUILD/ext" && zip -qr -X "$OLDPWD/$OUT" .)
rm -rf "$BUILD"
echo "Built $OUT (APP_URL=${APP_URL%/})"
unzip -l "$OUT" | tail -n +4 | head -n -2 | awk '{print "  " $4}'

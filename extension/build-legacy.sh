#!/bin/sh
# Converts the ES module extension into the format GNOME 42 to 44 load. Usage: build-legacy.sh OUTPUT_DIR
set -e
SRC="$(cd "$(dirname "$0")" && pwd)/fukugen@fkg.local"
mkdir -p "$1"
cp -r "$SRC/." "$1/"
sed -E \
  -e "/^import \{Extension\}/d" \
  -e "s#^import (\w+) from 'gi://(\w+)';#const \1 = imports.gi.\2;#" \
  -e "s#^import \* as (\w+) from 'resource:///org/gnome/shell/ui/(\w+)\.js';#const \1 = imports.ui.\2;#" \
  -e "s/^export default class (\w+) extends Extension/class \1/" \
  "$SRC/extension.js" > "$1/extension.js"
cat >> "$1/extension.js" <<'JS'

function init(meta) {
    const ext = new FukugenExtension();
    ext.dir = meta.dir;
    return ext;
}
JS
if grep -nE '^(import|export) ' "$1/extension.js"; then
  echo "build-legacy.sh: the lines above were not converted" >&2
  exit 1
fi

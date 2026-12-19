#!/bin/sh
# Builds "Watermelon Patch.app" from ../index.html.
set -e
cd "$(dirname "$0")"
mkdir -p ui && cp ../index.html ui/index.html
../../app/node_modules/.bin/tauri build

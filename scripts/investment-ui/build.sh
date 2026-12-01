#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
npm ci --no-audit --no-fund --ignore-scripts
destination=../../site/investment/reader-assets
mkdir -p "$destination/core" "$destination/languages"
node node_modules/esbuild/bin/esbuild reader.js --bundle --platform=browser --format=esm --outfile="$destination/reader.js"
cp node_modules/tesseract.js/dist/worker.min.js "$destination/"
cp node_modules/tesseract.js-core/*.wasm.js "$destination/core/"
cp node_modules/@tesseract.js-data/eng/4.0.0_best_int/eng.traineddata.gz "$destination/languages/"
cp node_modules/@tesseract.js-data/por/4.0.0_best_int/por.traineddata.gz "$destination/languages/"

#!/usr/bin/env bash
# Builds a Lambda layer with fpdf2 (PDF generation) for the Python 3.12 / x86_64 runtime.
# Output: layers/fpdf2-layer-python-3-12.zip   (Lambda expects the "python/" folder at the zip root)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/build/pdf-layer"
OUT="$ROOT/layers/fpdf2-layer-python-3-12.zip"

rm -rf "$BUILD" "$OUT"
mkdir -p "$BUILD/python" "$ROOT/layers"

# Use an isolated venv so we never touch the system Python.
python3 -m venv "$ROOT/build/.venv"
"$ROOT/build/.venv/bin/python" -m pip install --quiet --upgrade pip

# Download Linux (manylinux) wheels that match the Lambda runtime, not the local Mac.
"$ROOT/build/.venv/bin/python" -m pip install \
  --quiet \
  --target "$BUILD/python" \
  --implementation cp \
  --python-version 3.12 \
  --platform manylinux2014_x86_64 \
  --platform manylinux_2_28_x86_64 \
  --only-binary=:all: \
  fpdf2

find "$BUILD/python" -name "__pycache__" -type d -prune -exec rm -rf {} +
(cd "$BUILD" && zip -qr9 "$OUT" python)

echo "PDF layer created: $OUT ($(du -h "$OUT" | cut -f1))"

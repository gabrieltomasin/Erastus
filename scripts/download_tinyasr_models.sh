#!/usr/bin/env bash
# Download the tinyasr model weights used by Erastus into backend/vendor/tinyasr/.
# en-es-it-pt covers Portuguese (plus English/Spanish/Italian in the same model).
set -euo pipefail

BASE="https://huggingface.co/TelegramMessenger/TinyASR/resolve/main/models"
HERE="$(cd "$(dirname "$0")" && pwd)"
VENDOR="$HERE/../backend/vendor/tinyasr"
mkdir -p "$VENDOR"

fetch() {
    local file="$1" out="$2"
    if [ -f "$VENDOR/$out" ]; then
        echo "==> $out already present, skipping"
        return
    fi
    echo "==> downloading $file"
    curl -sSL --retry 3 -o "$VENDOR/$file" "$BASE/$file"
    gunzip -f "$VENDOR/$file"   # .gz -> plain
}

fetch "en-es-it-pt.tzf.gz"   "en-es-it-pt.tzf"
fetch "silero_vad.onnx.gz"   "silero_vad.onnx"
fetch "tinypar.tpar.gz"      "tinypar.tpar"

echo "==> vendored models:"
ls -la "$VENDOR"
echo "Done."

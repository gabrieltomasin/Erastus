#!/usr/bin/env bash
# Build libtinyasr (Rust, C API) for the current platform and vendor it into
# backend/vendor/tinyasr/. Requires: rustup/cargo + git.
#
#   ./scripts/build_tinyasr.sh [tinyasr-git-ref]
#
# The C API surface is a static cdylib export of the crate's own c-api feature;
# we patch crate-type to include "cdylib" locally so ctypes can dlopen it.
set -euo pipefail

REF="${1:-main}"
HERE="$(cd "$(dirname "$0")" && pwd)"
VENDOR="$HERE/../backend/vendor/tinyasr"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

echo "==> cloning tinyasr ($REF)"
git clone --depth 1 --branch "$REF" https://github.com/dkaraush/tinyasr "$WORK/tinyasr"

cd "$WORK/tinyasr"

echo "==> patching crate-type to add cdylib"
python3 - <<'EOF'
from pathlib import Path
p = next(Path(".").glob("Cargo.toml"))
t = p.read_text()
if 'crate-type' in t:
    import re
    t = re.sub(r'crate-type\s*=\s*\[[^\]]*\]', 'crate-type = ["cdylib", "staticlib"]', t, count=1)
else:
    t = t.replace("[lib]", '[lib]\ncrate-type = ["cdylib", "staticlib"]', 1)
    if "[lib]" not in t:
        t = t.replace("[dependencies]", '[lib]\ncrate-type = ["cdylib", "staticlib"]\n\n[dependencies]', 1)
p.write_text(t)
print(t[:400])
EOF

echo "==> building (release, c-api)"
cargo build --release --features c-api

mkdir -p "$VENDOR"
SO=$(find target/release -maxdepth 1 \( -name "libtinyasr.so" -o -name "libtinyasr.dylib" \) | head -1)
if [ -z "$SO" ]; then
    echo "ERROR: no libtinyasr shared object produced (only staticlib?)" >&2
    exit 1
fi
cp "$SO" "$VENDOR/libtinyasr.so"
[ -f "$SO" ] && [ "${SO##*.}" = "dylib" ] && cp "$SO" "$VENDOR/libtinyasr.dylib" && rm "$VENDOR/libtinyasr.so"

echo "==> vendored: $VENDOR/$(basename "$SO")"
ls -la "$VENDOR"
echo "Done. Now run scripts/download_tinyasr_models.sh to fetch model weights."

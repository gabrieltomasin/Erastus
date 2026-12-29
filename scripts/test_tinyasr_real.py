#!/usr/bin/env python3
"""Real-model smoke test for the tinyasr transcriber (run OUTSIDE unit tests).

Usage (from backend/, with the project venv active):
    python ../scripts/test_tinyasr_real.py <audio_file> [language]

Requires scripts/build_tinyasr.sh and scripts/download_tinyasr_models.sh to have
run, and the paths in backend/.env (TINYASR_*) to point at the vendored files.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.services.transcriber import Transcriber  # noqa: E402


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    audio = sys.argv[1]
    lang = sys.argv[2] if len(sys.argv) > 2 else None

    t = Transcriber()
    started = time.time()
    result = t.transcribe(audio, language=lang)
    elapsed = time.time() - started

    print("\n=== RESULT ===")
    print(f"language:  {result.language}")
    print(f"duration:  {result.duration:.1f}s audio")
    print(f"segments:  {len(result.segments)}")
    rate = result.duration / elapsed if elapsed else 0.0
    print(f"time:      {elapsed:.1f}s ({rate:.1f}x realtime)")
    print("--- text ---")
    print(result.text[:2000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

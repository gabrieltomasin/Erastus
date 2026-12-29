"""Direct ctypes binding to the tinyasr Rust library (C API) — no third-party wrapper.

The native library is built from https://github.com/dkaraush/tinyasr with
`cargo build --release --features c-api` (see scripts/build_tinyasr.sh) and
expects to find:

  - the recognizer model (.tzf, INT4, e.g. en-es-it-pt.tzf)
  - Silero VAD (silero_vad.onnx, v5/v6)
  - optionally the paragraph model (tinypar.tpar)

Only the *file transcription* surface is wrapped (that is what the Erastus
pipeline needs): feed 16 kHz mono float32 PCM through tinyasr_file_push,
drain timed text pieces with tinyasr_file_next, then finish and drain again.
The engine keeps its audio RAM bounded (~2-3 MiB) no matter the recording
length, so there is no chunk planning on our side.

Everything accepts/returns plain Python: bytes in, list[dict] out. Pointers
are owned by small wrapper objects that free in __del__, so a Python-level
exception can never leak native memory.
"""

from __future__ import annotations

import ctypes
import json
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

TINYASR_API_VERSION = 10  # library/model-file version the bindings were written against

PUSH_SAMPLE_RATE = 16000  # the API speaks 16 kHz mono f32 PCM, always


class TinyAsrError(RuntimeError):
    pass


class _Native:
    """Owns a raw native pointer and frees it with the given destructor."""

    def __init__(self, ptr: int | None, free):
        self._ptr = ptr
        self._free = free

    @property
    def ptr(self) -> int | None:
        return self._ptr

    def __del__(self):
        if getattr(self, "_ptr", None):
            try:
                self._free(self._ptr)
            except Exception:  # interpreter shutdown safety
                pass


class TinyAsrModels(_Native):
    """Loaded recognizer + VAD (+ paragraph) models."""


class TinyAsrFile(_Native):
    """One file transcription in progress."""


class TinyAsrLibrary:
    """Loads a libtinyasr shared object and exposes the file-transcription API.

    Only functions the pipeline uses are bound; unknown symbols are simply not
    resolved, so a slightly different library build cannot break the import —
    it fails at first use with a clear TinyAsrError instead.
    """

    def __init__(self, lib_path: str | Path):
        path = Path(lib_path)
        if not path.exists():
            raise TinyAsrError(
                f"tinyasr library not found at {path}. Build it with "
                "scripts/build_tinyasr.sh (or set TINYASR_LIB_PATH)."
            )
        self.lib = ctypes.CDLL(str(path))
        self._bind()
        self._check_version()

    # -- binding ------------------------------------------------------------

    def _bind(self) -> None:
        lib = self.lib
        P = ctypes.c_void_p
        SZ = ctypes.c_size_t
        U32 = ctypes.c_uint32

        lib.tinyasr_version.restype = U32
        lib.tinyasr_version.argtypes = []

        lib.tinyasr_load_file.restype = P
        lib.tinyasr_load_file.argtypes = [c_char_p, c_char_p, c_char_p, SZ]

        lib.tinyasr_set_para_file.restype = ctypes.c_int
        lib.tinyasr_set_para_file.argtypes = [P, c_char_p, c_char_p, SZ]

        lib.tinyasr_free.restype = None
        lib.tinyasr_free.argtypes = [P]

        lib.tinyasr_set_threads.restype = None
        lib.tinyasr_set_threads.argtypes = [P, U32]

        lib.tinyasr_lang_count.restype = U32
        lib.tinyasr_lang_count.argtypes = [P]

        lib.tinyasr_lang.restype = c_char_p
        lib.tinyasr_lang.argtypes = [P, U32]

        lib.tinyasr_file_new.restype = P
        lib.tinyasr_file_new.argtypes = [P, c_char_p, U32, c_char_p, SZ]

        lib.tinyasr_file_push.restype = None
        lib.tinyasr_file_push.argtypes = [P, ctypes.POINTER(ctypes.c_float), SZ]

        lib.tinyasr_file_next.restype = c_char_p
        lib.tinyasr_file_next.argtypes = [P]

        lib.tinyasr_file_finish.restype = None
        lib.tinyasr_file_finish.argtypes = [P]

        lib.tinyasr_file_progress.restype = ctypes.c_float
        lib.tinyasr_file_progress.argtypes = [P]

        lib.tinyasr_file_position.restype = ctypes.c_float
        lib.tinyasr_file_position.argtypes = [P]

        lib.tinyasr_file_free.restype = None
        lib.tinyasr_file_free.argtypes = [P]

    def _check_version(self) -> None:
        version = int(self.lib.tinyasr_version())
        if version != TINYASR_API_VERSION:
            raise TinyAsrError(
                f"libtinyasr reports API version {version}; these bindings target "
                f"{TINYASR_API_VERSION}. Rebuild the library (scripts/build_tinyasr.sh) "
                "or pin a compatible tinyasr commit."
            )
        logger.debug(f"tinyasr library loaded (API v{version})")

    # -- models -------------------------------------------------------------

    def load_models(
        self,
        model_path: str | Path,
        vad_path: str | Path,
        para_path: str | Path | None = None,
    ) -> TinyAsrModels:
        err = ctypes.create_string_buffer(512)
        ptr = self.lib.tinyasr_load_file(
            str(model_path).encode(), str(vad_path).encode(), err, len(err)
        )
        if not ptr:
            raise TinyAsrError(f"tinyasr_load_file failed: {err.value.decode(errors='replace')}")
        models = TinyAsrModels(ptr, self.lib.tinyasr_free)

        if para_path:
            perr = ctypes.create_string_buffer(512)
            if not self.lib.tinyasr_set_para_file(ptr, str(para_path).encode(), perr, len(perr)):
                # paragraphing is cosmetic: degrade instead of failing the run
                logger.warning(
                    "tinyasr paragraph model not loaded (%s); continuing without it",
                    perr.value.decode(errors="replace"),
                )
        return models

    def languages(self, models: TinyAsrModels) -> list[str]:
        count = int(self.lib.tinyasr_lang_count(models.ptr))
        langs = []
        for i in range(count):
            raw = self.lib.tinyasr_lang(models.ptr, ctypes.c_uint32(i))
            if raw:
                langs.append(raw.decode())
        return langs

    def set_threads(self, models: TinyAsrModels, threads: int) -> None:
        self.lib.tinyasr_set_threads(models.ptr, ctypes.c_uint32(max(1, threads)))

    # -- file transcription ---------------------------------------------------

    def new_file(self, models: TinyAsrModels, lang: str, beam: int = 0) -> TinyAsrFile:
        """beam: 0 = library default (4), 1 = greedy/fastest."""
        err = ctypes.create_string_buffer(512)
        ptr = self.lib.tinyasr_file_new(
            models.ptr, lang.encode(), ctypes.c_uint32(beam), err, len(err)
        )
        if not ptr:
            raise TinyAsrError(
                f"tinyasr_file_new(lang={lang!r}) failed: {err.value.decode(errors='replace')}"
            )
        return TinyAsrFile(ptr, self.lib.tinyasr_file_free)

    def push(self, file: TinyAsrFile, pcm_block: bytes) -> None:
        """Feed one block of raw 16 kHz mono float32 little-endian PCM."""
        n = len(pcm_block) // 4
        if n == 0:
            return
        buffer = (ctypes.c_float * n).from_buffer_copy(pcm_block)
        self.lib.tinyasr_file_push(file.ptr, ctypes.cast(buffer, ctypes.POINTER(ctypes.c_float)), SZ0(n))

    def next_pieces(self, file: TinyAsrFile) -> list[dict]:
        """Drain ready timed pieces: [{"text", "start", "end"}, ...] in seconds.

        Returns [] when the engine wants more audio first (NULL return).
        """
        raw = self.lib.tinyasr_file_next(file.ptr)
        if not raw:
            return []
        pieces = json.loads(ctypes.string_at(raw).decode("utf-8"))
        return pieces if isinstance(pieces, list) else []

    def finish(self, file: TinyAsrFile) -> None:
        self.lib.tinyasr_file_finish(file.ptr)

    def position(self, file: TinyAsrFile) -> float:
        return float(self.lib.tinyasr_file_position(file.ptr))


def SZ0(n: int) -> ctypes.c_size_t:  # tiny helper keeps push() readable
    return ctypes.c_size_t(n)

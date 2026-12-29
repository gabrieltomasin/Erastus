import logging
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from app.config import settings
from app.services.tinyasr import PUSH_SAMPLE_RATE, TinyAsrError, TinyAsrLibrary

logger = logging.getLogger(__name__)


class TranscriptionError(RuntimeError):
    pass


@dataclass
class TranscriptionResult:
    text: str
    language: str
    duration: float
    segments: list[dict] = field(default_factory=list)


class Transcriber:
    """Local transcription with tinyasr (Rust, INT4, GPLv3) via its C API.

    No third-party wrapper: the ctypes binding lives in app.services.tinyasr.
    Audio is decoded with ffmpeg to 16 kHz mono float32 PCM and streamed into
    the engine in blocks, so RAM stays flat for hour-long files. The engine
    runs Silero VAD internally and does its own sliding-window second pass,
    which is why this class has no chunk planning, no torch and no GPU
    requirements at all.
    """

    def __init__(self):
        self._engine: TinyAsrLibrary | None = None
        self._models = None

    # -- engine lifecycle -----------------------------------------------------

    def _load_engine(self):
        """Lazy-load the native library + model weights. Heavy work stays here
        so unit tests can monkeypatch this method entirely."""
        if self._engine is None:
            logger.info(
                f"Loading tinyasr: lib={settings.TINYASR_LIB_PATH} "
                f"model={settings.TINYASR_MODEL_PATH}"
            )
            lib = TinyAsrLibrary(settings.TINYASR_LIB_PATH)
            models = lib.load_models(
                settings.TINYASR_MODEL_PATH,
                settings.TINYASR_VAD_PATH,
                settings.TINYASR_PARA_PATH or None,
            )
            threads = settings.TINYASR_THREADS or (os.cpu_count() or 1)
            lib.set_threads(models, threads)
            langs = lib.languages(models)
            logger.info(
                f"tinyasr loaded (threads={threads}, languages={','.join(langs) or '?'})"
            )
            self._engine, self._models = lib, models
        return self._engine, self._models

    # -- public API ------------------------------------------------------------

    def transcribe(self, audio_path: str, language: str | None = None) -> TranscriptionResult:
        path = Path(audio_path)
        if not path.exists():
            raise FileNotFoundError(f"Audio file not found: {audio_path}")

        lang = (language or settings.TRANSCRIBE_LANGUAGE).strip().lower()
        # tinyasr never guesses the language: one explicit code per recognition
        if lang in ("", "auto"):
            raise TranscriptionError(
                "tinyasr requires an explicit language; set TRANSCRIBE_LANGUAGE "
                "(e.g. 'pt') instead of 'auto'"
            )
        if not self._has_ffmpeg():
            raise TranscriptionError("ffmpeg is required to decode audio for tinyasr")

        duration = self._probe_duration(path)
        logger.info(f"Starting transcription: {audio_path} (language={lang})")
        lib, models = self._load_engine()

        try:
            file = lib.new_file(models, lang, beam=settings.TINYASR_BEAM)
        except TinyAsrError as e:
            raise TranscriptionError(str(e)) from e

        pieces: list[dict] = []
        pushed_seconds = 0.0
        block_bytes = int(settings.TINYASR_PUSH_SECONDS * PUSH_SAMPLE_RATE) * 4

        try:
            proc = subprocess.Popen(
                [
                    "ffmpeg", "-v", "error",
                    "-i", str(path),
                    "-vn", "-ac", "1", "-ar", str(PUSH_SAMPLE_RATE),
                    "-f", "f32le", "pipe:1",
                ],
                stdout=subprocess.PIPE,
            )
            assert proc.stdout is not None
            try:
                while True:
                    block_data = proc.stdout.read(block_bytes)
                    if not block_data:
                        break
                    lib.push(file, block_data)
                    pushed_seconds += len(block_data) / 4 / PUSH_SAMPLE_RATE
                    pieces.extend(lib.next_pieces(file))
                    position = lib.position(file)
                    if position > 0:
                        pct = f" ({min(1.0, position / duration) * 100:.0f}%)" if duration else ""
                        logger.info(f"tinyasr decoded {position:.0f}s{pct}")
            finally:
                proc.stdout.close()
                proc.wait()
            if proc.returncode != 0:
                raise TranscriptionError(
                    f"ffmpeg exited with {proc.returncode} while decoding {path.name}"
                )
            if pushed_seconds == 0:
                raise TranscriptionError(f"ffmpeg decoded no audio from {path}")

            lib.finish(file)
            pieces.extend(lib.next_pieces(file))
        except TinyAsrError as e:
            raise TranscriptionError(str(e)) from e

        pieces = [
            {
                "text": str(p.get("text", "")).strip(),
                "start": float(p.get("start", 0.0)),
                "end": float(p.get("end", 0.0)),
            }
            for p in pieces
            if str(p.get("text", "")).strip()
        ]
        pieces.sort(key=lambda p: p["start"])

        text = " ".join(p["text"] for p in pieces)
        segments = self._group_words(pieces)
        logger.info(
            f"Transcription complete: {len(text)} chars, {duration:.1f}s audio, "
            f"{len(segments)} segments"
        )
        return TranscriptionResult(text=text, language=lang, duration=duration, segments=segments)

    # -- segment grouping --------------------------------------------------------

    @staticmethod
    def _group_words(words: list[dict], max_gap: float = 2.0, max_len: float = 30.0) -> list[dict]:
        """Group timed pieces into transcript segments for the interleaving worker."""
        segments: list[dict] = []
        current: dict | None = None
        for w in words:
            if current is not None and (
                w["start"] - current["end"] > max_gap
                or w["end"] - current["start"] > max_len
            ):
                segments.append(current)
                current = None
            if current is None:
                current = {"start": round(w["start"], 3), "end": round(w["end"], 3), "text": w["text"]}
            else:
                current["end"] = round(w["end"], 3)
                current["text"] += f" {w['text']}"
        if current is not None:
            segments.append(current)
        return segments

    # -- audio probing -------------------------------------------------------------

    @staticmethod
    def _has_ffmpeg() -> bool:
        try:
            subprocess.run(["ffmpeg", "-version"], check=True, capture_output=True)
            return True
        except (OSError, subprocess.CalledProcessError):
            return False

    @staticmethod
    def _probe_duration(path: Path) -> float:
        try:
            out = subprocess.run(
                [
                    "ffprobe", "-v", "error",
                    "-show_entries", "format=duration",
                    "-of", "csv=p=0",
                    str(path),
                ],
                check=True, capture_output=True, text=True,
            )
            return float(out.stdout.strip())
        except (OSError, subprocess.CalledProcessError, ValueError):
            logger.warning(f"ffprobe failed for {path}; duration reported as 0")
            return 0.0

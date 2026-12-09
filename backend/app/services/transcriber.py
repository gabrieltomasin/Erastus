import logging
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

TORCH_DTYPE_MAP = {
    "float16": "float16",
    "bfloat16": "bfloat16",
    "float32": "float32",
}


class TranscriptionError(RuntimeError):
    pass


@dataclass
class TranscriptionResult:
    text: str
    language: str
    duration: float
    segments: list[dict] = field(default_factory=list)


class Transcriber:
    """Local transcription with Cohere Transcribe 2 Nano (open weights, Apache 2.0).

    Runs the HF `transformers` implementation of CohereLabs/cohere-transcribe-2.0-nano.
    Audio longer than 35s is split by the processor at quiet points and timestamps
    are mapped back to the full clip, so there is no manual chunking or file-size
    limit. Word-level timestamps (10ms) are grouped into segments for the
    transcript interleaving done by the worker.
    """

    def __init__(self, model_name: str | None = None):
        self.model_name = model_name or settings.TRANSCRIBE_MODEL
        self._model = None
        self._processor = None

    # -- model lifecycle ---------------------------------------------------

    def _load_model(self):
        if self._model is None:
            import torch
            from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor

            device = self._resolve_device(torch)
            dtype_name = settings.TRANSCRIBE_DTYPE or ("float16" if device == "cuda" else "float32")
            dtype = getattr(torch, TORCH_DTYPE_MAP[dtype_name])

            logger.info(
                f"Loading transcription model: {self.model_name} "
                f"(device={device}, dtype={dtype_name})"
            )
            self._processor = AutoProcessor.from_pretrained(self.model_name)
            self._model = AutoModelForSpeechSeq2Seq.from_pretrained(
                self.model_name,
                dtype=dtype,
                device_map=device,
            )
            self._model.eval()
            logger.info("Transcription model loaded")
        return self._model, self._processor

    @staticmethod
    def _resolve_device(torch) -> str:
        device = settings.TRANSCRIBE_DEVICE
        if device not in ("auto", "cuda", "cpu"):
            raise TranscriptionError(f"Invalid TRANSCRIBE_DEVICE: {device!r}")
        if device == "cuda" and not torch.cuda.is_available():
            logger.warning("TRANSCRIBE_DEVICE=cuda but CUDA is unavailable; falling back to CPU")
            return "cpu"
        if device == "auto":
            return "cuda" if torch.cuda.is_available() else "cpu"
        return device

    # -- public API ----------------------------------------------------------

    def transcribe(self, audio_path: str, language: str | None = None) -> TranscriptionResult:
        path = Path(audio_path)
        if not path.exists():
            raise FileNotFoundError(f"Audio file not found: {audio_path}")

        lang = (language or settings.TRANSCRIBE_LANGUAGE).strip().lower()
        lang = None if lang in ("", "auto") else lang
        duration = self._probe_duration(path)

        logger.info(f"Starting transcription: {audio_path} (language={lang or 'auto'})")
        model, processor = self._load_model()

        with tempfile.TemporaryDirectory(prefix="erastus-transcribe-") as tmp:
            source = self._ensure_decodable(path, Path(tmp))
            text, words = self._run_inference(model, processor, source, lang, duration)

        segments = self._group_words(words)
        logger.info(
            f"Transcription complete: {len(text)} chars, {duration:.1f}s audio, "
            f"{len(segments)} segments"
        )
        return TranscriptionResult(
            text=text,
            language=lang or "auto",
            duration=duration,
            segments=segments,
        )

    # -- inference -----------------------------------------------------------

    def _run_inference(self, model, processor, audio_path: Path, lang: str | None, duration: float) -> tuple[str, list[dict]]:
        import torch

        kwargs = {"language": lang, "transcript_mode": settings.TRANSCRIPT_MODE}
        try:
            inputs = processor.apply_transcription_request(str(audio_path), **kwargs)
        except Exception as e:
            if audio_path.suffix.lower() == ".wav":
                raise
            logger.warning(f"Processor could not load {audio_path.suffix} directly ({e}); converting to wav")
            inputs = None

        if inputs is None:
            converted = self._convert_to_wav(audio_path)
            inputs = processor.apply_transcription_request(str(converted), **kwargs)

        inputs = inputs.to(model.device, dtype=model.dtype)
        with torch.inference_mode():
            outputs = model.generate(
                **inputs,
                num_beams=settings.TRANSCRIBE_NUM_BEAMS,
                return_alignment_logits=True,
            )

        transcripts = processor.decode(
            outputs.sequences,
            skip_special_tokens=True,
            audio_chunk_index=inputs["audio_chunk_index"],
        )
        text = transcripts[0].strip() if isinstance(transcripts, list) else str(transcripts).strip()

        words = self._extract_words(processor, outputs, inputs, lang, text, duration)
        return text, words

    def _extract_words(
        self, processor, outputs, inputs, lang: str | None, text: str, duration: float
    ) -> list[dict]:
        """Align word timestamps; degrade to a single segment if alignment fails."""
        try:
            timestamps = processor.align_word_timestamps(
                [text],
                outputs.alignment_logits,
                inputs["attention_mask"],
                language=lang,
                audio_chunk_index=inputs["audio_chunk_index"],
            )
            info = timestamps[0] if isinstance(timestamps, list) else timestamps
            chunks = info.get("chunks", []) if isinstance(info, dict) else []
            words = []
            for c in chunks:
                start, end = c.get("timestamp", (None, None))
                if start is None or end is None:
                    continue
                words.append({"start": float(start), "end": float(end), "text": str(c.get("text", "")).strip()})
            if not words:
                raise TranscriptionError("alignment returned no word timestamps")
            words.sort(key=lambda w: w["start"])
            return words
        except Exception as e:
            logger.warning(f"Word alignment failed ({e}); using a single segment for the whole file")
            return (
                [{"start": 0.0, "end": duration, "text": text}]
                if text
                else []
            )

    # -- segment grouping ------------------------------------------------------

    @staticmethod
    def _group_words(words: list[dict], max_gap: float = 2.0, max_len: float = 30.0) -> list[dict]:
        """Group word timestamps into transcript segments for the interleaving worker."""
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

    # -- audio decoding helpers --------------------------------------------------

    def _ensure_decodable(self, path: Path, work_dir: Path) -> Path:
        """Leave the file as-is; exotic containers are converted lazily on failure."""
        return path

    def _convert_to_wav(self, path: Path) -> Path:
        if not self._has_ffmpeg():
            raise TranscriptionError(
                f"Could not decode {path.name} and ffmpeg is not available to convert it"
            )
        out = path.with_suffix(".converted.wav")
        cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-i", str(path),
            "-vn", "-ac", "1", "-ar", "16000",
            str(out),
        ]
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        return out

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

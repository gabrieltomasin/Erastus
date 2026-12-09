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
        self._vad = None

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
        import numpy as np

        path = Path(audio_path)
        if not path.exists():
            raise FileNotFoundError(f"Audio file not found: {audio_path}")

        lang = (language or settings.TRANSCRIBE_LANGUAGE).strip().lower()
        lang = None if lang in ("", "auto") else lang
        duration = self._probe_duration(path)

        logger.info(f"Starting transcription: {audio_path} (language={lang or 'auto'})")
        model, processor = self._load_model()

        text_parts: list[str] = []
        words: list[dict] = []
        vad_ready = self._vad_ready()

        with tempfile.TemporaryDirectory(prefix="erastus-transcribe-") as tmp:
            chunks = self._plan_chunks(path, duration, Path(tmp))
            offset = 0.0
            for i, chunk in enumerate(chunks):
                chunk_duration = self._probe_duration(chunk) if len(chunks) > 1 else duration
                if len(chunks) > 1:
                    logger.info(
                        f"Transcribing chunk {i + 1}/{len(chunks)} "
                        f"(offset {offset:.1f}s, {chunk_duration:.1f}s)"
                    )

                # Silero VAD: skip silent chunks, trim silence at the edges
                audio: np.ndarray | Path = chunk
                trim_start = 0.0
                infer_duration = chunk_duration
                if vad_ready:
                    speech = self._chunk_speech(chunk)
                    if speech is None:
                        logger.info(f"Chunk {i + 1}/{len(chunks)} skipped: no speech detected")
                        offset += chunk_duration
                        continue
                    audio, trim_start = speech
                    infer_duration = len(audio) / 16000.0

                chunk_text, chunk_words = self._run_inference(
                    model, processor, audio, lang, infer_duration
                )
                if chunk_text.strip():
                    text_parts.append(chunk_text.strip())
                for w in chunk_words:
                    words.append({
                        "start": offset + trim_start + w["start"],
                        "end": offset + trim_start + w["end"],
                        "text": w["text"],
                    })
                offset += chunk_duration
                self._free_memory()

        text = " ".join(text_parts)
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

    # -- chunk planning ------------------------------------------------------

    def _plan_chunks(self, path: Path, duration: float, work_dir: Path) -> list[Path]:
        """Keep per-call memory bounded: long audio is split into chunks before
        the model, cut at silence boundaries when ffmpeg can find them.

        Short audio (or anything when ffmpeg is unavailable) goes through in a
        single pass, letting the processor's internal 35s splitting do its job.
        """
        max_chunk = settings.TRANSCRIBE_MAX_CHUNK_SECONDS
        if duration <= max_chunk:
            return [path]
        if not self._has_ffmpeg():
            logger.warning(
                f"Audio is {duration:.0f}s but ffmpeg is unavailable; transcribing in a "
                "single pass (may require a lot of VRAM for long audio)"
            )
            return [path]

        work_dir.mkdir(parents=True, exist_ok=True)
        cuts = self._silence_cut_points(path, duration, max_chunk)

        chunks: list[Path] = []
        start = 0.0
        for cut in cuts + [duration]:
            out = work_dir / f"chunk_{len(chunks):04d}.wav"
            subprocess.run(
                [
                    "ffmpeg", "-y", "-v", "error",
                    "-ss", f"{start:.3f}",
                    "-t", f"{max(cut - start, 0.1):.3f}",
                    "-i", str(path),
                    "-vn", "-ac", "1", "-ar", "16000",
                    str(out),
                ],
                check=True, capture_output=True, text=True,
            )
            chunks.append(out)
            start = cut

        logger.info(
            f"Split {duration:.0f}s of audio into {len(chunks)} chunks "
            f"(max {max_chunk}s, cut at silences)"
        )
        return chunks

    @staticmethod
    def _silence_cut_points(path: Path, duration: float, max_chunk: float) -> list[float]:
        """Pick cut times near every k*max_chunk boundary, preferring the middle
        of a silence interval so no word is sliced in half."""
        probe = subprocess.run(
            [
                "ffmpeg", "-i", str(path),
                "-af", "silencedetect=noise=-35dB:d=0.4",
                "-f", "null", "-",
            ],
            capture_output=True, text=True,
        )
        silences: list[tuple[float, float]] = []
        start = None
        for line in probe.stderr.splitlines():
            if "silence_start:" in line:
                try:
                    start = float(line.split("silence_start:", 1)[1].strip().split(" ")[0])
                except ValueError:
                    start = None
            elif "silence_end:" in line and start is not None:
                try:
                    end = float(line.split("silence_end:", 1)[1].split("|")[0].strip())
                    silences.append((start, end))
                except ValueError:
                    pass
                start = None

        cuts: list[float] = []
        boundary = max_chunk
        while boundary < duration - 30:  # avoid a tiny trailing chunk
            candidates = [
                (s + e) / 2 for s, e in silences
                if boundary - 60 <= (s + e) / 2 <= boundary + 60
            ]
            cut = min(candidates, key=lambda c: abs(c - boundary)) if candidates else boundary
            if cuts and cut - cuts[-1] < 10:
                cut = boundary  # silences clustered too close; fall back to a hard cut
            cuts.append(cut)
            boundary = cut + max_chunk
        return cuts

    def _free_memory(self):
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass

    # -- Silero VAD ------------------------------------------------------------

    def _vad_ready(self) -> bool:
        """True when VAD is enabled AND usable (silero-vad importable, ffmpeg present)."""
        return self._load_vad() is not False and self._has_ffmpeg()

    def _load_vad(self):
        """Lazily load the Silero VAD model. Returns False if disabled/unavailable."""
        if self._vad is None:
            if not settings.TRANSCRIBE_VAD:
                self._vad = False
            else:
                try:
                    from silero_vad import load_silero_vad

                    self._vad = load_silero_vad()
                    logger.info("Silero VAD loaded")
                except Exception as e:
                    logger.warning(
                        f"Silero VAD unavailable ({e}); chunks are transcribed in full"
                    )
                    self._vad = False
        return self._vad

    def _chunk_speech(self, path: Path) -> tuple["np.ndarray", float] | None:
        """Decode a chunk to 16kHz mono and trim everything Silero VAD marks
        as non-speech. Returns (trimmed waveform, trim offset in seconds),
        or None when the chunk contains no speech at all."""
        import numpy as np
        from silero_vad import get_speech_timestamps

        audio = self._decode_pcm(path)
        segments = get_speech_timestamps(
            audio,
            self._load_vad(),
            threshold=settings.TRANSCRIBE_VAD_THRESHOLD,
            sampling_rate=16000,
            min_silence_duration_ms=settings.TRANSCRIBE_VAD_MIN_SILENCE_MS,
        )
        if not segments:
            return None

        pad = int(settings.TRANSCRIBE_VAD_SPEECH_PAD_MS * 16000 / 1000)
        start = max(0, int(segments[0]["start"]) - pad)
        end = min(len(audio), int(segments[-1]["end"]) + pad)
        if end <= start:
            return None
        return audio[start:end], start / 16000.0

    def _decode_pcm(self, path: Path) -> "np.ndarray":
        """Decode any audio file to raw 16kHz mono float32 PCM via ffmpeg."""
        import numpy as np

        result = subprocess.run(
            [
                "ffmpeg", "-v", "error",
                "-i", str(path),
                "-vn", "-ac", "1", "-ar", "16000",
                "-f", "f32le", "pipe:1",
            ],
            capture_output=True,
        )
        # writable copy: Silero converts the array to a tensor and warns on
        # read-only buffers (np.frombuffer returns one)
        audio = np.frombuffer(result.stdout, dtype=np.float32).copy()
        if audio.size == 0:
            raise TranscriptionError(f"ffmpeg decoded no audio from {path}")
        return audio

    # -- inference -----------------------------------------------------------

    def _run_inference(self, model, processor, audio: "np.ndarray | Path", lang: str | None, duration: float) -> tuple[str, list[dict]]:
        import numpy as np
        import torch

        kwargs = {"language": lang, "transcript_mode": settings.TRANSCRIPT_MODE}
        if isinstance(audio, np.ndarray):
            inputs = processor.apply_transcription_request(audio, **kwargs)
        else:
            try:
                inputs = processor.apply_transcription_request(str(audio), **kwargs)
            except Exception as e:
                if audio.suffix.lower() == ".wav":
                    raise
                logger.warning(f"Processor could not load {audio.suffix} directly ({e}); converting to wav")
                inputs = None

            if inputs is None:
                converted = self._convert_to_wav(audio)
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

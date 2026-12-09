"""Unit tests for the local Cohere Transcribe 2 Nano transcriber (no model download)."""

import types
from pathlib import Path

import pytest

from app.config import settings
from app.services.transcriber import Transcriber, TranscriptionError


# -- segment grouping -------------------------------------------------------


class TestGroupWords:
    def test_merges_continuous_words(self):
        words = [
            {"start": 0.0, "end": 0.5, "text": "olá"},
            {"start": 0.6, "end": 1.0, "text": "mundo"},
        ]
        segs = Transcriber._group_words(words)
        assert len(segs) == 1
        assert segs[0]["text"] == "olá mundo"
        assert segs[0]["start"] == 0.0
        assert segs[0]["end"] == 1.0

    def test_splits_on_silence_gap(self):
        words = [
            {"start": 0.0, "end": 1.0, "text": "primeira"},
            {"start": 5.0, "end": 6.0, "text": "segunda"},  # 4s gap > max_gap
        ]
        segs = Transcriber._group_words(words)
        assert len(segs) == 2
        assert segs[0]["text"] == "primeira"
        assert segs[1]["text"] == "segunda"

    def test_splits_on_max_length(self):
        words = [
            {"start": 0.0, "end": 29.0, "text": "a"},
            {"start": 29.2, "end": 35.0, "text": "b"},  # segment would exceed 30s
        ]
        segs = Transcriber._group_words(words)
        assert len(segs) == 2

    def test_empty_input(self):
        assert Transcriber._group_words([]) == []


# -- transcribe() with a mocked model ---------------------------------------


class FakeInputs(dict):
    def to(self, device, dtype=None):
        return self


class FakeOutputs:
    def __init__(self):
        self.sequences = "seq"
        self.alignment_logits = "logits"


class FakeProcessor:
    """Mimics the Cohere ASR processor surface used by Transcriber."""

    def __init__(self, align_ok=True):
        self.align_ok = align_ok
        self.last_request = None

    def apply_transcription_request(self, audio, language=None, transcript_mode=None):
        self.last_request = {"audio": audio, "language": language, "mode": transcript_mode}
        return FakeInputs(audio_chunk_index=[0], attention_mask="mask")

    def decode(self, sequences, skip_special_tokens=True, audio_chunk_index=None):
        return ["  uma espada brilhando na escuridão.  "]

    def align_word_timestamps(self, transcripts, alignment_logits, attention_mask, language=None, audio_chunk_index=None):
        if not self.align_ok:
            raise RuntimeError("alignment boom")
        return [{
            "chunks": [
                {"text": "uma", "timestamp": (0.0, 0.4)},
                {"text": "espada", "timestamp": (0.5, 1.0)},
                {"text": "brilhando", "timestamp": (0.9, 1.5)},
                {"text": "na", "timestamp": (4.0, 4.2)},
                {"text": "escuridão.", "timestamp": (4.2, 5.0)},
            ],
        }]


class FakeModel:
    device = "cpu"
    dtype = "float32"

    def generate(self, **kwargs):
        return FakeOutputs()


@pytest.fixture(autouse=True)
def fake_torch(monkeypatch):
    """Unit tests mock the model, so torch is stubbed with just inference_mode."""
    import contextlib
    import sys

    fake = types.SimpleNamespace(
        inference_mode=contextlib.nullcontext,
        cuda=types.SimpleNamespace(is_available=lambda: False, empty_cache=lambda: None),
    )
    monkeypatch.setitem(sys.modules, "torch", fake)


@pytest.fixture
def transcriber(monkeypatch):
    t = Transcriber()
    processor = FakeProcessor()
    monkeypatch.setattr(t, "_load_model", lambda: (FakeModel(), processor))
    monkeypatch.setattr(Transcriber, "_probe_duration", staticmethod(lambda p: 6.0))
    t._test_processor = processor
    return t


@pytest.fixture
def wav_file(tmp_path):
    p = tmp_path / "sessao.wav"
    p.write_bytes(b"RIFFfake")
    return str(p)


async def test_transcribe_happy_path(transcriber, wav_file):
    result = transcriber.transcribe(wav_file)

    assert result.text == "uma espada brilhando na escuridão."
    assert result.language == "pt"
    assert result.duration == 6.0
    # 'brilhando' -> 'na' has a 2.5s gap -> two segments
    assert len(result.segments) == 2
    assert result.segments[0]["text"] == "uma espada brilhando"
    assert result.segments[1]["text"] == "na escuridão."
    assert result.segments[1]["start"] == 4.0


async def test_language_forwarded_to_request(transcriber, wav_file):
    transcriber.transcribe(wav_file)
    assert transcriber._test_processor.last_request["language"] == "pt"
    assert transcriber._test_processor.last_request["mode"] == "verbatim"


async def test_language_auto_maps_to_none(monkeypatch, wav_file):
    t = Transcriber()
    processor = FakeProcessor()
    monkeypatch.setattr(t, "_load_model", lambda: (FakeModel(), processor))
    monkeypatch.setattr(Transcriber, "_probe_duration", staticmethod(lambda p: 6.0))
    monkeypatch.setattr(settings, "TRANSCRIBE_LANGUAGE", "auto")

    result = t.transcribe(wav_file)
    assert processor.last_request["language"] is None
    assert result.language == "auto"


async def test_transcribe_alignment_failure_falls_back_to_single_segment(monkeypatch, wav_file):
    t = Transcriber()
    monkeypatch.setattr(t, "_load_model", lambda: (FakeModel(), FakeProcessor(align_ok=False)))
    monkeypatch.setattr(Transcriber, "_probe_duration", staticmethod(lambda p: 6.0))

    result = t.transcribe(wav_file)
    assert result.text == "uma espada brilhando na escuridão."
    assert result.segments == [{
        "start": 0.0,
        "end": 6.0,
        "text": "uma espada brilhando na escuridão.",
    }]


def test_transcribe_missing_file(transcriber):
    with pytest.raises(FileNotFoundError):
        transcriber.transcribe("/nonexistent/audio.wav")


def test_device_resolution_cpu(monkeypatch):
    fake_torch = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False))
    monkeypatch.setattr(settings, "TRANSCRIBE_DEVICE", "auto")
    assert Transcriber._resolve_device(fake_torch) == "cpu"


def test_device_resolution_cuda_requested_but_unavailable(monkeypatch):
    fake_torch = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False))
    monkeypatch.setattr(settings, "TRANSCRIBE_DEVICE", "cuda")
    assert Transcriber._resolve_device(fake_torch) == "cpu"


def test_device_resolution_invalid(monkeypatch):
    fake_torch = types.SimpleNamespace(cuda=types.SimpleNamespace(is_available=lambda: False))
    monkeypatch.setattr(settings, "TRANSCRIBE_DEVICE", "bogus")
    with pytest.raises(TranscriptionError):
        Transcriber._resolve_device(fake_torch)


# -- chunk planning -----------------------------------------------------------


def _fake_ffmpeg_run(result):
    def fake_run(cmd, **kwargs):
        return types.SimpleNamespace(stderr=result, stdout="")
    return fake_run


def test_silence_cut_points_prefers_silence_middle(monkeypatch):
    stderr = (
        "[silencedetect @ 0x0] silence_start: 280.1\n"
        "[silencedetect @ 0x0] silence_end: 284.3 | silence_duration: 4.2\n"
    )
    monkeypatch.setattr("app.services.transcriber.subprocess.run", _fake_ffmpeg_run(stderr))
    cuts = Transcriber._silence_cut_points(Path("audio.wav"), duration=700.0, max_chunk=300.0)
    # first cut rides the silence near the 300s boundary; the next boundary
    # (582.2s) finds no silence in its ±60s window and falls back to a hard cut
    assert cuts == pytest.approx([282.2, 582.2])


def test_silence_cut_points_without_silence_hard_cuts(monkeypatch):
    monkeypatch.setattr("app.services.transcriber.subprocess.run", _fake_ffmpeg_run(""))
    cuts = Transcriber._silence_cut_points(Path("audio.wav"), duration=700.0, max_chunk=300.0)
    assert cuts == [300.0, 600.0]


def test_plan_chunks_short_audio_returns_original(tmp_path, monkeypatch):
    called = {"ffmpeg": False}

    def no_ffmpeg(cmd, **kwargs):
        called["ffmpeg"] = True
        raise AssertionError("ffmpeg should not run for short audio")

    monkeypatch.setattr("app.services.transcriber.subprocess.run", no_ffmpeg)
    f = tmp_path / "a.wav"
    f.write_bytes(b"x")
    assert Transcriber()._plan_chunks(f, duration=10.0, work_dir=tmp_path) == [f]
    assert not called["ffmpeg"]

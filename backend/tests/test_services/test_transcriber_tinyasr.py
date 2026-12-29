"""Unit tests for the tinyasr transcriber (no native library, no model download).

The ctypes binding is never exercised here: `_load_engine` is monkeypatched with
a fake library object, and the ffmpeg PCM stream is stubbed — same philosophy as
the previous engine's test suite.
"""

from pathlib import Path

import pytest

from app.config import settings
from app.services.transcriber import Transcriber, TranscriptionError


PCM_SAMPLE_RATE = 16000


def _block(seconds: float) -> bytes:
    return b"\x00\x00\x80\x3f" * int(seconds * PCM_SAMPLE_RATE)  # f32 1.0 samples


class FakeDrainFile:
    """Piece queue that empties after the first drain call."""

    def __init__(self, queue):
        self._queue = list(queue)
        self.pushed = []

    def push(self, block: bytes):
        self.pushed.append(block)

    def next_pieces(self):
        out, self._queue = self._queue, []
        return out


class FakeLib:
    def __init__(self, file: FakeDrainFile):
        self._file = file
        self.threads = None
        self.loaded_with = None

    def load_models(self, model_path, vad_path, para_path=None):
        self.loaded_with = (model_path, vad_path, para_path)
        return object()

    def set_threads(self, models, threads):
        self.threads = threads

    def languages(self, models):
        return ["en", "es", "it", "pt"]

    def new_file(self, models, lang, beam=0):
        self.lang = lang
        self.beam = beam
        return self._file

    def push(self, file, block):
        file.push(block)

    def next_pieces(self, file):
        return file.next_pieces()

    def finish(self, file):
        pass

    def position(self, file):
        return 0.0


@pytest.fixture
def tiny_env(monkeypatch, tmp_path):
    """Existing audio file + stubbed engine and PCM stream."""
    wav = tmp_path / "session.wav"
    wav.write_bytes(b"RIFF")  # existence is all transcribe() checks

    pcm_blocks = [_block(30.0), _block(2.0)]  # 32s of "audio"

    pieces = [
        {"text": "o mestre abriu a sessão", "start": 0.2, "end": 1.4},
        {"text": "e todos rolaram iniciativa", "start": 1.8, "end": 3.2},
    ]
    fake_file = FakeDrainFile(pieces)
    fake_lib = FakeLib(fake_file)

    t = Transcriber()
    monkeypatch.setattr(t, "_load_engine", lambda: (fake_lib, fake_lib.loaded_with))
    monkeypatch.setattr(Transcriber, "_probe_duration", staticmethod(lambda p: 32.0))
    # _has_ffmpeg must not touch the real subprocess module (its Popen is faked here)
    monkeypatch.setattr(Transcriber, "_has_ffmpeg", staticmethod(lambda: True))
    monkeypatch.setattr(
        "app.services.transcriber.subprocess.Popen",
        lambda *a, **k: _FakePopen(pcm_blocks),
    )
    return t, fake_lib, fake_file, wav


class _FakeStdout:
    def __init__(self, blocks):
        self._blocks = list(blocks)

    def read(self, n):
        if not self._blocks:
            return b""
        return self._blocks.pop(0)

    def close(self):
        pass


class _FakePopen:
    def __init__(self, blocks):
        self.stdout = _FakeStdout(blocks)
        self.returncode = 0

    def wait(self):
        return 0


# -- transcribe() flow ---------------------------------------------------------


class TestTranscribe:
    def test_happy_path(self, tiny_env):
        t, fake_lib, fake_file, wav = tiny_env
        result = t.transcribe(str(wav))

        assert fake_lib.lang == "pt"
        assert result.language == "pt"
        assert result.duration == 32.0
        # both PCM blocks were streamed into the engine
        assert len(fake_file.pushed) == 2
        # pieces became the transcript
        assert "o mestre abriu a sessão" in result.text
        assert "rolaram iniciativa" in result.text
        # pieces were grouped into one segment (gap < 2s)
        assert len(result.segments) == 1
        assert result.segments[0]["start"] == 0.2
        assert abs(result.segments[0]["end"] - 3.2) < 0.01

    def test_pieces_are_timed_in_seconds(self, tiny_env):
        t, _, _, wav = tiny_env
        result = t.transcribe(str(wav))
        assert result.segments[0]["text"].startswith("o mestre")
        # every segment dict carries the worker-interleave keys
        assert set(result.segments[0]) == {"start", "end", "text"}

    def test_multiple_files_segments_independent(self, tiny_env):
        """Each transcribe() call owns its engine file; second call drains fresh."""
        t, fake_lib, fake_file, wav = tiny_env
        fake_file._queue = [{"text": "segundo arquivo", "start": 0.0, "end": 1.0}]
        r1 = t.transcribe(str(wav))
        fake_file._queue = [{"text": "outro conteúdo", "start": 0.0, "end": 1.0}]
        r2 = t.transcribe(str(wav))
        assert r1.text != r2.text


# -- language handling -----------------------------------------------------------


class TestLanguage:
    def test_auto_is_rejected(self, tiny_env):
        t, _, _, wav = tiny_env
        with pytest.raises(TranscriptionError, match="explicit language"):
            t.transcribe(str(wav), language="auto")

    def test_explicit_language_wins(self, tiny_env):
        t, fake_lib, _, wav = tiny_env
        t.transcribe(str(wav), language="pt")
        assert fake_lib.lang == "pt"


# -- error paths -------------------------------------------------------------------


class TestErrors:
    def test_missing_file(self):
        t = Transcriber()
        with pytest.raises(FileNotFoundError):
            t.transcribe("/nonexistent/audio.wav")

    def test_silent_audio_yields_empty_transcript(self, monkeypatch, tmp_path):
        wav = tmp_path / "silence.wav"
        wav.write_bytes(b"RIFF")
        fake_file = FakeDrainFile([])  # engine never emits a piece
        fake_lib = FakeLib(fake_file)
        t = Transcriber()
        monkeypatch.setattr(t, "_load_engine", lambda: (fake_lib, object()))
        monkeypatch.setattr(Transcriber, "_probe_duration", staticmethod(lambda p: 10.0))
        monkeypatch.setattr(Transcriber, "_has_ffmpeg", staticmethod(lambda: True))
        monkeypatch.setattr(
            "app.services.transcriber.subprocess.Popen",
            lambda *a, **k: _FakePopen([_block(10.0)]),
        )
        result = t.transcribe(str(wav))
        assert result.text == ""
        assert result.segments == []
        assert result.duration == 10.0


# -- segment grouping ----------------------------------------------------------------


class TestGroupWords:
    def test_merges_continuous_pieces(self):
        segs = Transcriber._group_words([
            {"start": 0.0, "end": 1.2, "text": "o gatekeeper"},
            {"start": 1.3, "end": 2.4, "text": "apareceu na campina"},
        ])
        assert len(segs) == 1
        assert segs[0]["text"] == "o gatekeeper apareceu na campina"

    def test_splits_on_gap(self):
        segs = Transcriber._group_words([
            {"start": 0.0, "end": 1.0, "text": "primeira fala"},
            {"start": 8.0, "end": 9.0, "text": "depois de um silêncio"},
        ])
        assert len(segs) == 2

    def test_empty_input(self):
        assert Transcriber._group_words([]) == []


# -- config surface -------------------------------------------------------------------


class TestConfig:
    def test_language_default_is_pt(self):
        assert settings.TRANSCRIBE_LANGUAGE == "pt"

    def test_auto_not_supported_by_engine(self):
        # documents the invariant: tinyasr needs one explicit language code
        assert settings.TRANSCRIBE_LANGUAGE != "auto"

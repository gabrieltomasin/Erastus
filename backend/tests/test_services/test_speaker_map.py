import pytest

from app.services.speaker_map import (
    apply_speaker_map,
    detect_speakers,
    validate_speaker_map,
)


class TestDetectSpeakers:
    def test_detects_bold_labels_in_order(self):
        text = "\n**speaker_1:** [00:12] ola\n**speaker_2:** [00:15] oi\n**speaker_1:** [00:20] eai"
        assert detect_speakers(text) == ["speaker_1", "speaker_2"]

    def test_detects_bare_labels(self):
        text = "speaker_3: bom jogo\nspeaker_7: vamos"
        assert detect_speakers(text) == ["speaker_3", "speaker_7"]

    def test_no_speakers_in_single_file_transcript(self):
        assert detect_speakers("Uma narracao sem falantes identificados.") == []

    def test_ignores_mention_mid_sentence(self):
        text = "Ele falou sobre speaker_2 durante a sessao mas nao virou label."
        assert detect_speakers(text) == []


class TestValidateSpeakerMap:
    def test_accepts_valid_map(self):
        validate_speaker_map({"speaker_1": "Kaelthar", "speaker_2": "Brix"})

    def test_rejects_bad_key(self):
        with pytest.raises(ValueError, match="Invalid speaker key"):
            validate_speaker_map({"player_1": "Kaelthar"})

    def test_rejects_empty_name(self):
        with pytest.raises(ValueError, match="non-empty"):
            validate_speaker_map({"speaker_1": "   "})


class TestApplySpeakerMap:
    MULTI = "\n**speaker_1:** [00:12] ola\n**speaker_2:** [00:15] oi"

    def test_replaces_mapped_labels(self):
        out = apply_speaker_map(self.MULTI, {"speaker_1": "Kaelthar", "speaker_2": "Brix"})
        assert "**Kaelthar:** [00:12] ola" in out
        assert "**Brix:** [00:15] oi" in out

    def test_keeps_unmapped_labels(self):
        out = apply_speaker_map(self.MULTI, {"speaker_1": "Kaelthar"})
        assert "**Kaelthar:**" in out
        assert "**speaker_2:**" in out

    def test_bare_labels_get_replaced(self):
        out = apply_speaker_map("speaker_1: ola", {"speaker_1": "Kaelthar"})
        assert out == "Kaelthar: ola"

    def test_empty_map_is_noop(self):
        assert apply_speaker_map(self.MULTI, None) == self.MULTI
        assert apply_speaker_map(self.MULTI, {}) == self.MULTI

    def test_strips_whitespace_in_names(self):
        out = apply_speaker_map(self.MULTI, {"speaker_1": "  Kaelthar  "})
        assert "**Kaelthar:**" in out

    def test_single_file_transcript_untouched(self):
        text = "Uma narracao continua, sem labels."
        assert apply_speaker_map(text, {"speaker_1": "Kaelthar"}) == text

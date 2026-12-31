"""Speaker label detection and renaming for session transcripts.

Multi-file sessions produce interleaved turns like ``**speaker_1:** [00:12] ...``
(see workers/transcribe.py). Single-file transcripts have no speaker labels.
"""

import re

# Matches the bold speaker labels written by the transcription worker,
# and the bare "speaker_N:" form as a fallback (e.g. hand-edited text).
SPEAKER_TURN_RE = re.compile(r"\*\*(speaker_\d+):\*\*|^(speaker_\d+):", re.MULTILINE)
SPEAKER_KEY_RE = re.compile(r"^speaker_\d+$")


def detect_speakers(transcription: str) -> list[str]:
    """Return the unique speaker labels in order of first appearance."""
    seen: list[str] = []
    for match in SPEAKER_TURN_RE.finditer(transcription):
        label = match.group(1) or match.group(2)
        if label not in seen:
            seen.append(label)
    return seen


def validate_speaker_map(speaker_map: dict[str, str]) -> None:
    """Raise ValueError if any key is not a speaker_N label or a value is empty."""
    for key, value in speaker_map.items():
        if not SPEAKER_KEY_RE.match(key):
            raise ValueError(f"Invalid speaker key: {key!r} (expected 'speaker_N')")
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Speaker {key} needs a non-empty name")


def apply_speaker_map(transcription: str, speaker_map: dict[str, str] | None) -> str:
    """Replace speaker_N labels with the mapped character names.

    Labels without a mapping are left untouched. Names are bolded in the
    turn-label position so the LLM sees them the same way it saw the labels.
    """
    if not speaker_map:
        return transcription

    names = {
        k: v.strip()
        for k, v in speaker_map.items()
        if isinstance(v, str) and v.strip() and SPEAKER_KEY_RE.match(k)
    }
    if not names:
        return transcription

    def _turn(match: re.Match) -> str:
        label = match.group(1) or match.group(2)
        name = names.get(label)
        if name is None:
            return match.group(0)
        return f"**{name}:**" if match.group(1) else f"{name}:"

    return SPEAKER_TURN_RE.sub(_turn, transcription)

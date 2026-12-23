"""The language a Parakeet transcript is stored with."""

import sys
from types import SimpleNamespace

import pytest

from cast2md.transcription.language import PARAKEET_LANGUAGES, detect_language
from cast2md.transcription.service import TranscriptionService, TranscriptSegment

GERMAN = (
    "Herzlich willkommen zu einer neuen Folge. Heute sprechen wir darüber, wie man "
    "gesund älter wird und welche Rolle der Schlaf dabei spielt."
)
ENGLISH = (
    "Welcome back to the show. Today we are talking about how people get older in "
    "good health and what role sleep plays in all of that."
)
FRENCH = (
    "Bienvenue dans ce nouvel épisode. Aujourd'hui, nous parlons du sommeil et de "
    "son rôle dans la santé des personnes âgées."
)


@pytest.mark.parametrize(("text", "expected"), [(GERMAN, "de"), (ENGLISH, "en"), (FRENCH, "fr")])
def test_detects_the_language(text, expected):
    language, probability = detect_language(text, PARAKEET_LANGUAGES)
    assert language == expected
    assert probability > 0.9


@pytest.mark.parametrize("text", ["", "Hallo.", "1234567890 " * 20])
def test_unknown_without_enough_text(text):
    assert detect_language(text, PARAKEET_LANGUAGES) == ("unknown", 0.0)


def test_language_outside_the_model_is_not_reported():
    assert detect_language(GERMAN, frozenset({"en"})) == ("unknown", 0.0)


def test_an_english_intro_does_not_decide():
    assert detect_language(ENGLISH * 5 + GERMAN * 200, PARAKEET_LANGUAGES)[0] == "de"


def test_parakeet_transcript_carries_the_detected_language(monkeypatch, tmp_path):
    class Audio:
        def __len__(self):
            return 60_000

    monkeypatch.setitem(
        sys.modules,
        "pydub",
        SimpleNamespace(AudioSegment=SimpleNamespace(from_file=lambda path: Audio())),
    )
    monkeypatch.setitem(
        sys.modules,
        "torch",
        SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: False)),
    )
    words = [TranscriptSegment(i, i + 1, word) for i, word in enumerate(GERMAN.split())]
    monkeypatch.setattr(TranscriptionService, "model", {"model": "parakeet-tdt-0.6b-v3"})
    monkeypatch.setattr(TranscriptionService, "_get_parakeet_model", lambda self, name: None)
    monkeypatch.setattr(
        TranscriptionService, "_transcribe_parakeet_file", lambda self, model, path: words
    )

    result = TranscriptionService()._transcribe_parakeet(tmp_path / "audio.wav")

    assert result.language == "de"
    assert "*Language: de (" in result.to_markdown()

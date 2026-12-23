"""Language of a transcript whose ASR model does not report one."""

from __future__ import annotations

# The languages of Parakeet TDT 0.6B v3, without Maltese, for which langdetect
# has no profile.
PARAKEET_LANGUAGES = frozenset(
    "bg cs da de el en es et fi fr hr hu it lt lv nl pl pt ro ru sk sl sv uk".split()
)

SAMPLE_CHARS = 10_000
MIN_CHARS = 50


def detect_language(text: str, languages: frozenset[str]) -> tuple[str, float]:
    """Return the language code and its probability, or ("unknown", 0.0).

    The sample is the middle of the text: intros and advertisements at the
    start can be in another language than the episode.
    """
    from langdetect import DetectorFactory, LangDetectException, detect_langs

    text = text.strip()
    if len(text) < MIN_CHARS:
        return "unknown", 0.0

    start = max(0, (len(text) - SAMPLE_CHARS) // 2)
    DetectorFactory.seed = 0  # the detector samples n-grams at random
    try:
        candidates = detect_langs(text[start : start + SAMPLE_CHARS])
    except LangDetectException:
        return "unknown", 0.0

    for candidate in candidates:
        if candidate.lang in languages:
            return candidate.lang, candidate.prob
    return "unknown", 0.0

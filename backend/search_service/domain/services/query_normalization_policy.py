from __future__ import annotations

import unicodedata

from search_service.domain.services.light_stemmer import LightEnglishStemmer

UNORDERED_MODES = ('all', 'any')


def _is_edge_punctuation(character: str) -> bool:
    return unicodedata.category(character)[0] in 'PS'


class QueryNormalizationPolicy:
    """Unordered tokens may be sorted; phrase order and nickname semantics are preserved.

    Version 2 (cache key prefix `cs:search:v2`):
    1. Unicode NFKC (full-width letters, ligatures, compatibility digits) and `casefold()`
       for every script: `ВІТАЛІТІ` == `віталіті`, `MIRAGE` == `mirage`.
    2. Punctuation and symbols are removed only at token edges: `"s1mple,"` -> `s1mple`,
       `m0NESY` -> `m0nesy`; inner characters of nicknames stay. A token of punctuation only
       (`/`, `—`) is dropped; the index tokenizer ignores it as well.
    3. `all`/`any`: duplicates are removed and tokens sorted (word order does not change the
       result set), for Latin and Cyrillic alike. `phrase`/`fuzzy`: order and repeats are kept.
    `cache_terms` additionally applies the light stemmer in `all`/`any` modes, so
    `Vitality matches` and `match Vitality` share one cache entry.
    """

    VERSION = 2

    def __init__(self, stemmer: LightEnglishStemmer | None = None):
        self.stemmer = stemmer or LightEnglishStemmer()

    def tokens(self, text: str) -> tuple[str, ...]:
        folded = unicodedata.normalize('NFKC', text).casefold()
        result = []
        for raw in folded.split():
            start, end = 0, len(raw)
            while start < end and _is_edge_punctuation(raw[start]):
                start += 1
            while end > start and _is_edge_punctuation(raw[end - 1]):
                end -= 1
            if start < end:
                result.append(raw[start:end])
        return tuple(result)

    def normalize(self, text: str, *, mode: str, language: str = 'en') -> tuple[str, ...]:
        tokens = self.tokens(text)
        if mode in UNORDERED_MODES:
            return tuple(sorted(set(tokens)))
        return tokens

    def cache_terms(self, text: str, *, mode: str, language: str = 'en') -> tuple[str, ...]:
        tokens = self.normalize(text, mode=mode, language=language)
        if mode not in UNORDERED_MODES or not language.startswith('en'):
            return tokens
        return tuple(sorted({self.stemmer.stem(token) for token in tokens}))

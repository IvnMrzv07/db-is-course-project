from __future__ import annotations


class LightEnglishStemmer:
    """Conservative plural/possessive stemmer for cache keys.

    It approximates the index-side `light_english` filter on the words where both agree
    (`matches` -> `match`, `tournaments` -> `tournament`, `team's` -> `team`). It never touches tokens
    with digits (nicknames such as `s1mple`, `m0nesy`), short tokens or non-Latin words: the index
    does not stem Cyrillic, so merging Cyrillic inflections in the cache would return results that
    Elasticsearch itself would not.
    """

    MIN_LENGTH = 4
    # Words whose final `s` is not a plural ending (or whose plural equals the singular).
    KEEP = frozenset({'series', 'species', 'news', 'chaos', 'lens'})

    def stem(self, token: str) -> str:
        if not token.isascii():
            return token
        token = token.removesuffix("'s").removesuffix("'")
        if not token.isalpha() or len(token) < self.MIN_LENGTH or token in self.KEEP:
            return token
        if token.endswith('ies') and len(token) > 4:
            return token[:-3] + 'y'
        if token.endswith(('sses', 'shes', 'ches', 'xes', 'zes')):
            return token[:-2]
        if token.endswith('s') and not token.endswith(('ss', 'us', 'is')):
            return token[:-1]
        return token

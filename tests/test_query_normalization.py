"""Search query normalization v2: Unicode/case folding for every script, edge punctuation, word order
in unordered modes, light stemming of cache keys and order preservation in phrase/fuzzy search."""
import pytest

from search_service.application.dtos.full_text_query import FullTextQuery
from search_service.domain.services.light_stemmer import LightEnglishStemmer
from search_service.domain.services.query_normalization_policy import QueryNormalizationPolicy
from search_service.infrastructure.cache.redis_search_state import KEY_PREFIX, cache_digest

policy = QueryNormalizationPolicy()


def key(**arguments) -> str:
    return cache_digest(FullTextQuery(**arguments))


def test_cyrillic_words_are_sorted_and_casefolded_in_unordered_modes():
    for mode in ('all', 'any'):
        assert policy.normalize('Мираж Віталіті', mode=mode) == policy.normalize('віталіті  МИРАЖ', mode=mode) \
            == ('віталіті', 'мираж')
    assert key(q='Мираж Віталіті') == key(q='Віталіті Мираж') == key(q='ВІТАЛІТІ мираж')
    assert FullTextQuery(q='Мираж Віталіті').normalized().q == 'віталіті мираж'
    # Mixed scripts sort deterministically too.
    assert key(q='Віталіті Mirage') == key(q='mirage ВІТАЛІТІ')


def test_unicode_nfkc_and_case_folding():
    assert policy.tokens('ＭＩＲＡＧＥ') == ('mirage',)  # full-width letters
    assert policy.tokens('Straße') == ('strasse',)  # casefold, not lower
    assert policy.tokens('ﬁnal') == ('final',)  # ligature
    assert key(q='MIRAGE Vitality') == key(q='mirage vitality')


def test_edge_punctuation_is_removed_but_nicknames_survive():
    assert policy.tokens('"s1mple," (ZywOo) — m0NESY!') == ('s1mple', 'zywoo', 'm0nesy')
    assert policy.tokens('«Мираж»') == ('мираж',)
    assert policy.tokens('team\'s') == ("team's",)  # inner apostrophe is part of the word
    assert policy.tokens('/ — ...') == ()
    assert policy.normalize('s1mple s1mple, ZywOo', mode='all') == ('s1mple', 'zywoo')  # duplicates removed


def test_light_stemmer_merges_plural_forms_only_where_safe():
    stem = LightEnglishStemmer().stem
    assert [stem(w) for w in ('matches', 'tournaments', 'rivalries', 'team\'s', 'teams')] == \
        ['match', 'tournament', 'rivalry', 'team', 'team']
    # Nicknames with digits, short words, "-ss/-us/-is" endings, exceptions and Cyrillic are untouched.
    assert [stem(w) for w in ('s1mple', 'g2', 'vs', 'boss', 'virtus', 'astralis', 'series', 'мажори')] == \
        ['s1mple', 'g2', 'vs', 'boss', 'virtus', 'astralis', 'series', 'мажори']


def test_cache_key_is_stemmed_and_versioned():
    assert KEY_PREFIX == 'cs:search:v2'
    assert key(q='Vitality matches') == key(q='match vitality') == key(q='MATCH, Vitality matches')
    assert key(q='Vitality matches', mode='any') == key(q='match Vitality', mode='any')
    # The engine still receives the unstemmed words: names are not stemmed in the index.
    assert FullTextQuery(q='Apeks matches').normalized().q == 'apeks matches'
    assert key(q='mirage', corpus_scope='synthetic-cs') != key(q='mirage')
    assert key(q='mirage', mode='all') != key(q='mirage', mode='any')


@pytest.mark.parametrize('mode', ['phrase', 'fuzzy'])
def test_phrase_and_fuzzy_keep_word_order_and_repeats(mode):
    assert policy.normalize('Natus Vincere natus', mode=mode) == ('natus', 'vincere', 'natus')
    assert FullTextQuery(q='Мираж Віталіті', mode=mode).normalized().q == 'мираж віталіті'
    assert key(q='Мираж Віталіті', mode=mode) != key(q='Віталіті Мираж', mode=mode)
    assert key(q='Vitality matches', mode=mode) != key(q='Vitality match', mode=mode)  # no stemming
    assert key(q='MIRAGE  Vitality', mode=mode) == key(q='mirage vitality', mode=mode)


def test_empty_query_stays_match_all():
    assert FullTextQuery(q='  ').normalized().q == ''
    assert FullTextQuery(q='— /').normalized().q == ''

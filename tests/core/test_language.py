"""El detector de idioma (#229): qué decide, y dónde se equivoca a sabiendas.

Los casos de inglés y de español tienen la forma de titulares de verdad; los de
otros idiomas son los doce ejemplos de `evaluation/eval_language.py`, con los que
se midió el detector. Los límites que declara el docstring de `core/language.py`
se fijan aquí también: si un cambio arregla alguno, el test falla para que el
docstring se corrija con él.
"""

from typing import get_args

import pytest

from backend.core.language import (
    ENGLISH,
    LANGUAGE_NAMES,
    SPANISH,
    UNDETERMINED,
    Language,
    count,
    detect_language,
)
from backend.evaluation.eval_language import OTHER_LANGUAGE_EXAMPLES

# Los límites del docstring, con lo que sale en cada uno. Dos son ejemplos de
# `eval_language.py`, y por eso quedan fuera del test de «otro idioma».
LIMITS = [
    # Un nombre propio con tilde, sin palabras funcionales.
    ("Peña Nieto wins", SPANISH),
    # Portugués con una palabra que comparte con el español: «para».
    ("Governo anuncia novas medidas para a economia", SPANISH),
    # «Otro idioma» sólo gana si supera a los dos: «ha» empata con «questo».
    ("Non crederai mai a cosa ha fatto questo cane", SPANISH),
    # «che» es italiano, y también argentino.
    ("Che Guevara", UNDETERMINED),
]


@pytest.mark.parametrize(
    "headline",
    [
        "You Won't Believe What This Dog Did When His Owner Came Home",
        "Messi's goal in the Champions League",
    ],
)
def test_an_english_headline_is_english(headline):
    assert detect_language(headline) == ENGLISH


@pytest.mark.parametrize(
    "headline",
    [
        "No vas a creer lo que hizo este perro cuando su dueño volvió a casa",
        "Último minuto: dimite el ministro",
        # Sin ninguna palabra de la lista: basta la tilde, o el signo de apertura.
        "Sánchez anuncia elecciones",
        "¿Sabías esto?",
    ],
)
def test_a_spanish_headline_is_spanish(headline):
    assert detect_language(headline) == SPANISH


@pytest.mark.parametrize(
    "headline",
    [
        "",
        "   ",
        "2026",
        "!!!",
        "COVID-19",
        "Barcelona 3 Real Madrid 1",
        "Federal Reserve Holds Interest Rates Steady",
        # «un» no está en ninguna lista: en un titular inglés suele ser «UN».
        "Un titular",
    ],
)
def test_without_any_evidence_it_is_english(headline):
    """El sistema nació para inglés: marcar como extranjero lo que no tiene
    pruebas de nada le quitaría el análisis a quien siempre lo tuvo."""
    assert count(headline) == {ENGLISH: 0, SPANISH: 0, UNDETERMINED: 0}
    assert detect_language(headline) == ENGLISH


@pytest.mark.parametrize(
    ("lang", "headline"),
    [
        example
        for example in OTHER_LANGUAGE_EXAMPLES
        if example[1] not in {headline for headline, _ in LIMITS}
    ],
)
def test_another_language_is_undetermined(lang, headline):
    assert detect_language(headline) == UNDETERMINED, lang


@pytest.mark.parametrize(("headline", "outcome"), LIMITS)
def test_the_docstring_limits_still_hold(headline, outcome):
    """Se equivoca a sabiendas, y lo dice su docstring."""
    assert detect_language(headline) == outcome


def test_a_single_letter_from_another_language_does_not_count():
    """Sin ninguna palabra de sus listas, una «ä» o una «ö» suele ser un nombre
    propio en un titular inglés."""
    headline = "Kimi Räikkönen wins in Monaco"

    assert count(headline)[UNDETERMINED] == 0
    assert detect_language(headline) == ENGLISH


def test_the_language_with_more_evidence_wins():
    headline = "The best tapas in Madrid: el secreto de la abuela"

    assert count(headline) == {ENGLISH: 2, SPANISH: 3, UNDETERMINED: 0}
    assert detect_language(headline) == SPANISH


def test_a_tie_between_english_and_spanish_is_english():
    """El mismo criterio que sin pruebas: ante la duda, el idioma del sistema."""
    headline = "Real Madrid wins the Copa del Rey"

    assert count(headline) == {ENGLISH: 1, SPANISH: 1, UNDETERMINED: 0}
    assert detect_language(headline) == ENGLISH


def test_each_language_has_its_name():
    """El motivo que ve quien manda otro idioma lo nombra con `LANGUAGE_NAMES`: un
    idioma sin nombre rompería la frase."""
    assert set(LANGUAGE_NAMES) == set(get_args(Language))

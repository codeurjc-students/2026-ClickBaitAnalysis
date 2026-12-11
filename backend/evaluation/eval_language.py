"""¿Distingue `core/idioma.detect_language` un titular inglés de uno español? (issue #229)

La regla se publicó en #229 antes de medir
(https://github.com/codeurjc-students/2026-ClickBaitAnalysis/issues/229#issuecomment-6039059405):

1. en inglés —Chakraborty `dev` (6.400) y `webis_dev` (3.896)—, como mucho un
   1 % de los titulares detectados como otro idioma, en cada uno;
2. en español —TA1C `validation` (700)—, al menos un 95 % detectado como
   español.

Para no ajustar el detector al examen, las listas de palabras se afinan mirando
sólo los conjuntos de entrenamiento (`--train`: Chakraborty `train`,
`train170331` de Webis-17 y TA1C `train`), y la regla se aplica a los de
elección. Cada fallo sale con sus pruebas (`language.count`), que es lo que dice
por qué falló.

Para otros idiomas no hay corpus: unos titulares escritos a mano en francés,
portugués, italiano y alemán, que son ejemplos y no una medida.

`--cuerpos` aplica la misma regla a cuerpos de noticia (los de `webis_dev` y
los de TA1C `validation`): desde #229 la puerta mira también el cuerpo, porque
la incoherencia compara titular y cuerpo con un modelo inglés, y el detector
se afinó con titulares. Esa regla también se publicó antes de medir
(https://github.com/codeurjc-students/2026-ClickBaitAnalysis/issues/229#issuecomment-6045492294).

    .venv/bin/python -m backend.evaluation.eval_language --train     # para afinar
    .venv/bin/python -m backend.evaluation.eval_language             # la regla
    .venv/bin/python -m backend.evaluation.eval_language --cuerpos   # en cuerpos
"""

import gzip
import json
import sys
from collections import Counter
from collections.abc import Callable

from backend.core import language

# `load_split`, `load_external` y los cargadores de cuerpos se importan dentro
# de quien los usa: sus módulos importan scikit-learn, que el CI no instala, y
# `tests/core/test_language.py` importa éste por sus ejemplos (#229).

MAX_OUTSIDE_ENGLISH = 0.01
SPANISH_MINIMUM = 0.95
FAILURES_TO_SHOW = 25

Dataset = tuple[str, Callable[[], list[str]], language.Language]


def _headlines(split: str) -> Callable[[], list[str]]:
    def read() -> list[str]:
        from backend.evaluation.splits import load_split

        return [headline for headline, _ in load_split(split)]

    return read


def _webis_headlines(name: str) -> Callable[[], list[str]]:
    def read() -> list[str]:
        from backend.evaluation.eval_external import load_external

        return [headline for headline, _, _ in load_external(name)]

    return read


TRAIN_DATASETS: list[Dataset] = [
    ("Chakraborty train", _headlines("train"), language.ENGLISH),
    ("Webis-17 train170331", _webis_headlines("train170331"), language.ENGLISH),
    ("TA1C train", _headlines("ta1c_train"), language.SPANISH),
]
RULE_DATASETS: list[Dataset] = [
    ("Chakraborty dev", _headlines("dev"), language.ENGLISH),
    ("webis_dev", _headlines("webis_dev"), language.ENGLISH),
    ("TA1C validation", _headlines("ta1c_validation"), language.SPANISH),
]


def _webis_bodies(split: str) -> Callable[[], list[str]]:
    """Los cuerpos de los titulares de un split de Webis, sin los vacíos."""

    def read() -> list[str]:
        from backend.evaluation.eval_incoherence import BODIES
        from backend.evaluation.splits import SPLITS_DIR

        with open(SPLITS_DIR / f"{split}.jsonl", encoding="utf-8") as file:
            ids = [json.loads(line)["id"] for line in file]
        with gzip.open(BODIES, "rt", encoding="utf-8") as file:
            bodies = {
                record["id"]: " ".join(record["paragraphs"]).strip()
                for record in map(json.loads, file)
            }
        return [bodies[identifier] for identifier in ids if bodies.get(identifier)]

    return read


def _ta1c_bodies(part: str) -> Callable[[], list[str]]:
    """Los cuerpos de los artículos de una parte de TA1C, sin los vacíos."""

    def read() -> list[str]:
        from backend.evaluation.eval_ta1c import load

        return [row["cuerpo"] for row in load(part) if row["cuerpo"].strip()]

    return read


# Los mismos conjuntos de elección que los titulares, con sus cuerpos.
BODY_DATASETS: list[Dataset] = [
    ("webis_dev, cuerpos", _webis_bodies("webis_dev"), language.ENGLISH),
    ("TA1C validation, cuerpos", _ta1c_bodies("validation"), language.SPANISH),
]

# Escritos para esto, no sacados de ningún corpus: sirven para ver qué hace el
# detector, no para medirlo.
OTHER_LANGUAGE_EXAMPLES = [
    ("francés", "Le gouvernement annonce une nouvelle réforme des retraites"),
    ("francés", "Ce que les médecins ne vous disent pas sur le sommeil"),
    ("francés", "Incendie dans un entrepôt près de Lyon"),
    ("portugués", "Governo anuncia novas medidas para a economia"),
    ("portugués", "Você não vai acreditar no que este cão fez"),
    ("portugués", "Chuva forte deixa cidades em alerta no sul do país"),
    ("italiano", "Il governo approva la nuova legge sul lavoro"),
    ("italiano", "Non crederai mai a cosa ha fatto questo cane"),
    ("italiano", "Scoperta una nuova specie di rana nella foresta"),
    ("alemán", "Die Regierung kündigt neue Maßnahmen für die Wirtschaft an"),
    ("alemán", "Was Ärzte Ihnen nicht über Schlaf sagen"),
    ("alemán", "Neue Studie zeigt Folgen des Klimawandels"),
]


def measure(
    name: str,
    texts: list[str],
    expected: language.Language,
    unit: str = "titulares",
) -> dict[str, float]:
    """El reparto de idiomas detectados y los fallos, con sus pruebas."""
    detections = [language.detect_language(text) for text in texts]
    distribution = Counter(detections)
    ratios = {
        code: distribution[code] / len(texts)
        for code in (language.ENGLISH, language.SPANISH, language.UNDETERMINED)
    }
    print(
        f"\n== {name}: {len(texts)} {unit}, se espera «{expected}» · "
        + " · ".join(f"{code} {part:.2%}" for code, part in ratios.items())
    )
    failures = [
        (text, detected)
        for text, detected in zip(texts, detections, strict=True)
        if detected != expected
    ]
    for text, detected in failures[:FAILURES_TO_SHOW]:
        print(f"   {detected} {language.count(text)} · {text[:110]}")
    if len(failures) > FAILURES_TO_SHOW:
        print(f"   … y {len(failures) - FAILURES_TO_SHOW} fallos más")
    return ratios


def finetune() -> None:
    """Los conjuntos de entrenamiento: con esto se afinan las listas."""
    for name, load, expected in TRAIN_DATASETS:
        measure(name, load(), expected)


def rule(datasets: list[Dataset] = RULE_DATASETS, unit: str = "titulares") -> None:
    """Los conjuntos de elección, con la regla de #229."""
    meets = True
    for name, load, expected in datasets:
        ratios = measure(name, load(), expected, unit)
        if expected == language.ENGLISH:
            held_out = 1 - ratios[language.ENGLISH]
            good = held_out <= MAX_OUTSIDE_ENGLISH
            print(
                f"   → fuera del inglés {held_out:.2%} (máximo {MAX_OUTSIDE_ENGLISH:.0%}): {'cumple' if good else 'NO cumple'}"
            )
        else:
            good = ratios[language.SPANISH] >= SPANISH_MINIMUM
            print(
                f"   → español {ratios[language.SPANISH]:.2%} (mínimo {SPANISH_MINIMUM:.0%}): {'cumple' if good else 'NO cumple'}"
            )
        meets = meets and good
    print(f"\n=> la regla {'SE CUMPLE' if meets else 'NO SE CUMPLE'}")


def examples() -> None:
    print(
        "\n== otros idiomas: ejemplos escritos a mano, no una medida (se espera «und»)"
    )
    for lang, headline in OTHER_LANGUAGE_EXAMPLES:
        print(
            f"   {language.detect_language(headline):3} {language.count(headline)} · {lang}: {headline}"
        )


if __name__ == "__main__":
    if "--train" in sys.argv:
        finetune()
    elif "--cuerpos" in sys.argv:
        rule(BODY_DATASETS, unit="cuerpos")
    else:
        rule()
    examples()

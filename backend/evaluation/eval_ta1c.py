"""¿Cuánto acertaba el sistema en español, tratándolo como inglés? (issue #229)

Hasta #229 un titular en español se analizaba como cualquier otro: las listas
del léxico son inglesas, el lineal y los modelos se entrenaron en inglés, y nada
avisaba. Este guion mide qué daba eso en TA1C, el corpus de clickbait en español
etiquetado por personas, para que la memoria tenga la cifra de partida.

Pasa cada teaser por las mismas señales y la misma agregación que `/analyze`
(`_run_signals`, `_aggregate` y `_overall` del orquestador), con el cuerpo del
artículo para la incoherencia, y compara con la etiqueta humana:

- cada señal: P, R y F1, y en cuántos teasers respondió;
- el léxico: en cuántos no encontró ninguna pista;
- el veredicto: «es clickbait» (`deceptive` o `stylistic_clickbait`, como en
  `eval_verdict`) frente a la etiqueta, y el reparto de los veredictos.

Desde #230 la puerta del idioma vive en `_run_signals`, así que este guion le
pasa `ENGLISH` como idioma del titular y del cuerpo, a propósito: mide lo que
midió el punto de partida de #229, el español tratado como inglés, pero con las
señales de hoy. Sus cifras exactas (veredicto 0,038) eran las del sistema de
entonces: desde #231 el lineal es bilingüe y las mayúsculas con tilde cuentan.

Con `--como-produccion` (#231) le pasa en cambio el idioma que detecta
`core.language`, como hace `analyze()`: es el sistema de verdad sobre el
español, con las señales que lo analizan —desde #231, el lineal— y las demás
en `not_applicable`. Cada señal que gane el español (#242, #233) cambia esta
cifra, y no la de arriba.

Sobre `validation` (700), no sobre `test`, que queda para elegir los modelos del
español (#231–#233). Por eso estas cifras NO se comparan tal cual con las
publicadas en TA1C (TF-IDF + XGBoost 0,61 y BETO afinado 0,84), que son de su
`test`.

    NLP_BACKEND=local .venv/bin/python -m backend.evaluation.eval_ta1c
    NLP_BACKEND=local .venv/bin/python -m backend.evaluation.eval_ta1c --como-produccion
"""

import asyncio
import gzip
import json
import sys
import time
from collections import Counter

from sklearn.metrics import precision_recall_fscore_support

from backend.analysis.domain import OverallVerdict, SignalStatus
from backend.analysis.orchestrator import _aggregate, _overall, _run_signals
from backend.core.language import ENGLISH, detect_language
from backend.evaluation.ta1c_extract import BODIES_DESTINATION, TEASERS_DESTINATION

PART = "validation"
POSITIVES = {OverallVerdict.DECEPTIVE, OverallVerdict.STYLISTIC_CLICKBAIT}


def load(part: str = PART) -> list[dict]:
    """Los teasers de una parte, con el cuerpo de su artículo cruzado por id."""
    with gzip.open(BODIES_DESTINATION, "rt", encoding="utf-8") as file:
        bodies = {record["id"]: record["cuerpo"] for record in map(json.loads, file)}
    with gzip.open(TEASERS_DESTINATION, "rt", encoding="utf-8") as file:
        return [
            {**record, "cuerpo": bodies.get(record["id"], "")}
            for record in map(json.loads, file)
            if record["parte"] == part
        ]


async def evaluate(rows: list[dict], like_production: bool) -> list[dict]:
    """El voto de cada señal y el veredicto de cada teaser, como en `/analyze`."""
    results = []
    start = time.perf_counter()
    for index, row in enumerate(rows, start=1):
        body = row["cuerpo"] or None
        if like_production:
            # Como `analyze()`: los idiomas que detecta `core.language`.
            language = detect_language(row["headline"])
            body_language = detect_language(body) if body else None
        else:
            # `ENGLISH` en los dos, a propósito: ver el docstring.
            language, body_language = ENGLISH, (ENGLISH if body else None)
        signals = await _run_signals(row["headline"], body, language, body_language)
        results.append(
            {
                "senales": {
                    signal.name: {
                        "estado": signal.status,
                        "voto": signal.is_clickbait,
                        "datos": signal.data,
                    }
                    for signal in signals
                },
                "veredicto": _overall(_aggregate(signals)),
            }
        )
        if index % 100 == 0:
            print(
                f"  {index}/{len(rows)} · {time.perf_counter() - start:.0f} s",
                flush=True,
            )
    return results


def _prf(labels: list[int], predicted: list[int]) -> str:
    precision, recall, f1, _ = precision_recall_fscore_support(
        labels, predicted, average="binary", zero_division=0
    )
    return f"P {precision:.3f} · R {recall:.3f} · F1 {f1:.3f}"


def report(rows: list[dict], results: list[dict], like_production: bool) -> None:
    labels = [row["label"] for row in rows]
    clickbait = sum(labels)
    mode = (
        "con el idioma detectado, como producción"
        if like_production
        else "con el español tratado como inglés"
    )
    print(
        f"\n== TA1C {PART}, {mode}: {len(rows)} teasers, {clickbait} clickbait ({clickbait / len(rows):.1%})"
    )

    print("\n== cada señal, frente a la etiqueta humana")
    for name in results[0]["senales"]:
        voting = [
            (label, result["senales"][name]["voto"])
            for label, result in zip(labels, results, strict=True)
            if result["senales"][name]["estado"] == SignalStatus.OK
            and result["senales"][name]["voto"] is not None
        ]
        states = Counter(result["senales"][name]["estado"].value for result in results)
        if not voting:
            print(f"  {name:30} no vota · {dict(states)}")
            continue
        print(
            f"  {name:30} {_prf([label for label, _ in voting], [int(vote) for _, vote in voting])}"
            f" · vota en {len(voting)} · {dict(states)}"
        )

    # Sólo donde se ejecutó: con el idioma detectado, el léxico no analiza el
    # español, y contar sus «cero pistas» sobre los 700 diría que siempre las
    # encuentra.
    lexical = [
        result["senales"]["detect_clickbait_lexical"]["datos"] or {}
        for result in results
        if result["senales"]["detect_clickbait_lexical"]["estado"] == SignalStatus.OK
    ]
    if lexical:
        without_cues = sum(1 for data in lexical if data.get("score") == 0)
        print(
            f"\n  el léxico no encuentra ninguna pista en {without_cues} de {len(lexical)} ({without_cues / len(lexical):.1%})"
        )
    else:
        print("\n  el léxico no se ejecutó en ningún teaser")

    verdicts = [result["veredicto"] for result in results]
    print("\n== el veredicto")
    print(
        f"  «es clickbait» frente a la etiqueta: {_prf(labels, [int(verdict in POSITIVES) for verdict in verdicts])}"
    )
    distribution = Counter(verdict.value for verdict in verdicts)
    print(
        "  reparto: "
        + " · ".join(
            f"{name} {how_many} ({how_many / len(rows):.1%})"
            for name, how_many in distribution.most_common()
        )
    )
    print(
        "\n  (Las cifras publicadas de TA1C —TF-IDF + XGBoost 0,61, BETO 0,84— son de su "
        "`test`, no de `validation`: no se comparan tal cual.)"
    )


def main() -> None:
    rows = load()
    print(
        f"== {len(rows)} teasers de TA1C {PART}; {sum(1 for row in rows if not row['cuerpo'].strip())} sin cuerpo"
    )
    like_production = "--como-produccion" in sys.argv
    results = asyncio.run(evaluate(rows, like_production))
    report(rows, results, like_production)


if __name__ == "__main__":
    main()

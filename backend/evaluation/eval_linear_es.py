"""¿Un lineal para el español, o uno para los dos idiomas? (issue #231)

El lineal (#78) se entrenó con titulares en inglés, y en TA1C `validation`, con
el español tratado como inglés, daba F1 0,019 (#229): casi ninguna de sus
palabras aparece en un tuit en español. Este guion compara dos maneras de
darle pesos en español, las dos con F3 (`linear.features` con TF-IDF, `min_df=2`)
y la misma regresión logística de #78:

- por idioma: sólo el `train` de TA1C (2.100 tuits);
- bilingüe: el `train` de Chakraborty, `train170331` de Webis-17 y el de TA1C.

Se miden en los tres `dev` —Chakraborty `dev`, `webis_dev` y TA1C
`validation`— con la regla publicada en la issue antes de medir: gana el
bilingüe, salvo que el de por idioma le gane en TA1C `validation` por más del
ruido, o que el bilingüe baje más de 0,01 alguno de los `dev` ingleses respecto
al lineal de producción.

LAS TRES PARTES

    .venv/bin/python -m backend.evaluation.eval_linear_es           # los tres dev y la regla
    .venv/bin/python -m backend.evaluation.eval_linear_es --umbral  # el umbral de la elegida
    .venv/bin/python -m backend.evaluation.eval_linear_es --test    # una sola vez
    .venv/bin/python -m backend.evaluation.eval_linear_es --fuente  # el riesgo de fuente

`--umbral` y `--test` usan `CHOSEN` y `CHOSEN_THRESHOLD`, que se fijan aquí
a mano al ver el resultado de la anterior, como el `CHOSEN` de #78: así lo que
se prueba queda escrito, y `--test` no corre sin ello. `test` se abre UNA vez.
Si la elegida es el bilingüe, cambia también el inglés, y se mide además en
los dos `test` ingleses: para `webis_test` es su segunda apertura (la primera
fue la de #78), declarada en la regla.

`--fuente` mide el riesgo que #229 dejó para aquí: cuánto del acierto en TA1C
es reconocer al medio. No forma parte de la regla; se añadió después de elegir,
sobre `validation`, con el lineal ya integrado.
"""

import gzip
import json
import sys
from collections import defaultdict

from sklearn.metrics import f1_score, roc_auc_score

from backend.evaluation.eval_retraining import (
    MIN_THRESHOLD_IMPROVEMENT,
    RESAMPLES,
    THRESHOLD,
    THRESHOLDS,
    _empties,
    difference_with_interval,
    extreme_weights,
    headlines_and_labels,
    load_data,
    measure,
    predict,
    train,
)
from backend.evaluation.splits import load_split
from backend.evaluation.ta1c_extract import TEASERS_DESTINATION
from backend.integrations.nlp import lexical, linear

FEATURIZATION = "F3 tf-idf normalizado"  # la de #78: `linear.features`
PER_LANGUAGE = "por idioma"
BILINGUAL = "bilingüe"

# La regla (comentario en #231), escrita antes de medir.
ENGLISH_DEV_TOLERANCE = 0.01
BASE_TA1C = 0.61  # TF-IDF + XGBoost, la base publicada en el `test` de TA1C
ENGLISH_TEST_TOLERANCE = 0.02
F1_TEST_FROM_78 = {"Chakraborty test": 0.961, "Webis test": 0.534}

# Se fijan a mano al ver la parte anterior (ver el docstring).
CHOSEN: str | None = BILINGUAL  # la que eligió la regla en dev (8 oct)
CHOSEN_THRESHOLD = 0.35  # el que eligió la regla de #78 con `--umbral` (8 oct)

DEVS = {
    "Chakraborty dev": "chak_dev",
    "Webis dev": "webis_dev",
    "TA1C validation": "ta1c_validation",
}
ENGLISH_SETS = ("Chakraborty dev", "Webis dev")


def load() -> dict:
    """Los conjuntos de #78 y los de TA1C."""
    data = load_data()
    for part in ("ta1c_train", "ta1c_validation"):
        data[part] = load_split(part)
    return data


def training(candidate: str, data: dict) -> list[tuple[str, int]]:
    if candidate == PER_LANGUAGE:
        return data["ta1c_train"]
    return data["chak_train"] + data["webis_train"] + data["ta1c_train"]


def production(pairs: list[tuple[str, int]]) -> tuple[dict, list[int]]:
    """El lineal de producción (inglés), tal cual, por `linear.predict`."""
    headlines, labels = headlines_and_labels(pairs)
    predicted = [
        int(linear.predict(headline).data["is_clickbait"]) for headline in headlines
    ]
    empties = [not linear.vectorize(headline) for headline in headlines]
    return measure(predicted, labels, empties), predicted


def _patterns(vectorizer, model) -> str:
    """El peso de los cuatro patrones de estructura, que se leen aparte."""
    weights = dict(zip(vectorizer.get_feature_names_out(), model.coef_[0], strict=True))
    return ", ".join(
        f"<{name}> {weights[f'<{name}>']:+.2f}"
        for name in lexical.PATTERNS
        if f"<{name}>" in weights
    )


def compare_on_dev() -> None:
    data = load()
    print("== datos")
    for part in ("chak_train", "webis_train", "ta1c_train", *DEVS.values()):
        pairs = data[part]
        clickbait = sum(label for _, label in pairs)
        print(
            f"  {part:16s} {len(pairs):6d} titulares, {clickbait / len(pairs):5.1%} clickbait"
        )
    repeated = {headline for headline, _ in data["ta1c_train"]} & {
        headline for headline, _ in data["ta1c_validation"]
    }
    print(f"  tuits a la vez en el train y en validation de TA1C: {len(repeated)}")

    results: dict[str, dict] = {}
    predictions: dict[str, dict] = {}
    models = {}
    for candidate in (PER_LANGUAGE, BILINGUAL):
        vectorizer, model = train(FEATURIZATION, training(candidate, data))
        models[candidate] = (vectorizer, model)
        results[candidate], predictions[candidate] = {}, {}
        for name, part in DEVS.items():
            headlines, labels = headlines_and_labels(data[part])
            predicted, matrix = predict(vectorizer, model, headlines)
            results[candidate][name] = measure(predicted, labels, _empties(matrix))
            predictions[candidate][name] = predicted
    results["producción"], predictions["producción"] = {}, {}
    for name in ENGLISH_SETS:
        measurement, predicted = production(data[DEVS[name]])
        results["producción"][name] = measurement
        predictions["producción"][name] = predicted

    print("\n== en los tres dev, umbral 0,5")
    print(
        "  candidato     rasgos   F1 Chak   F1 Webis   F1 TA1C   P TA1C   R TA1C   vacíos TA1C"
    )
    for candidate, metrics in results.items():
        features = (
            len(models[candidate][0].vocabulary_)
            if candidate in models
            else len(linear.weights()["weights"])
        )
        ta1c = metrics.get("TA1C validation")
        print(
            f"  {candidate:12s} {features:6d}    {metrics['Chakraborty dev']['f1']:.3f}     "
            f"{metrics['Webis dev']['f1']:.3f}      "
            + (
                f"{ta1c['f1']:.3f}     {ta1c['p']:.3f}    {ta1c['r']:.3f}    {ta1c['vacios']:6.1%}"
                if ta1c
                else "  —   (el de producción no analiza español)"
            )
        )

    print("\n== la regla (comentario en #231)")
    _, ta1c_labels = headlines_and_labels(data["ta1c_validation"])
    difference, low, high = difference_with_interval(
        ta1c_labels,
        predictions[PER_LANGUAGE]["TA1C validation"],
        predictions[BILINGUAL]["TA1C validation"],
    )
    per_language_wins = low > 0
    print(
        f"  TA1C validation, por idioma − bilingüe: {difference:+.4f}, intervalo del 95 % "
        f"[{low:+.4f}, {high:+.4f}] ({RESAMPLES} remuestreos) → "
        + (
            "el de por idioma gana por más del ruido"
            if per_language_wins
            else "no gana por más del ruido"
        )
    )
    english_drops = False
    for name in ENGLISH_SETS:
        change = results[BILINGUAL][name]["f1"] - results["producción"][name]["f1"]
        drops = change < -ENGLISH_DEV_TOLERANCE
        english_drops = english_drops or drops
        _, labels = headlines_and_labels(data[DEVS[name]])
        _, english_low, english_high = difference_with_interval(
            labels,
            predictions[BILINGUAL][name],
            predictions["producción"][name],
        )
        print(
            f"  {name}, bilingüe − producción: {change:+.4f} "
            f"[{english_low:+.4f}, {english_high:+.4f}] → "
            + (
                f"BAJA más de {ENGLISH_DEV_TOLERANCE}"
                if drops
                else f"no baja más de {ENGLISH_DEV_TOLERANCE}"
            )
        )
    chosen = PER_LANGUAGE if per_language_wins or english_drops else BILINGUAL
    print(f"  => la regla elige: {chosen.upper()}")

    for candidate, (vectorizer, model) in models.items():
        in_favor, against = extreme_weights(vectorizer, model)
        print(f"\n  {candidate}")
        print(f"    a favor de clickbait: {in_favor}")
        print(f"    en contra: {against}")
        print(f"    patrones: {_patterns(vectorizer, model)}")

    print(
        f"\n  (Para `--umbral` y `--test`, fija CHOSEN = {'PER_LANGUAGE' if chosen == PER_LANGUAGE else 'BILINGUAL'} en el guion.)"
    )


def _the_chosen() -> str:
    if CHOSEN is None:
        raise SystemExit(
            "Fija antes ELEGIDA en el guion, con el resultado de la comparación en dev."
        )
    return CHOSEN


def choose_threshold() -> None:
    """La regla del umbral de #78, sobre la elegida: se queda 0,5 salvo que otro
    corte suba el F1 al menos 0,01 (el de TA1C si es por idioma; la media de los
    tres `dev` si es bilingüe)."""
    chosen = _the_chosen()
    data = load()
    vectorizer, model = train(FEATURIZATION, training(chosen, data))
    devs = {"TA1C validation": "ta1c_validation"} if chosen == PER_LANGUAGE else DEVS
    probabilities = {}
    for name, part in devs.items():
        headlines, _ = headlines_and_labels(data[part])
        probabilities[name] = model.predict_proba(vectorizer.transform(headlines))[:, 1]

    print(f"== {chosen}: F1 por umbral")
    print("  umbral   " + "   ".join(f"{name:16s}" for name in devs) + "   media")
    means = {}
    for threshold in THRESHOLDS:
        f1s = []
        for name, part in devs.items():
            _, labels = headlines_and_labels(data[part])
            f1s.append(
                f1_score(
                    labels,
                    [
                        int(probability >= threshold)
                        for probability in probabilities[name]
                    ],
                )
            )
        means[threshold] = sum(f1s) / len(f1s)
        print(
            f"  {threshold:.2f}     "
            + "   ".join(f"{f1:16.3f}" for f1 in f1s)
            + f"   {means[threshold]:.3f}"
        )
    best = max(means, key=lambda threshold: means[threshold])
    changes = means[best] - means[THRESHOLD] >= MIN_THRESHOLD_IMPROVEMENT
    print(
        f"\n  mejor corte {best:.2f} ({means[best]:.3f}) frente a 0,50 ({means[THRESHOLD]:.3f}): "
        + (f"SE CAMBIA (fija CHOSEN_THRESHOLD = {best})" if changes else "se queda 0,5")
    )


def final_test() -> None:
    """La elegida, UNA vez, en el `test` de TA1C y, si es bilingüe, en los
    ingleses, con la regla de cuándo se queda."""
    chosen = _the_chosen()
    data = load()
    vectorizer, model = train(FEATURIZATION, training(chosen, data))
    tests = {"TA1C test": "ta1c_test"}
    if chosen == BILINGUAL:
        tests |= {"Chakraborty test": "test", "Webis test": "webis_test"}

    print(f"== {chosen}, umbral {CHOSEN_THRESHOLD:.2f}, en test (una sola vez)")
    remains = True
    for name, part in tests.items():
        pairs = load_split(part)
        headlines, labels = headlines_and_labels(pairs)
        matrix = vectorizer.transform(headlines)
        predicted = [
            int(probability >= CHOSEN_THRESHOLD)
            for probability in model.predict_proba(matrix)[:, 1]
        ]
        measurement = measure(predicted, labels, _empties(matrix))
        floor = (
            BASE_TA1C
            if name == "TA1C test"
            else F1_TEST_FROM_78[name] - ENGLISH_TEST_TOLERANCE
        )
        meets = measurement["f1"] >= floor
        remains = remains and meets
        print(
            f"  {name:16s} ({len(pairs)}, {sum(labels)} clickbait): P {measurement['p']:.3f} · "
            f"R {measurement['r']:.3f} · F1 {measurement['f1']:.3f} · vacíos {measurement['vacios']:.1%} "
            f"→ suelo {floor:.3f}: {'cumple' if meets else 'NO cumple'}"
        )
    print(f"  => {'SE QUEDA' if remains else 'NO se queda'}")


def source() -> None:
    """¿Cuánto del acierto en TA1C es reconocer al medio? (el riesgo que #229
    dejó para aquí).

    La proporción de clickbait cambia mucho de un medio a otro (del 2,9 % al
    68,7 %, #229), y un modelo de palabras puede aprender a reconocer al medio en
    vez del clickbait. Se compara el lineal de producción con una referencia que
    vota SÓLO por el medio —la proporción de clickbait que tenía en `train`—, y
    se mira el lineal medio a medio. En `validation`: `test` no se vuelve a
    abrir.
    """
    with gzip.open(TEASERS_DESTINATION, "rt", encoding="utf-8") as file:
        rows = [json.loads(line) for line in file]
    train_rows = [row for row in rows if row["parte"] == "train"]
    validation_rows = [row for row in rows if row["parte"] == "validation"]

    labels_by_outlet = defaultdict(list)
    for row in train_rows:
        labels_by_outlet[row["medio"]].append(row["label"])
    ratio = {
        outlet: sum(labels) / len(labels) for outlet, labels in labels_by_outlet.items()
    }
    general = sum(row["label"] for row in train_rows) / len(train_rows)

    labels = [row["label"] for row in validation_rows]
    per_outlet = [ratio.get(row["medio"], general) for row in validation_rows]
    probabilities = [
        linear.predict(row["headline"]).data["probability"] for row in validation_rows
    ]
    threshold = linear.weights()["threshold"]
    votes = [int(probability >= threshold) for probability in probabilities]

    cutoffs = sorted(set(per_outlet))
    best_cutoff, best_f1 = max(
        (
            (cutoff, f1_score(labels, [int(value >= cutoff) for value in per_outlet]))
            for cutoff in cutoffs
        ),
        key=lambda pair: pair[1],
    )
    print(
        f"== TA1C validation ({len(validation_rows)}): sólo el medio frente al lineal"
    )
    print(
        f"  AUC: sólo el medio {roc_auc_score(labels, per_outlet):.3f} · "
        f"lineal {roc_auc_score(labels, probabilities):.3f}"
    )
    print(
        f"  F1 sólo el medio, con el mejor corte elegido mirando validation "
        f"(una cota optimista): {best_f1:.3f} (corte {best_cutoff:.3f})"
    )
    print(f"  F1 lineal, umbral {threshold}: {f1_score(labels, votes):.3f}")

    print("\n== el lineal, medio a medio (de más a menos clickbait en train)")
    print(
        "  medio                         tuits   cb train   cb validation   "
        "votados cb   aciertos   F1 lineal"
    )
    outlets = sorted(
        {row["medio"] for row in validation_rows},
        key=lambda outlet: -ratio.get(outlet, general),
    )
    for outlet in outlets:
        indices = [
            index for index, row in enumerate(validation_rows) if row["medio"] == outlet
        ]
        own_labels = [labels[index] for index in indices]
        own_votes = [votes[index] for index in indices]
        hits = sum(
            1
            for label, vote in zip(own_labels, own_votes, strict=True)
            if label == vote
        )
        f1 = (
            f1_score(own_labels, own_votes, zero_division=0)
            if sum(own_labels)
            else float("nan")
        )
        print(
            f"  {outlet[:28]:28s} {len(indices):6d}   {ratio.get(outlet, general):7.1%}   "
            f"{sum(own_labels) / len(own_labels):12.1%}   {sum(own_votes) / len(own_votes):9.1%}   "
            f"{hits / len(indices):7.1%}     {f1:.3f}"
        )


if __name__ == "__main__":
    if "--test" in sys.argv:
        final_test()
    elif "--fuente" in sys.argv:
        source()
    elif "--umbral" in sys.argv:
        choose_threshold()
    else:
        compare_on_dev()

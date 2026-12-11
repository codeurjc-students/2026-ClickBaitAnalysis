"""Entrena el lineal y escribe `nlp/linear_clickbait.json` (#78, #231).

Desde #231 es BILINGÜE: los rasgos de `linear.features` (palabras, `<number>` y
patrones de estructura) con TF-IDF (`min_df=2`) y una regresión logística, sobre
el `train` de Chakraborty, `train170331` de Webis-17 y el `train` de TA1C. Lo
eligió `eval_linear_es.py` frente a uno sólo para el español, con la regla
publicada en #231, y pasó la prueba en los tres `test`. Se entrena con las
mismas funciones que lo midieron (`load`, `training` y `train`), para
que lo medido y lo entrenado no puedan separarse.

El JSON guarda el intercepto, el UMBRAL con el que vota (0,35 desde #231, que
eligió la regla de #78 sobre los tres `dev`) y, por rasgo, su peso y su idf: todo
lo que la señal necesita para calcular en Python puro. Y una COMPROBACIÓN: unos
titulares de los tres `dev` con la probabilidad que les da sklearn.
`tests/integrations/test_linear.py` exige que la señal dé la misma; es lo que
vigila que el TF-IDF de `linear.vectorize` no se separe del de sklearn.

Hasta #78 este guion entrenaba el lineal sobre las pistas del léxico, sólo con
Chakraborty; aquel modelo está congelado en `evaluation/linear_cues.py`. De
#78 a #231, el mismo de ahora sin TA1C y con el umbral en 0,5.

Ejecutar:  python -m backend.evaluation.train_linear
"""

import json

from backend.evaluation.eval_linear_es import (
    BILINGUAL,
    CHOSEN_THRESHOLD,
    FEATURIZATION,
    load,
    training,
)
from backend.evaluation.eval_retraining import headlines_and_labels, train
from backend.integrations.nlp.linear import JSON_FILE

# Titulares de cada `dev` que van a la comprobación de paridad.
CASES_PER_DEV = 10
VERIFICATION_DEVS = ("chak_dev", "webis_dev", "ta1c_validation")

if __name__ == "__main__":
    data = load()
    pairs = training(BILINGUAL, data)
    vectorizer, model = train(FEATURIZATION, pairs)
    names = list(vectorizer.get_feature_names_out())

    cases = [
        headline
        for dataset in VERIFICATION_DEVS
        for headline, _ in data[dataset][:CASES_PER_DEV]
    ]
    probabilities = model.predict_proba(vectorizer.transform(cases))[:, 1]

    output = {
        "intercept": float(model.intercept_[0]),
        "threshold": CHOSEN_THRESHOLD,
        "weights": {
            name: float(weight)
            for name, weight in zip(names, model.coef_[0], strict=True)
        },
        "idf": {
            name: float(idf) for name, idf in zip(names, vectorizer.idf_, strict=True)
        },
        "comprobacion": [
            {"headline": headline, "probability": float(probability)}
            for headline, probability in zip(cases, probabilities, strict=True)
        ],
    }
    with open(JSON_FILE, "w", encoding="utf-8") as file:
        json.dump(output, file, sort_keys=True, ensure_ascii=False)

    headlines, _ = headlines_and_labels(pairs)
    print(
        f"{len(headlines)} titulares de entrenamiento · {len(names)} rasgos · "
        f"intercepto {output['intercept']:.4f} · umbral {output['threshold']} -> {JSON_FILE}"
    )

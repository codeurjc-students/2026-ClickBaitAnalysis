"""El lineal sobre las palabras del titular (#75, #78).

Hasta #78, el lineal puntuaba las pistas del léxico, y la mitad de los
titulares salía con el vector vacío. Desde #78 sus rasgos son las palabras, los
números (como `<number>`) y los patrones de estructura, con TF-IDF, y se
entrena con Chakraborty y Webis-17 (`evaluation/eval_retraining.py`).

La inferencia es Python puro, sin sklearn, que no está en `requirements.txt`.
El riesgo es que el entrenamiento y la señal dejen de calcular lo mismo sin que
nada falle: lo vigila la paridad con las probabilidades que dio sklearn, que
`train_linear.py` guarda en el propio JSON.
"""

import math

import pytest

from backend.integrations.nlp import linear

UNKNOWN = "zzqx qqxz"


def test_the_features_are_the_words_the_numbers_and_the_patterns():
    features = linear.features("10 Things You Won't BELIEVE About 2015?")

    # Los números, como rasgo propio: un año dice algo del corpus, no del
    # clickbait de un titular cualquiera.
    assert features.count("<number>") == 2
    assert "10" not in features and "2015" not in features
    assert {"things", "you", "won't", "believe", "about"} <= set(features)
    # Los patrones se miran sobre el titular original: en minúsculas, las
    # mayúsculas desaparecen.
    assert {"<leading_number>", "<question>", "<all_caps>"} <= set(features)


def test_the_features_strip_tweet_conventions():
    """Webis-17 son tuits: `RT`, menciones y enlaces son formato, no titular."""
    assert linear.features("RT @nytimes: Obama wins http://t.co/abc") == [
        "obama",
        "wins",
    ]


def test_vectorizing_gives_unit_norm_and_ignores_the_unknown():
    vector = linear.vectorize("You won't believe these 10 things")

    assert math.isclose(math.sqrt(sum(value**2 for value in vector.values())), 1.0)
    assert set(vector) <= set(linear.weights()["weights"])
    assert linear.vectorize(UNKNOWN) == {}


def test_reproduces_the_sklearn_probabilities():
    """La paridad: lo que calcula la señal es lo que se entrenó."""
    verification = linear.weights()["comprobacion"]

    assert len(verification) >= 10
    for case in verification:
        probability = linear.predict(case["headline"]).unwrap()["probability"]
        assert probability == pytest.approx(case["probability"], abs=1e-9), case[
            "headline"
        ]


def test_without_known_features_the_probability_is_the_intercept_one():
    result = linear.predict(UNKNOWN).unwrap()

    intercept = linear.weights()["intercept"]
    assert result["probability"] == pytest.approx(1 / (1 + math.exp(-intercept)))
    assert result["top_cues"] == []


def test_the_explanation_is_the_sorted_contributions():
    """Cada pista es un rasgo con su peso × su tf-idf, de más a menos."""
    headline = "10 things you won't believe"
    result = linear.predict(headline).unwrap()
    vector = linear.vectorize(headline)
    weights = linear.weights()["weights"]

    contributions = [contribution for _, contribution in result["top_cues"]]
    assert contributions == sorted(contributions, reverse=True)
    for feature, contribution in result["top_cues"]:
        assert contribution == pytest.approx(weights[feature] * vector[feature])


@pytest.mark.parametrize(("threshold", "vote"), [(0.0, True), (1.0, False)])
def test_the_weights_threshold_decides_the_vote(monkeypatch, threshold, vote):
    """#231: el voto lo decide el umbral del JSON, no un 0,5 escrito en el
    código, y la salida lo publica. Con otro umbral, la misma probabilidad
    vota otra cosa."""
    headline = "You Won't Believe What This Dog Did When His Owner Came Home"
    originals = linear.weights()
    before = linear.predict(headline).unwrap()
    monkeypatch.setattr(
        linear, "weights", lambda: {**originals, "threshold": threshold}
    )

    output = linear.predict(headline).unwrap()

    assert output["threshold"] == threshold
    assert output["is_clickbait"] is vote
    assert output["probability"] == pytest.approx(before["probability"])


def test_the_published_threshold_is_the_weights_one():
    """El 0,35 que eligió la regla de #78 en #231, guardado con los pesos."""
    output = linear.predict(UNKNOWN).unwrap()

    assert output["threshold"] == linear.weights()["threshold"] == 0.35

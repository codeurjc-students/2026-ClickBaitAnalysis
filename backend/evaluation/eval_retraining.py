"""¿Qué rasgos y qué datos sacan al lineal del techo de Chakraborty? (#75, #78)

El lineal se entrenó sólo con Chakraborty, cuyas etiquetas son POR FUENTE
(BuzzFeed = clickbait, NYT = no), y sobre las pistas del léxico: la mitad de los
titulares sale con el vector vacío y recibe siempre la misma probabilidad, 0,163.
De ahí el techo de recall en Webis-17 (67,5 % en #109) y el F1 de 0,448 en
`validation170630` (#93), donde las dos clases comparten medio.

Este guion compara, con la regla escrita en #78 antes de medir, ocho
combinaciones: cuatro featurizaciones por dos conjuntos de entrenamiento.

- F0, las pistas del lineal de antes (`linear_cues.featurize_cues`), como
  referencia.
- F1, las palabras del titular en presencia/ausencia, más los cuatro patrones de
  estructura del léxico, que las palabras sueltas no ven.
- F2, lo mismo con TF-IDF.
- F3, F2 sin convenciones de tuit y con los números como `<number>`. Se añadió
  después de ver los pesos de F2, y así se declaró en #78 antes de medirla.

Con y sin `train170331` de Webis. Todas con la misma regresión logística:
desde #78, el algoritmo no es la palanca. Se eligen en los dos `dev` (el de
Chakraborty y `webis_dev`, el 20 % de `validation170630`).

La regla elegía F2, pero F2 y F3 empataron dentro del ruido (lo mide el
bootstrap de abajo), y el autor eligió F3 (`CHOSEN`), que quita los rasgos de
época y de formato de tuit. Con `--test`, la elegida se mide UNA vez en los dos
`test` contra el lineal de antes, con la segunda parte de la regla. F3 pasó, y
desde entonces es la señal: su analizador es `linear.features`, y el lineal de
antes vive congelado en `linear_cues`.

Con `--umbral`, la curva del lineal de producción en los dos `dev` y la regla
del umbral (el punto que dejó #93). Con `--ficha`, el acuerdo con el léxico que
cuenta su ficha.

LO QUE NO SE VE LEYENDO EL CÓDIGO

- Entrenar F0 sólo con Chakraborty reproduce el lineal de antes (mismos datos,
  mismo modelo): su fila tiene que coincidir con la de `linear_cues`, y es la
  comprobación de que el guion mide lo mismo que aquella señal.
- El «vector vacío» de F1 a F3 es un titular sin ninguna palabra del
  vocabulario aprendido ni ningún patrón: el equivalente del de F0.

Ejecutar:  python -m backend.evaluation.eval_retraining [--test | --umbral | --ficha]
(antes, una vez: python -m backend.evaluation.splits webis)
"""

import random
import sys

from sklearn.feature_extraction.text import CountVectorizer, TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    cohen_kappa_score,
    f1_score,
    precision_recall_fscore_support,
)

from backend.evaluation import linear_cues
from backend.evaluation.eval_external import load_external
from backend.evaluation.splits import load_split
from backend.integrations.nlp import lexical, linear

THRESHOLD = 0.5
# La regla de #78, escrita antes de medir.
CHAKRABORTY_TOLERANCE = 0.02
WEBIS_IMPROVEMENT = 0.05
F1_CHAKRABORTY_TEST_BEFORE = 0.865  # el de la ficha del lineal de antes (#72, #76)

# Elegida por el autor ante el empate de F2 y F3 en `dev` (#78).
CHOSEN = ("F3 tf-idf normalizado", "Chakraborty + Webis")
RESAMPLES = 2000
SEED = 24


def word_features(headline: str) -> list[str]:
    """Las palabras del titular, en minúsculas, y sus patrones de estructura.

    Los patrones van con nombre propio (`<question>`), que no puede chocar con
    una palabra: el tokenizador no admite `<`. Se miran sobre el titular
    original, como hace el léxico, porque «mayúsculas» deja de existir al
    pasarlo a minúsculas.
    """
    words = lexical.TOKEN.findall(headline.lower())
    patterns = [
        f"<{name}>"
        for name, pattern in lexical.PATTERNS.items()
        if pattern.search(headline)
    ]
    return words + patterns


# F3 (#78) se añadió DESPUÉS de ver los pesos de F2, que traían vocabulario de
# fuente, época y formato de tuit (`2015`, `2008`, `rt`, `http`), y así se
# declaró en la issue antes de medirla. Su analizador es `linear.features`: desde
# que ganó, la señal y este guion usan la misma función.


class Cues:
    """F0 con la interfaz de un vectorizador de sklearn: el lineal de #109."""

    def fit_transform(self, headlines: list[str]) -> list[list[int]]:
        return self.transform(headlines)

    def transform(self, headlines: list[str]) -> list[list[int]]:
        return [linear_cues.featurize_cues(headline) for headline in headlines]


FEATURIZATIONS = {
    "F0 pistas": lambda: Cues(),
    "F1 palabras": lambda: CountVectorizer(
        analyzer=word_features, binary=True, min_df=2
    ),
    "F2 palabras tf-idf": lambda: TfidfVectorizer(analyzer=word_features, min_df=2),
    "F3 tf-idf normalizado": lambda: TfidfVectorizer(
        analyzer=linear.features, min_df=2
    ),
}


def _empties(matrix) -> list[bool]:
    """Qué filas no tienen ningún rasgo: densas (F0) o dispersas (F1 a F3)."""
    if isinstance(matrix, list):
        return [not any(row) for row in matrix]
    return [count == 0 for count in matrix.getnnz(axis=1)]


def measure(predicted: list[int], labels: list[int], empties: list[bool]) -> dict:
    precision, recall, f1, _ = precision_recall_fscore_support(
        labels, predicted, average="binary", zero_division=0
    )
    positives = sum(labels)
    invisible = sum(
        1 for empty, label in zip(empties, labels, strict=True) if empty and label
    )
    return {
        "p": precision,
        "r": recall,
        "f1": f1,
        "vacios": sum(empties) / len(empties),
        "techo": 1 - invisible / positives,
    }


def headlines_and_labels(pairs):
    return [headline for headline, _ in pairs], [int(label) for _, label in pairs]


def load_data() -> dict:
    """Los cuatro conjuntos de la elección, y el entrenamiento de Webis limpio."""
    webis_dev = load_split("webis_dev")
    # `train170331` y `validation170630` son disjuntos salvo algún titular
    # (#121 midió uno): se quitan los que estén en la parte que elige o prueba.
    reserved = {headline for headline, _ in webis_dev + load_split("webis_test")}
    full_webis = load_external("train170331")
    webis_train = [
        (headline, label)
        for headline, label, _ in full_webis
        if headline not in reserved
    ]
    return {
        "chak_train": load_split("train"),
        "chak_dev": load_split("dev"),
        "webis_train": webis_train,
        "webis_dev": webis_dev,
        "quitados": len(full_webis) - len(webis_train),
    }


def train(featurization: str, pairs: list[tuple[str, int]]):
    """Un vectorizador y una regresión logística, entrenados con `pairs`."""
    headlines, labels = headlines_and_labels(pairs)
    vectorizer = FEATURIZATIONS[featurization]()
    matrix = vectorizer.fit_transform(headlines)
    return vectorizer, LogisticRegression(max_iter=1000).fit(matrix, labels)


def predict(vectorizer, model, headlines: list[str]):
    matrix = vectorizer.transform(headlines)
    probabilities = model.predict_proba(matrix)[:, 1]
    return [int(probability >= THRESHOLD) for probability in probabilities], matrix


def measure_before(pairs: list[tuple[str, int]]) -> tuple[dict, list[int]]:
    """El lineal de antes de #78, tal cual, por `linear_cues.predict`."""
    headlines, labels = headlines_and_labels(pairs)
    predicted = [
        int(linear_cues.predict(headline).data["probability"] >= THRESHOLD)
        for headline in headlines
    ]
    empties = [not any(linear_cues.featurize_cues(headline)) for headline in headlines]
    return measure(predicted, labels, empties), predicted


def extreme_weights(vectorizer, model, how_many: int = 20) -> tuple[str, str]:
    """Los pesos que verá quien lea la tarjeta, para juzgar la explicación."""
    if isinstance(vectorizer, Cues):
        names = list(lexical.PATTERNS) + lexical.ALL_CUES
    else:
        names = list(vectorizer.get_feature_names_out())
    weights = sorted(
        zip(names, model.coef_[0], strict=True),
        key=lambda pair: pair[1],
        reverse=True,
    )
    fmt = ", ".join
    return (
        fmt(f"{name} {weight:.2f}" for name, weight in weights[:how_many]),
        fmt(f"{name} {weight:.2f}" for name, weight in weights[-how_many:]),
    )


def difference_with_interval(
    labels: list[int], some: list[int], others: list[int]
) -> tuple[float, float, float]:
    """F1(unas) − F1(otras), con su intervalo del 95 % por bootstrap emparejado:
    los mismos titulares remuestreados para las dos."""
    rng = random.Random(SEED)
    differences = []
    for _ in range(RESAMPLES):
        indices = [rng.randrange(len(labels)) for _ in labels]
        sample = [labels[index] for index in indices]
        differences.append(
            f1_score(sample, [some[index] for index in indices])
            - f1_score(sample, [others[index] for index in indices])
        )
    differences.sort()
    return (
        f1_score(labels, some) - f1_score(labels, others),
        differences[int(0.025 * RESAMPLES)],
        differences[int(0.975 * RESAMPLES) - 1],
    )


def compare_on_dev() -> None:
    data = load_data()
    crossing = {headline for headline, _ in data["chak_train"]} & {
        headline for headline, _ in data["webis_train"]
    }
    print("== datos")
    print(
        f"  Chakraborty train {len(data['chak_train'])} · dev {len(data['chak_dev'])}"
    )
    print(
        f"  Webis train170331 {len(data['webis_train'])} (quitados {data['quitados']} "
        f"que están en validation170630) · webis_dev {len(data['webis_dev'])}"
    )
    print(f"  titulares a la vez en Chakraborty train y Webis train: {len(crossing)}")

    devs = {"Chakraborty dev": data["chak_dev"], "Webis dev": data["webis_dev"]}
    before = {name: measure_before(pairs)[0] for name, pairs in devs.items()}
    rows = [("lineal de antes", "—", len(linear_cues.weights()["weights"]), before)]
    models = {}
    webis_predictions = {}
    for dataset, training in (
        ("Chakraborty", data["chak_train"]),
        ("Chakraborty + Webis", data["chak_train"] + data["webis_train"]),
    ):
        for featurization in FEATURIZATIONS:
            vectorizer, model = train(featurization, training)
            feature_count = (
                len(lexical.PATTERNS) + len(lexical.ALL_CUES)
                if isinstance(vectorizer, Cues)
                else len(vectorizer.vocabulary_)
            )
            results = {}
            for name, pairs in devs.items():
                headlines, labels = headlines_and_labels(pairs)
                predicted, matrix = predict(vectorizer, model, headlines)
                results[name] = measure(predicted, labels, _empties(matrix))
                if name == "Webis dev":
                    webis_predictions[(featurization, dataset)] = predicted
            rows.append((featurization, dataset, feature_count, results))
            models[(featurization, dataset)] = (vectorizer, model)

    print("\n== en los dos dev, umbral 0,5")
    print(
        "  featurización          datos                 rasgos  "
        "F1 Chak   F1 Webis  P Webis  R Webis  vacíos Webis  techo R Webis"
    )
    for featurization, dataset, feature_count, results in rows:
        chak, webis = results["Chakraborty dev"], results["Webis dev"]
        print(
            f"  {featurization:22s} {dataset:21s} {feature_count:6d}  "
            f"{chak['f1']:.3f}     {webis['f1']:.3f}     {webis['p']:.3f}    "
            f"{webis['r']:.3f}    {webis['vacios']:6.1%}        {webis['techo']:.1%}"
        )

    # La regla de #78, paso 1.
    floor = before["Chakraborty dev"]["f1"] - CHAKRABORTY_TOLERANCE
    candidates = [row for row in rows[1:] if row[3]["Chakraborty dev"]["f1"] >= floor]
    print(
        f"\n== la regla: F1 Chakraborty dev ≥ {floor:.3f}; gana el mejor F1 en Webis dev"
    )
    if not candidates:
        print("  ninguna combinación la cumple: se queda el lineal de antes")
        return
    winner = max(candidates, key=lambda row: row[3]["Webis dev"]["f1"])
    print(f"  gana: {winner[0]} con {winner[1]}")

    # El empate que llevó a elegir F3 (#78).
    _, webis_labels = headlines_and_labels(data["webis_dev"])
    if (winner[0], winner[1]) != CHOSEN:
        difference, low, high = difference_with_interval(
            webis_labels,
            webis_predictions[(winner[0], winner[1])],
            webis_predictions[CHOSEN],
        )
        distinct = sum(
            1
            for one, other in zip(
                webis_predictions[(winner[0], winner[1])],
                webis_predictions[CHOSEN],
                strict=True,
            )
            if one != other
        )
        print(
            f"  F1 Webis dev de la ganadora − la elegida ({CHOSEN[0]}): "
            f"{difference:+.4f}, intervalo del 95 % [{low:+.4f}, {high:+.4f}] "
            f"({RESAMPLES} remuestreos); discrepan en {distinct} de "
            f"{len(webis_labels)}"
        )

    for key in dict.fromkeys(((winner[0], winner[1]), CHOSEN)):
        in_favor, against = extreme_weights(*models[key])
        print(f"\n  {key[0]} con {key[1]}")
        print(f"    a favor de clickbait: {in_favor}")
        print(f"    en contra: {against}")


def final_test() -> None:
    """La segunda parte de la regla de #78, sobre los dos `test`. Una sola vez."""
    data = load_data()
    vectorizer, model = train(CHOSEN[0], data["chak_train"] + data["webis_train"])
    tests = {
        "Chakraborty test": load_split("test"),
        "Webis test": load_split("webis_test"),
    }
    print(f"== {CHOSEN[0]} con {CHOSEN[1]}, contra el lineal de antes, umbral 0,5")
    results = {}
    for name, pairs in tests.items():
        headlines, labels = headlines_and_labels(pairs)
        before, _ = measure_before(pairs)
        predicted, matrix = predict(vectorizer, model, headlines)
        new = measure(predicted, labels, _empties(matrix))
        results[name] = (before, new)
        print(f"  {name} ({len(pairs)}, {sum(labels)} clickbait)")
        for label, measurement in (("antes", before), ("elegida", new)):
            print(
                f"    {label:8s} P {measurement['p']:.3f} · R {measurement['r']:.3f} · "
                f"F1 {measurement['f1']:.3f} · vacíos {measurement['vacios']:.1%} · "
                f"techo de recall {measurement['techo']:.1%}"
            )

    webis_before, new_webis = results["Webis test"]
    _, new_chak = results["Chakraborty test"]
    webis_gain = new_webis["f1"] - webis_before["f1"]
    chak_floor = F1_CHAKRABORTY_TEST_BEFORE - CHAKRABORTY_TOLERANCE
    print("\n== la regla, paso 2")
    print(
        f"  Webis: F1 sube {webis_gain:+.3f} (hace falta +{WEBIS_IMPROVEMENT:.2f}) → "
        f"{'cumple' if webis_gain >= WEBIS_IMPROVEMENT else 'NO cumple'}"
    )
    print(
        f"  Chakraborty: F1 {new_chak['f1']:.3f} (suelo {chak_floor:.3f}) → "
        f"{'cumple' if new_chak['f1'] >= chak_floor else 'NO cumple'}"
    )
    remains = webis_gain >= WEBIS_IMPROVEMENT and new_chak["f1"] >= chak_floor
    print(f"  => {'SE QUEDA' if remains else 'se queda el lineal de antes'}")


# El umbral del lineal nuevo (el punto que dejó #93 en #78), con la regla de #78.
THRESHOLDS = (0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70)
MIN_THRESHOLD_IMPROVEMENT = 0.01


def choose_threshold() -> None:
    """La curva del lineal de producción en los dos `dev`, y la regla del umbral:
    se queda en 0,5 salvo que otro corte suba el F1 medio de los dos dominios al
    menos `MIN_THRESHOLD_IMPROVEMENT`."""
    data = load_data()
    devs = {"Chakraborty dev": data["chak_dev"], "Webis dev": data["webis_dev"]}
    probabilities = {
        name: [linear.predict(headline).data["probability"] for headline, _ in pairs]
        for name, pairs in devs.items()
    }
    print("== el lineal de producción en los dos dev")
    print("  umbral   F1 Chak   F1 Webis   F1 medio")
    outlets = {}
    for threshold in THRESHOLDS:
        f1s = []
        for name, pairs in devs.items():
            _, labels = headlines_and_labels(pairs)
            predicted = [
                int(probability >= threshold) for probability in probabilities[name]
            ]
            f1s.append(f1_score(labels, predicted))
        outlets[threshold] = sum(f1s) / len(f1s)
        print(
            f"  {threshold:.2f}     {f1s[0]:.3f}     {f1s[1]:.3f}      {outlets[threshold]:.3f}"
        )
    best = max(outlets, key=lambda threshold: outlets[threshold])
    wins = outlets[best] - outlets[THRESHOLD] >= MIN_THRESHOLD_IMPROVEMENT
    print(
        f"\n  mejor corte {best:.2f} ({outlets[best]:.3f}) frente a 0,50 "
        f"({outlets[THRESHOLD]:.3f}): {'SE CAMBIA' if wins else 'se queda 0,5'}"
    )


def card_figures() -> None:
    """Lo que la ficha del lineal dice y no sale de `--test`: el acuerdo con el
    léxico, que hasta #78 era por construcción (#109)."""
    data = load_data()
    print("== acuerdo con el léxico (umbral 1), en los dos dev")
    for name, pairs in (
        ("Chakraborty dev", data["chak_dev"]),
        ("Webis dev", data["webis_dev"]),
    ):
        headlines, _ = headlines_and_labels(pairs)
        lexical_votes = [
            int(lexical.detect(headline).data["is_clickbait"]) for headline in headlines
        ]
        for label, module in (("antes", linear_cues), ("ahora", linear)):
            votes = [
                int(module.predict(headline).data["is_clickbait"])
                for headline in headlines
            ]
            agreement = sum(
                1
                for one, other in zip(lexical_votes, votes, strict=True)
                if one == other
            )
            print(
                f"  {name:16s} {label}: acuerdo {agreement / len(headlines):.1%} · "
                f"kappa {cohen_kappa_score(lexical_votes, votes):.3f}"
            )


if __name__ == "__main__":
    if "--test" in sys.argv:
        final_test()
    elif "--umbral" in sys.argv:
        choose_threshold()
    elif "--ficha" in sys.argv:
        card_figures()
    else:
        compare_on_dev()

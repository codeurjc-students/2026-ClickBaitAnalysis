"""¿Vale la incoherencia en español, y con qué umbral? (issue #233)

La incoherencia inglesa (`all-MiniLM-L6-v2`, umbral 0,3) se calibró en #92 con
`eval_incoherence.py`: primero el AUC, que dice si la señal separa algo sin
cortar por ningún sitio, y después el umbral, elegido en una mitad y medido en
la otra. Éste hace lo mismo en español con un modelo multilingüe, y aplica la
regla publicada en la issue antes de medir.

LOS DATOS: TA1C `train` Y `validation`, Y `test` CERRADO

La incoherencia no se entrena, así que no hace falta reservar datos para
entrenar: se usan los pares titular–cuerpo de `train` y `validation` (sin los
de cuerpo vacío). `test` no se abre: lleva tres aperturas (#231, #232, #242).
La etiqueta es la de clickbait de TA1C, no una de engaño, como en #92.

LA REGLA (comentario en #233)

- (a) AUC ≥ `MIN_AUC` en todos los pares; y
- (b) en la mitad de elección hay algún umbral con precisión ≥ 0,50, y se elige
  el de mayor recall entre ellos (el criterio de #92, `choose`).

Si se cumplen las dos, la incoherencia analiza el español con ese umbral. Si
no, no lo analiza, con un motivo medido.

Se mide por el camino de producción: `IncoherenceDetector` con el modelo, y el
cuerpo recortado con `_lead`. Las similitudes se guardan en `var/`, así que
volver a lanzarlo no vuelve a calcular nada.

    NLP_BACKEND=local .venv/bin/python -m backend.evaluation.eval_incoherence_es
"""

import json
import random
from datetime import datetime
from pathlib import Path

from huggingface_hub import try_to_load_from_cache
from sklearn.metrics import (
    average_precision_score,
    precision_recall_fscore_support,
    roc_auc_score,
)

from backend.evaluation.eval_incoherence import (
    CALIBRATION_HALF,
    MIN_PRECISION,
    SEED,
    choose,
    plateau,
    sweep,
)
from backend.evaluation.eval_ta1c import load
from backend.integrations.nlp.incoherence import IncoherenceDetector

MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
# La de `main` el 9 oct. Producción no fija revisiones (eso es de F, #234):
# el guion avisa si la descargada es otra.
REVISION = "e8f8c211226b"
PARTS = ("train", "validation")
MIN_AUC = 0.60  # (a) de la regla
CACHE = Path(__file__).resolve().parents[2] / "var" / "incoherencia_es"


def pairs() -> list[dict]:
    """Los tuits de `train` y `validation` con cuerpo, con su etiqueta."""
    return [row for part in PARTS for row in load(part) if row["cuerpo"].strip()]


def _revision() -> str | None:
    """La revisión descargada: la carpeta de la caché lleva su commit."""
    path = try_to_load_from_cache(MODEL_NAME, "config.json")
    return Path(path).parent.name[:12] if isinstance(path, str) else None


def similarities(rows: list[dict]) -> dict:
    """La similitud de cada par como en producción, guardada en `CACHE`."""
    path = CACHE / "similitudes.json"
    ids = [row["id"] for row in rows]
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved["ids"] == ids and saved["modelo"] == MODEL_NAME:
            print(f"  (las similitudes guardadas el {saved['fecha']})")
            return saved

    detector = IncoherenceDetector(MODEL_NAME)
    model = detector._get_model()
    headlines = [row["headline"] for row in rows]
    bodies = [IncoherenceDetector._lead(row["cuerpo"]) for row in rows]
    print(f"  calculando {len(rows)} pares con {MODEL_NAME}…", flush=True)
    headline_vectors = model.encode(headlines, batch_size=64, show_progress_bar=False)
    body_vectors = model.encode(bodies, batch_size=64, show_progress_bar=False)
    # Cuántos cuerpos, ya recortados, superan lo que el modelo lee: el resto se
    # pierde en silencio, y va a su ficha.
    truncated = sum(
        1
        for body in bodies
        if len(model.tokenizer(body)["input_ids"]) > model.max_seq_length
    )
    saved = {
        "fecha": datetime.now().astimezone().isoformat(timespec="seconds"),
        "modelo": MODEL_NAME,
        "revision": _revision(),
        "max_tokens": model.max_seq_length,
        "cortados": truncated,
        "ids": ids,
        "sim": [
            float(model.similarity(headline, body).item())
            for headline, body in zip(headline_vectors, body_vectors, strict=True)
        ],
    }
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved), encoding="utf-8")
    return saved


def _measurement(labels: list[int], sim: list[float], threshold: float) -> str:
    votes = [int(similarity < threshold) for similarity in sim]
    precision, recall, f1, _ = precision_recall_fscore_support(
        labels, votes, average="binary", zero_division=0
    )
    return (
        f"u={threshold:.2f} · P {precision:.3f} · R {recall:.3f} · F1 {f1:.3f} · "
        f"marca el {sum(votes) / len(votes):.1%}"
    )


def main() -> None:
    rows = pairs()
    measured = similarities(rows)
    sim = measured["sim"]
    labels = [row["label"] for row in rows]
    if measured["revision"] != REVISION:
        print(
            f"  ⚠️ la revisión descargada es {measured['revision']}, no la {REVISION} de la regla"
        )
    print(
        f"\n== TA1C {' + '.join(PARTS)}: {len(rows)} pares con cuerpo, "
        f"{sum(labels) / len(labels):.1%} clickbait"
    )
    print(
        f"  {MODEL_NAME} ({measured['revision']}), {measured['max_tokens']} tokens: "
        f"{measured['cortados']} cuerpos ({measured['cortados'] / len(rows):.1%}) se cortan aún recortados"
    )

    # Menos similitud, más clickbait: se niega para la convención de sklearn.
    score = [-similarity for similarity in sim]
    auc = roc_auc_score(labels, score)
    print("\n== 1 · ¿separa algo, sin cortar por ningún sitio?")
    print(
        f"  ROC-AUC {auc:.3f} · PR-AUC {average_precision_score(labels, score):.3f} "
        f"(la base, {sum(labels) / len(labels):.3f})"
    )
    meets_a = auc >= MIN_AUC
    print(
        f"  => (a) {'CUMPLE' if meets_a else 'NO cumple'}: AUC {auc:.3f} frente a {MIN_AUC}"
    )

    indices = list(range(len(rows)))
    random.Random(SEED).shuffle(indices)
    cutoff = int(len(indices) * CALIBRATION_HALF)
    selection, verification = indices[:cutoff], indices[cutoff:]
    curve = sweep([labels[i] for i in selection], [sim[i] for i in selection])
    chosen = choose(curve)
    best_f1 = max(curve, key=lambda point: point["f1"])
    print(
        f"\n== 2 · el umbral, elegido en una mitad ({len(selection)}) y medido en la otra ({len(verification)})"
    )
    meets_b = chosen is not None
    if chosen is None:
        print(
            f"  NINGÚN umbral llega a precisión {MIN_PRECISION} en la mitad de elección "
            f"(el mejor F1, {best_f1['f1']:.3f}, con P {best_f1['precision']:.3f})"
        )
    else:
        print(
            f"  elegido (mayor recall con P ≥ {MIN_PRECISION}): u={chosen['umbral']:.2f} · "
            f"P {chosen['precision']:.3f} · R {chosen['recall']:.3f} en la elección"
        )
    print(f"  => (b) {'CUMPLE' if meets_b else 'NO cumple'}")

    labels_c = [labels[i] for i in verification]
    sim_c = [sim[i] for i in verification]
    print("\n  en la mitad que no eligió:")
    references = [("el del inglés (#92)", IncoherenceDetector.THRESHOLD)]
    if chosen is not None:
        references.insert(0, ("el elegido", chosen["umbral"]))
    references.append(("el argmax de F1", best_f1["umbral"]))
    for name, threshold in references:
        print(f"    {name:22} {_measurement(labels_c, sim_c, threshold)}")

    low, high = plateau(curve, best_f1)
    print(
        f"\n  F1 a menos de 0,01 del mejor, de {low:.2f} a {high:.2f}: "
        f"{'una meseta' if high - low >= 0.05 else 'un pico estrecho'}"
    )
    print(f"\n  {'umbral':>7} {'marca':>7} {'P':>7} {'R':>7} {'F1':>7}")
    for point in curve[::5]:
        if 0.15 <= point["umbral"] <= 0.85:
            print(
                f"  {point['umbral']:7.2f} {point['marcados']:7.1%} {point['precision']:7.3f} "
                f"{point['recall']:7.3f} {point['f1']:7.3f}"
            )

    applies = meets_a and meets_b
    print(f"\n== {'APLICA en español' if applies else 'NO aplica en español'}")
    (CACHE / "resultado.json").write_text(
        json.dumps(
            {
                "modelo": MODEL_NAME,
                "revision": measured["revision"],
                "pares": len(rows),
                "auc": auc,
                "umbral": chosen["umbral"] if chosen is not None else None,
                "aplica": applies,
            }
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()

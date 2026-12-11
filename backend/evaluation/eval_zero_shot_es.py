"""¿Qué zero-shot sirve a la señal dedicada en español? (issue #232)

La señal dedicada (`detect_clickbait`) es un clasificador inglés, y en el Hub no
hay uno de clickbait en español fiable. Desde #159 la señal puede llamar a un
modelo de inferencia (NLI) como zero-shot, que no se entrenó para la tarea y
elige entre las etiquetas que se le preguntan; y desde #230 se le puede poner
uno para el español por configuración (`NLP_MODELS_ES`). Este guion mide qué
modelo, con qué etiquetas y con qué plantilla, en TA1C.

LO QUE SE COMBINA, fijado antes de medir (comentario en #232)

- Cuatro modelos: los dos multilingües de la issue y dos sólo en español,
  porque el enrutado ya es por idioma y un monolingüe sirve igual.
- Tres redacciones de las etiquetas. #159 midió que la redacción es parte de la
  pregunta: con BART, el mismo titular pasó de 0,701 a 0,987.
- Dos plantillas: la de `transformers`, «This example is {}.», que es la que usa
  hoy `local.zero_shot` porque no pasa ninguna, y una en español.

Cada combinación vota como en producción: la etiqueta más probable, que es la
primera que devuelve el pipeline y la que se queda `dedicated.detect`.

LAS TRES PARTES

    .venv/bin/python -m backend.evaluation.eval_zero_shot_es validation
    CUDA_VISIBLE_DEVICES= .venv/bin/python -m backend.evaluation.eval_zero_shot_es tiempo
    .venv/bin/python -m backend.evaluation.eval_zero_shot_es test

- `validation`: las 24 combinaciones sobre TA1C `validation` (700). P, R y F1
  del voto, y la diferencia de F1 con la mejor, con su intervalo del 95 % por
  bootstrap emparejado (el de #78). El AUC va de información: el voto no tiene
  umbral que elegir. Cada combinación se guarda en `var/zero_shot_es/`, así que
  una ejecución que se corta sigue donde iba.
- `tiempo`: segundos por titular EN CPU, que es como corre producción, para la
  mejor combinación de cada modelo; se niega a medir si ve la GPU. Y aplica la
  regla de la issue: entre los modelos cuya mejor combinación queda dentro del
  ruido de la mejor de todas, el más rápido.

- `test`, después de #231, que dio el listón: la elegida, UNA vez, sobre TA1C
  `test` (700), y el lineal de producción sobre los mismos titulares. Se queda
  si su F1 es al menos el del lineal en español (0,674). Lo medido se guarda
  en `var/zero_shot_es/test.json`, y con él delante el modelo no se vuelve a
  ejecutar: se enseña lo guardado, y se niega si la elegida cambió.

POR QUÉ EL PIPELINE, Y NO `dedicated.detect`

`detect` devuelve sólo la etiqueta ganadora, y aquí hacen falta las dos
probabilidades (para el AUC) y la plantilla, que producción aún no deja
cambiar. Así que se llama al MISMO objeto que construye `LocalNLPClient`
(`_get_pipeline`), y con la plantilla de producción se comprueba sobre una
muestra que el voto coincide con el de `detect`: si no coincide, se para.
"""

import asyncio
import gc
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

from sklearn.metrics import precision_recall_fscore_support, roc_auc_score

from backend.evaluation.eval_retraining import difference_with_interval
from backend.evaluation.splits import load_split
from backend.integrations.nlp import dedicated, linear
from backend.integrations.nlp.local import LocalNLPClient

PART = "ta1c_validation"
TEST_PART = "ta1c_test"
# El listón de la regla: el F1 del lineal en español en TA1C `test` (#231).
LINEAR_F1_ON_TEST = 0.674
CACHE = Path(__file__).resolve().parents[2] / "var" / "zero_shot_es"

CANDIDATES = (
    "MoritzLaurer/mDeBERTa-v3-base-mnli-xnli",
    "joeddav/xlm-roberta-large-xnli",
    "Recognai/bert-base-spanish-wwm-cased-xnli",
    "Recognai/zeroshot_selectra_medium",
)

# Lo que se le pregunta al modelo → la etiqueta del contrato, como `labels` en
# `NLP_MODELS_ES` (#159). Fijadas antes de medir.
WORDINGS: dict[str, dict[str, str]] = {
    "palabras": {"clickbait": "clickbait", "noticia": "factual news"},
    "adjetivos": {"sensacionalista": "clickbait", "informativo": "factual news"},
    "frases": {
        "un titular que oculta información para provocar el clic": "clickbait",
        "un titular que resume la noticia": "factual news",
    },
}

TEMPLATES = {
    # La de `transformers` (`ZeroShotClassificationPipeline.preprocess`): la que
    # usa producción hoy. La comprobación de paridad lo confirma.
    "inglesa": "This example is {}.",
    "espanola": "Este titular es {}.",
}

PARITY_SAMPLE = 30
TIMING_SAMPLE = 100
WARMUP = 3


def _name(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", model)


def _clickbait_question(questions: dict[str, str]) -> str:
    return next(
        question for question, label in questions.items() if label == "clickbait"
    )


def _load(client: LocalNLPClient, model: str):
    """El pipeline de producción para un modelo, comprobando que es de NLI."""
    start = time.perf_counter()
    pipe = client._get_pipeline(dedicated.ZERO_SHOT, model)
    if getattr(pipe, "entailment_id", None) == -1:
        raise SystemExit(f"{model} no es de inferencia (NLI): no sirve como zero-shot")
    print(
        f"\n== {model}: cargado en {time.perf_counter() - start:.1f} s, en {pipe.device}",
        flush=True,
    )
    return pipe


def _release() -> None:
    gc.collect()
    import torch

    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def probabilities(
    pipe, headlines: list[str], questions: dict[str, str], template: str
) -> list[float]:
    """La probabilidad que el modelo da a la pregunta del clickbait, titular a
    titular. Con dos preguntas, las dos suman 1: votar la más probable es votar
    clickbait por encima de 0,5."""
    clickbait_one = _clickbait_question(questions)
    outputs = pipe(
        headlines, candidate_labels=list(questions), hypothesis_template=template
    )
    return [
        dict(zip(output["labels"], output["scores"], strict=True))[clickbait_one]
        for output in outputs
    ]


async def _check_parity(
    client: LocalNLPClient, pipe, model: str, sample: list[str]
) -> None:
    """Con la plantilla de producción, el voto de aquí tiene que ser el de
    `dedicated.detect`, titular a titular. Si no, lo medido no sería la señal."""
    for questions in WORDINGS.values():
        here = probabilities(pipe, sample, questions, TEMPLATES["inglesa"])
        for headline, probability in zip(sample, here, strict=True):
            result = await dedicated.detect(
                client, headline, model, dedicated.ZERO_SHOT, questions
            )
            if not result.has_content():
                raise SystemExit(f"`detect` falló con {model}: {result.error}")
            expected = "clickbait" if probability > 0.5 else "factual news"
            if result.data["label"] != expected:
                raise SystemExit(
                    f"PARIDAD ROTA con {model}: «{headline}» da {result.data['label']} "
                    f"en `detect` y {expected} aquí ({probability:.4f})"
                )
    print(
        f"  paridad con `dedicated.detect`: {len(sample)} titulares × {len(WORDINGS)} redacciones, iguales",
        flush=True,
    )


def _read(path: Path, questions: dict[str, str], template: str, how_many: int):
    """Una combinación ya medida, si lo guardado es de esta misma pregunta."""
    if not path.exists():
        return None
    saved = json.loads(path.read_text(encoding="utf-8"))
    if (
        saved["preguntas"] != questions
        or saved["plantilla"] != template
        or len(saved["probabilidades"]) != how_many
    ):
        return None
    return saved


def validation() -> None:
    pairs = load_split(PART)
    headlines = [headline for headline, _ in pairs]
    labels = [label for _, label in pairs]
    CACHE.mkdir(parents=True, exist_ok=True)
    clickbait = sum(labels)
    print(
        f"== TA1C validation: {len(pairs)} titulares, {clickbait} clickbait ({clickbait / len(pairs):.1%})",
        flush=True,
    )

    results = []
    for model in CANDIDATES:
        client = LocalNLPClient()
        pipe = None
        for wording, questions in WORDINGS.items():
            for template, template_text in TEMPLATES.items():
                path = CACHE / f"{_name(model)}__{wording}__{template}.json"
                saved = _read(path, questions, template_text, len(headlines))
                if saved is None:
                    if pipe is None:
                        pipe = _load(client, model)
                        asyncio.run(
                            _check_parity(
                                client, pipe, model, headlines[:PARITY_SAMPLE]
                            )
                        )
                    start = time.perf_counter()
                    metrics = probabilities(pipe, headlines, questions, template_text)
                    saved = {
                        "modelo": model,
                        "revision": getattr(pipe.model.config, "_commit_hash", None),
                        "redaccion": wording,
                        "preguntas": questions,
                        "plantilla": template_text,
                        "nombre_plantilla": template,
                        "dispositivo": str(pipe.device),
                        "segundos": round(time.perf_counter() - start, 1),
                        "probabilidades": metrics,
                    }
                    path.write_text(
                        json.dumps(saved, ensure_ascii=False), encoding="utf-8"
                    )
                    print(
                        f"  {wording} · {template}: {saved['segundos']} s",
                        flush=True,
                    )
                results.append(saved)
        del client, pipe
        _release()

    report(labels, results)


def report(labels: list[int], results: list[dict]) -> None:
    prevalence = sum(labels) / len(labels)
    print(
        f"\n== referencia: votar «clickbait» siempre da F1 {2 * prevalence / (1 + prevalence):.3f}"
    )

    metrics = []
    for result in results:
        votes = [int(probability > 0.5) for probability in result["probabilidades"]]
        precision, recall, f1, _ = precision_recall_fscore_support(
            labels, votes, average="binary", zero_division=0
        )
        metrics.append(
            {
                "modelo": result["modelo"],
                "revision": result["revision"],
                "redaccion": result["redaccion"],
                "plantilla": result["nombre_plantilla"],
                "votos": votes,
                "precision": precision,
                "recall": recall,
                "f1": f1,
                "votan_clickbait": sum(votes) / len(votes),
                "auc": roc_auc_score(labels, result["probabilidades"]),
            }
        )
    metrics.sort(key=lambda measurement: measurement["f1"], reverse=True)
    best = metrics[0]

    print("\n== las 24 combinaciones, de mayor a menor F1")
    print(
        f"  {'modelo':42} {'redacción':10} {'plantilla':9}    P      R     F1   vota cb   AUC   ΔF1 con la mejor [IC 95 %]"
    )
    for measurement in metrics:
        if measurement is best:
            measurement["empata"] = True
            difference = "—"
        else:
            delta, low, high = difference_with_interval(
                labels, best["votos"], measurement["votos"]
            )
            measurement["empata"] = low <= 0
            difference = f"{-delta:+.3f} [{-high:+.3f}, {-low:+.3f}]" + (
                " (dentro del ruido)" if measurement["empata"] else ""
            )
        print(
            f"  {measurement['modelo']:42} {measurement['redaccion']:10} {measurement['plantilla']:9}"
            f" {measurement['precision']:.3f}  {measurement['recall']:.3f}  {measurement['f1']:.3f}"
            f"   {measurement['votan_clickbait']:6.1%}  {measurement['auc']:.3f}   {difference}"
        )

    # La lista va de mayor a menor F1: la primera de cada modelo es su mejor.
    best_ones: dict[str, dict] = {}
    for measurement in metrics:
        best_ones.setdefault(measurement["modelo"], measurement)
    print("\n== la mejor combinación de cada modelo")
    for model, measurement in best_ones.items():
        print(
            f"  {model:42} {measurement['redaccion']:10} {measurement['plantilla']:9} F1 {measurement['f1']:.3f}"
            + ("  · empata con la mejor" if measurement["empata"] else "")
        )

    summary = {
        "parte": PART,
        "mejores": {
            model: {
                key: measurement[key]
                for key in (
                    "revision",
                    "redaccion",
                    "plantilla",
                    "precision",
                    "recall",
                    "f1",
                    "auc",
                    "empata",
                )
            }
            for model, measurement in best_ones.items()
        },
    }
    (CACHE / "validation.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        "\n  (El tiempo en CPU y la elección: `CUDA_VISIBLE_DEVICES= … eval_zero_shot_es tiempo`.)"
    )


def timing() -> None:
    import torch

    if torch.cuda.is_available():
        raise SystemExit(
            "La GPU está a la vista: lánzalo con CUDA_VISIBLE_DEVICES= para medir en CPU, como producción."
        )
    summary = json.loads((CACHE / "validation.json").read_text(encoding="utf-8"))
    headlines = [headline for headline, _ in load_split(PART)[:TIMING_SAMPLE]]
    with open("/proc/cpuinfo", encoding="utf-8") as file:
        processor = next(
            line.split(":", 1)[1].strip()
            for line in file
            if line.startswith("model name")
        )
    print(
        f"== CPU: {processor}, {torch.get_num_threads()} hilos de torch; {len(headlines)} titulares, uno a uno como en producción",
        flush=True,
    )

    measured = {}
    for model, best in summary["mejores"].items():
        client = LocalNLPClient()
        start = time.perf_counter()
        pipe = client._get_pipeline(dedicated.ZERO_SHOT, model)
        load_time = time.perf_counter() - start
        questions = list(WORDINGS[best["redaccion"]])
        template = TEMPLATES[best["plantilla"]]
        for headline in headlines[:WARMUP]:
            pipe(headline, candidate_labels=questions, hypothesis_template=template)
        seconds = []
        for headline in headlines:
            start = time.perf_counter()
            pipe(headline, candidate_labels=questions, hypothesis_template=template)
            seconds.append(time.perf_counter() - start)
        seconds.sort()
        measured[model] = {
            "carga_s": round(load_time, 1),
            "mediana_s": statistics.median(seconds),
            "p95_s": seconds[int(0.95 * len(seconds)) - 1],
            "dispositivo": str(pipe.device),
        }
        print(
            f"  {model:42} carga {load_time:5.1f} s · por titular: mediana {measured[model]['mediana_s']:.3f} s, p95 {measured[model]['p95_s']:.3f} s ({pipe.device})",
            flush=True,
        )
        del client, pipe
        _release()

    tied = [model for model, best in summary["mejores"].items() if best["empata"]]
    chosen = min(tied, key=lambda model: measured[model]["mediana_s"])
    best = summary["mejores"][chosen]
    print(
        f"\n== ELEGIDA por la regla: {chosen} · {best['redaccion']} · plantilla {best['plantilla']}"
        f" (F1 {best['f1']:.3f} en validation; {measured[chosen]['mediana_s']:.3f} s por titular en CPU)"
    )
    print(f"  empatadas con la mejor: {', '.join(tied)}")
    (CACHE / "tiempo.json").write_text(
        json.dumps(
            {
                "procesador": processor,
                "hilos": torch.get_num_threads(),
                "modelos": measured,
                "elegido": chosen,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _measurement(labels: list[int], votes: list[int], scores: list[float]) -> dict:
    precision, recall, f1, _ = precision_recall_fscore_support(
        labels, votes, average="binary", zero_division=0
    )
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "votan_clickbait": sum(votes) / len(votes),
        "auc": roc_auc_score(labels, scores),
    }


def _line(name: str, measurement: dict) -> str:
    return (
        f"  {name:52} P {measurement['precision']:.3f} · R {measurement['recall']:.3f} · "
        f"F1 {measurement['f1']:.3f} · vota cb {measurement['votan_clickbait']:.1%} · AUC {measurement['auc']:.3f}"
    )


def test() -> None:
    """La elegida, UNA vez, en TA1C `test`, con la regla de cuándo se queda.

    La elegida no se escribe aquí: sale de `tiempo.json` (el modelo) y de
    `validation.json` (su mejor combinación). Lo medido se guarda en
    `test.json`; con él delante, el modelo no se vuelve a ejecutar.
    """
    chosen = json.loads((CACHE / "tiempo.json").read_text(encoding="utf-8"))["elegido"]
    best = json.loads((CACHE / "validation.json").read_text(encoding="utf-8"))[
        "mejores"
    ][chosen]
    questions = WORDINGS[best["redaccion"]]
    template = TEMPLATES[best["plantilla"]]
    pairs = load_split(TEST_PART)
    headlines = [headline for headline, _ in pairs]
    labels = [label for _, label in pairs]

    path = CACHE / "test.json"
    if path.exists():
        saved = json.loads(path.read_text(encoding="utf-8"))
        if (
            saved["modelo"] != chosen
            or saved["preguntas"] != questions
            or saved["plantilla"] != template
            or len(saved["probabilidades"]) != len(headlines)
        ):
            raise SystemExit(
                f"`test` ya se abrió el {saved['fecha']} con otra elegida "
                f"({saved['modelo']} · {saved['redaccion']}): no se vuelve a abrir."
            )
        print(
            f"== `test` ya se abrió el {saved['fecha']}: lo guardado, sin volver a ejecutar el modelo"
        )
    else:
        client = LocalNLPClient()
        pipe = _load(client, chosen)
        start = time.perf_counter()
        metrics = probabilities(pipe, headlines, questions, template)
        saved = {
            "fecha": datetime.now().astimezone().isoformat(timespec="seconds"),
            "modelo": chosen,
            "revision": getattr(pipe.model.config, "_commit_hash", None),
            "redaccion": best["redaccion"],
            "preguntas": questions,
            "plantilla": template,
            "dispositivo": str(pipe.device),
            "segundos": round(time.perf_counter() - start, 1),
            "probabilidades": metrics,
        }
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        del client, pipe
        _release()

    clickbait = sum(labels)
    prevalence = clickbait / len(labels)
    print(
        f"== TA1C test: {len(pairs)} titulares, {clickbait} clickbait ({prevalence:.1%}); "
        f"votar «clickbait» siempre da F1 {2 * prevalence / (1 + prevalence):.3f}"
    )
    print(
        f"  la elegida, abierta el {saved['fecha']} en {saved['dispositivo']} "
        f"({saved['segundos']} s), revisión {str(saved['revision'])[:12]}"
    )

    chosen_probabilities = saved["probabilidades"]
    chosen_votes = [int(probability > 0.5) for probability in chosen_probabilities]
    chosen_one = _measurement(labels, chosen_votes, chosen_probabilities)

    # El listón: el lineal de producción, con los pesos y el umbral del JSON,
    # sobre los mismos titulares. #231 lo midió reentrenando con sklearn, así
    # que aquí se comprueba que el JSON da lo mismo.
    linear_outputs = [linear.predict(headline).unwrap() for headline in headlines]
    linear_votes = [int(output["is_clickbait"]) for output in linear_outputs]
    linear_metrics = _measurement(
        labels, linear_votes, [output["probability"] for output in linear_outputs]
    )

    print(_line(f"{chosen} · {best['redaccion']} · {best['plantilla']}", chosen_one))
    print(
        _line(
            f"el lineal de producción (umbral {linear_outputs[0]['threshold']})",
            linear_metrics,
        )
    )
    if round(linear_metrics["f1"], 3) != LINEAR_F1_ON_TEST:
        print(
            f"  ⚠️ el lineal de producción NO reproduce el {LINEAR_F1_ON_TEST} de #231 "
            f"({linear_metrics['f1']:.4f}): el listón sigue siendo el publicado"
        )
    delta, low, high = difference_with_interval(labels, chosen_votes, linear_votes)
    print(
        f"  F1 de la elegida menos el del lineal: {delta:+.3f} [{low:+.3f}, {high:+.3f}] "
        "(información: la regla pide «al menos igual», sin mirar el ruido)"
    )
    remains = chosen_one["f1"] >= LINEAR_F1_ON_TEST
    print(
        f"  => {'SE QUEDA' if remains else 'NO se queda'}: F1 {chosen_one['f1']:.3f} "
        f"frente al listón {LINEAR_F1_ON_TEST} del lineal en español (#231)"
    )


def main() -> None:
    part = sys.argv[1] if len(sys.argv) > 1 else ""
    if part == "validation":
        validation()
    elif part == "tiempo":
        timing()
    elif part == "test":
        test()
    else:
        raise SystemExit(
            "Uso: python -m backend.evaluation.eval_zero_shot_es [validation | tiempo | test]"
        )


if __name__ == "__main__":
    main()

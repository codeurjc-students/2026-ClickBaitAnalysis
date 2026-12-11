"""¿Sirve a la dedicada en español un BETO afinado con TA1C? (issue #242)

En #232 ningún zero-shot multilingüe llegó al lineal en español: XLM-R dio
0,450 en TA1C `test`, frente a 0,674. El autor eligió afinar un modelo en
español con TA1C, la base que los autores del corpus publican con 0,84. Este
guion lo afina, lo mide y aplica la regla publicada en la issue antes de medir.

EL RIESGO DE FUENTE, Y LAS DOS ACOTACIONES

La proporción de clickbait cambia mucho de un medio a otro, y los 18 medios
están en las tres partes de TA1C (`spikes/ta1c_medios.py`): un modelo puede
acertar en `test` reconociendo al medio. El autor eligió dos acotaciones:

- LIMPIAR al entrenar los enlaces, las cuentas (`@…`), las etiquetas (`#…`,
  con su palabra), los corchetes y las barras «|», que es donde `train` lleva
  las marcas del medio (`#diariolibre` en 94 de 100 tuits). Es mecánica y sin
  lista de medios, así que vale igual para uno que no se ha visto. Producción
  recibe el titular tal cual, y así se mide `test`.
- MEDIOS FUERA: seis pliegues de tres medios sobre `train` + `validation`; en
  cada uno, BETO y el lineal se entrenan con los otros quince medios y se miden
  en esos tres.

LO FIJADO ANTES DE MEDIR (issue y regla de #242)

BETO cased (`dccuchile/bert-base-spanish-wwm-cased`, revisión fijada), un
bucle propio en PyTorch (el `.venv` no tiene `accelerate`): AdamW con tasa
2e-5 y decaimiento 0,01, lote 16, tres épocas, calentamiento lineal del 10 %,
recorte del gradiente a 1, 128 tokens con relleno por lote y fp16 en la GPU.
Tres semillas. Vota la etiqueta más probable, como la dedicada inglesa.

LAS PARTES

    .venv/bin/python -m backend.evaluation.eval_dedicated_es memoria
    .venv/bin/python -m backend.evaluation.eval_dedicated_es validation
    .venv/bin/python -m backend.evaluation.eval_dedicated_es medios-fuera
    .venv/bin/python -m backend.evaluation.eval_dedicated_es test
    CUDA_VISIBLE_DEVICES= .venv/bin/python -m backend.evaluation.eval_dedicated_es tiempo
    .venv/bin/python -m backend.evaluation.eval_dedicated_es carpeta

- `memoria`: unos pasos de entrenamiento con los tuits más largos de `train`,
  y el pico de memoria de la GPU. No mira ningún resultado: decide el lote.
- `validation`: cada semilla, entrenada limpia y tal cual, y medida con la
  entrada tal cual y limpia. Se elige la semilla de mejor F1 en la
  configuración de producción (entrenada limpia, entrada tal cual); en un
  empate, la menor.
- `medios-fuera`: la parte (b) de la regla.
- `test`: la elegida, UNA vez, con la parte (a) y el veredicto de la regla.
- `tiempo`: segundos por titular EN CPU, como producción.
- `carpeta`: si la regla se cumplió, lo que el autor sube al Hub: los ficheros
  de la elegida y su ficha, escrita con las cifras de lo guardado.

POR QUÉ SE GUARDAN LOS PESOS, Y NO HAY `train_dedicada_es.py`

Entrenar en la GPU no repite el modelo bit a bit con la misma semilla, así que
reentrenar daría otro modelo que el medido. `validation` guarda el de cada
semilla entrenada limpia en `var/dedicada_es/modelos/`, y `test`, `tiempo` y
lo que se publique usan ésos: lo publicado es lo medido.
"""

import asyncio
import gc
import gzip
import hashlib
import json
import math
import random
import re
import shutil
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

import torch
import transformers
from sklearn.metrics import precision_recall_fscore_support, roc_auc_score
from transformers import (
    AutoModelForSequenceClassification,
    AutoTokenizer,
    get_linear_schedule_with_warmup,
)

from backend.evaluation.eval_linear_es import CHOSEN_THRESHOLD, FEATURIZATION
from backend.evaluation.eval_retraining import (
    difference_with_interval,
    load_data,
    train,
)
from backend.evaluation.ta1c_extract import TEASERS_DESTINATION
from backend.integrations.nlp import dedicated, linear
from backend.integrations.nlp.local import LocalNLPClient

BASE = "dccuchile/bert-base-spanish-wwm-cased"
REVISION = "c4d86612f51b"  # la descargada el 9 oct
CACHE = Path(__file__).resolve().parents[2] / "var" / "dedicada_es"
MODELS_DIR = CACHE / "modelos"

# Lo que se publica (#242): a nombre del autor, en un repositorio público, para
# que la imagen lo hornee sin token, como los otros modelos.
REPOSITORY = "ggcastle/beto-clickbait-es"
PUBLISH_DIR = CACHE / "publicar"
PROJECT = "https://github.com/codeurjc-students/2026-ClickBaitAnalysis"
# Lo que guardó `validation`, y nada más. La lista es cerrada a propósito: si
# la carpeta de la elegida trajera otro fichero, `carpeta` se para.
MODEL_FILES = (
    "config.json",
    "model.safetensors",
    "tokenizer.json",
    "tokenizer_config.json",
)

# Fijados antes de medir (ver el docstring).
SEEDS = (0, 1, 2)
LEARNING_RATE = 2e-5
DECAY = 0.01
BATCH = 16
# Si la GPU no aguanta el lote entero, se parte en trozos y se acumula el
# gradiente: el lote efectivo y las cuentas son los mismos. Lo fija `memoria`.
CHUNKS_PER_BATCH = 1
EPOCHS = 3
WARMUP = 0.1
CLIP = 1.0
MAX_TOKENS = 128

# Las etiquetas del modelo son las que `dedicated.LABELS` ya traduce al
# contrato: la ficha no tendrá que configurar ninguna.
MODEL_LABELS = {0: "Not Clickbait", 1: "Clickbait"}

# La regla (comentario en #242).
TEST_BAR = 0.674  # el lineal en español en TA1C `test` (#231)
LINEAR_THRESHOLD = CHOSEN_THRESHOLD  # 0,35, el de producción

# Seis pliegues de tres medios, en serpiente por tamaño en train + validation.
FOLDS = (
    ("Clarín", "El Comercio", "El Universal México"),
    ("infobae", "El Tiempo", "El País"),
    ("El País Madrid", "Diario Libre", "La Prensa Gráfica"),
    ("El Mundo", "La Tercera", "La Nación"),
    ("Prensa Libre", "El Comercio Perú", "La Vanguardia"),
    ("abc", "El Universal Venezuela", "BBC"),
)

PARITY_SAMPLE = 30
TIMING_SAMPLE = 100
TIMING_WARMUP = 3
MEMORY_STEPS = 20

# Lo que se quita al entrenar. Sin lista de medios: la forma de la marca.
MARKS = re.compile(r"https?://\S+|www\.\S+|[@#]\w+|\[[^\]]{1,40}\]|\|")


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", MARKS.sub(" ", text)).strip()


def ta1c(part: str) -> list[dict]:
    with gzip.open(TEASERS_DESTINATION, "rt", encoding="utf-8") as file:
        return [row for row in map(json.loads, file) if row["parte"] == part]


def _device() -> torch.device:
    return torch.device("cuda" if torch.cuda.is_available() else "cpu")


def _release() -> None:
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def _conditions() -> dict:
    return {
        "fecha": datetime.now().astimezone().isoformat(timespec="seconds"),
        "base": BASE,
        "revision": REVISION,
        "dispositivo": str(_device()),
        "torch": torch.__version__,
        "transformers": transformers.__version__,
        "hiperparametros": {
            "tasa": LEARNING_RATE,
            "decaimiento": DECAY,
            "lote": BATCH,
            "trozos_por_lote": CHUNKS_PER_BATCH,
            "epocas": EPOCHS,
            "calentamiento": WARMUP,
            "recorte": CLIP,
            "max_tokens": MAX_TOKENS,
        },
    }


def finetune(
    texts: list[str],
    labels: list[int],
    seed: int,
    max_steps: int | None = None,
):
    """BETO afinado con estos tuits. Devuelve el tokenizador y el modelo."""
    torch.manual_seed(seed)
    rng = random.Random(seed)
    device = _device()
    en_gpu = device.type == "cuda"
    tokenizer = AutoTokenizer.from_pretrained(BASE, revision=REVISION)
    model = AutoModelForSequenceClassification.from_pretrained(
        BASE,
        revision=REVISION,
        num_labels=2,
        id2label=MODEL_LABELS,
        label2id={label: index for index, label in MODEL_LABELS.items()},
    ).to(device)

    steps = math.ceil(len(texts) / BATCH) * EPOCHS
    optimizer = torch.optim.AdamW(
        model.parameters(), lr=LEARNING_RATE, weight_decay=DECAY
    )
    scheduler = get_linear_schedule_with_warmup(optimizer, int(WARMUP * steps), steps)
    scaler = torch.amp.GradScaler(enabled=en_gpu)
    per_chunk = math.ceil(BATCH / CHUNKS_PER_BATCH)

    model.train()
    order = list(range(len(texts)))
    step = 0
    for _ in range(EPOCHS):
        rng.shuffle(order)
        for start in range(0, len(order), BATCH):
            batch = order[start : start + BATCH]
            optimizer.zero_grad()
            for since in range(0, len(batch), per_chunk):
                chunk = batch[since : since + per_chunk]
                entry = tokenizer(
                    [texts[index] for index in chunk],
                    truncation=True,
                    max_length=MAX_TOKENS,
                    padding=True,
                    return_tensors="pt",
                ).to(device)
                target = torch.tensor([labels[index] for index in chunk], device=device)
                with torch.autocast(device.type, dtype=torch.float16, enabled=en_gpu):
                    # La media del lote entero, aunque llegue en trozos.
                    loss = model(**entry, labels=target).loss * len(chunk) / len(batch)
                scaler.scale(loss).backward()
            scaler.unscale_(optimizer)
            torch.nn.utils.clip_grad_norm_(model.parameters(), CLIP)
            scaler.step(optimizer)
            scaler.update()
            scheduler.step()
            step += 1
            if max_steps is not None and step >= max_steps:
                return tokenizer, model
    return tokenizer, model


def probabilities(tokenizer, model, texts: list[str], batch: int = 64) -> list[float]:
    """La probabilidad de «Clickbait» de cada tuit, en fp32 como producción."""
    model.eval()
    device = next(model.parameters()).device
    output: list[float] = []
    with torch.no_grad():
        for start in range(0, len(texts), batch):
            entry = tokenizer(
                texts[start : start + batch],
                truncation=True,
                max_length=MAX_TOKENS,
                padding=True,
                return_tensors="pt",
            ).to(device)
            logits = model(**entry).logits.float()
            output += torch.softmax(logits, dim=-1)[:, 1].tolist()
    return output


def measurement(
    labels: list[int],
    clickbait_probabilities: list[float],
    threshold: float | None = None,
) -> dict:
    """Sin umbral, la etiqueta más probable (> 0,5), como BETO; con él, como el lineal."""
    votes = [
        int(probability >= threshold if threshold is not None else probability > 0.5)
        for probability in clickbait_probabilities
    ]
    precision, recall, f1, _ = precision_recall_fscore_support(
        labels, votes, average="binary", zero_division=0
    )
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "votan_clickbait": sum(votes) / len(votes),
        "auc": roc_auc_score(labels, clickbait_probabilities),
        "votos": votes,
    }


def _line(name: str, result: dict) -> str:
    return (
        f"  {name:44} P {result['precision']:.3f} · R {result['recall']:.3f} · "
        f"F1 {result['f1']:.3f} · vota cb {result['votan_clickbait']:.1%} · "
        f"AUC {result['auc']:.3f}"
    )


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def memory() -> None:
    if not torch.cuda.is_available():
        raise SystemExit("`memoria` mide la GPU, y no se ve ninguna.")
    rows = sorted(ta1c("train"), key=lambda row: len(row["headline"]), reverse=True)
    worst = rows[: BATCH * MEMORY_STEPS]
    free, total = torch.cuda.mem_get_info()
    print(
        f"== {torch.cuda.get_device_name(0)}: {free / 2**20:.0f} MiB libres de {total / 2**20:.0f}; "
        f"lote {BATCH} en {CHUNKS_PER_BATCH} trozo(s), {MAX_TOKENS} tokens como máximo",
        flush=True,
    )
    print(
        f"  {MEMORY_STEPS} pasos con los {len(worst)} tuits más largos de train, tal cual "
        "(el peor caso: limpios son más cortos). No se mide ningún resultado.",
        flush=True,
    )
    torch.cuda.reset_peak_memory_stats()
    start = time.perf_counter()
    try:
        finetune(
            [row["headline"] for row in worst],
            [row["label"] for row in worst],
            seed=0,
            max_steps=MEMORY_STEPS,
        )
    except torch.OutOfMemoryError:
        raise SystemExit(
            "NO CABE: sube CHUNKS_PER_BATCH (2: trozos de 8) y repite."
        ) from None
    torch.cuda.synchronize()
    seconds = time.perf_counter() - start
    steps = math.ceil(len(rows) / BATCH) * EPOCHS
    print(
        f"  pico: {torch.cuda.max_memory_allocated() / 2**20:.0f} MiB asignados, "
        f"{torch.cuda.max_memory_reserved() / 2**20:.0f} MiB reservados, de {total / 2**20:.0f}"
    )
    print(
        f"  {seconds:.1f} s para {MEMORY_STEPS} pasos (con la carga del modelo); "
        f"un entrenamiento son {steps} pasos"
    )


def validation() -> None:
    train = ta1c("train")
    validation_set = ta1c("validation")
    train_labels = [row["label"] for row in train]
    headlines = [row["headline"] for row in validation_set]
    labels = [row["label"] for row in validation_set]
    cleaned = [clean(headline) for headline in headlines]

    for seed in SEEDS:
        for trained_clean in (True, False):
            name = f"semilla{seed}_{'limpio' if trained_clean else 'tal_cual'}"
            path = CACHE / f"validation_{name}.json"
            if path.exists():
                continue
            texts = [
                clean(row["headline"]) if trained_clean else row["headline"]
                for row in train
            ]
            if torch.cuda.is_available():
                torch.cuda.reset_peak_memory_stats()
            start = time.perf_counter()
            tokenizer, model = finetune(texts, train_labels, seed)
            seconds = time.perf_counter() - start
            if trained_clean:
                destination = MODELS_DIR / f"semilla{seed}"
                model.save_pretrained(destination)
                tokenizer.save_pretrained(destination)
            _write(
                path,
                {
                    **_conditions(),
                    "semilla": seed,
                    "entrenado_limpio": trained_clean,
                    "segundos": round(seconds, 1),
                    "pico_mib": round(torch.cuda.max_memory_allocated() / 2**20)
                    if torch.cuda.is_available()
                    else None,
                    "entrada_tal_cual": probabilities(tokenizer, model, headlines),
                    "entrada_limpia": probabilities(tokenizer, model, cleaned),
                },
            )
            print(f"  {name}: {seconds:.0f} s", flush=True)
            del tokenizer, model
            _release()

    clickbait = sum(labels) / len(labels)
    print(
        f"\n== TA1C validation: {len(labels)} tuits, {clickbait:.1%} clickbait; "
        f"votar «clickbait» siempre da F1 {2 * clickbait / (1 + clickbait):.3f}"
    )
    linear_probs = [
        linear.predict(headline).unwrap()["probability"] for headline in headlines
    ]
    print(
        _line(
            f"el lineal de producción (umbral {LINEAR_THRESHOLD})",
            measurement(labels, linear_probs, LINEAR_THRESHOLD),
        )
    )
    print("\n  semilla · entrenado · entrada")
    production = {}
    for seed in SEEDS:
        for trained_clean in (True, False):
            name = f"semilla{seed}_{'limpio' if trained_clean else 'tal_cual'}"
            saved = _read(CACHE / f"validation_{name}.json")
            for entry in ("entrada_tal_cual", "entrada_limpia"):
                result = measurement(labels, saved[entry])
                label = f"{seed} · {'limpio' if trained_clean else 'tal cual'} · {entry.removeprefix('entrada_').replace('_', ' ')}"
                print(_line(label, result))
                if trained_clean and entry == "entrada_tal_cual":
                    production[seed] = result["f1"]
    chosen = max(SEEDS, key=lambda seed: (production[seed], -seed))
    print(
        f"\n== ELEGIDA: la semilla {chosen} (F1 {production[chosen]:.3f} entrenada limpia, "
        "con la entrada tal cual, como producción)"
    )
    _write(
        CACHE / "validation.json",
        {"semilla": chosen, "f1_produccion": production},
    )


def held_out_outlets() -> None:
    chosen = _read(CACHE / "validation.json")
    if chosen is None:
        raise SystemExit("Antes, `validation`: elige la semilla.")
    seed = chosen["semilla"]
    dataset = ta1c("train") + ta1c("validation")
    outlets = {row["medio"] for row in dataset}
    distributed = [outlet for fold in FOLDS for outlet in fold]
    if sorted(distributed) != sorted(outlets):
        raise SystemExit(f"Los pliegues no cubren los medios: {sorted(outlets)}")
    data = load_data()

    labels, beto, linear_probs = [], [], []
    for number, held_out in enumerate(FOLDS, 1):
        path = CACHE / f"medios_fuera_{number}.json"
        saved = _read(path)
        inner = [row for row in dataset if row["medio"] not in held_out]
        held_out_rows = [row for row in dataset if row["medio"] in held_out]
        if saved is None:
            start = time.perf_counter()
            tokenizer, model = finetune(
                [clean(row["headline"]) for row in inner],
                [row["label"] for row in inner],
                seed,
            )
            from_beto = probabilities(
                tokenizer, model, [row["headline"] for row in held_out_rows]
            )
            del tokenizer, model
            _release()
            # El lineal, como en producción: bilingüe, con la parte de TA1C de
            # este pliegue, y su umbral.
            vectorizer, regression = train(
                FEATURIZATION,
                data["chak_train"]
                + data["webis_train"]
                + [(row["headline"], row["label"]) for row in inner],
            )
            linear_probabilities = regression.predict_proba(
                vectorizer.transform([row["headline"] for row in held_out_rows])
            )[:, 1].tolist()
            saved = {
                **_conditions(),
                "semilla": seed,
                "fuera": list(held_out),
                "segundos": round(time.perf_counter() - start, 1),
                "etiquetas": [row["label"] for row in held_out_rows],
                "beto": from_beto,
                "lineal": linear_probabilities,
            }
            _write(path, saved)
            print(f"  pliegue {number}: {saved['segundos']:.0f} s", flush=True)
        labels += saved["etiquetas"]
        beto += saved["beto"]
        linear_probs += saved["lineal"]
        f1_beto = measurement(saved["etiquetas"], saved["beto"])["f1"]
        linear_f1 = measurement(saved["etiquetas"], saved["lineal"], LINEAR_THRESHOLD)[
            "f1"
        ]
        print(
            f"  pliegue {number} ({len(saved['etiquetas'])} tuits, fuera {', '.join(held_out)}): "
            f"BETO F1 {f1_beto:.3f} · lineal F1 {linear_f1:.3f}"
        )

    from_beto = measurement(labels, beto)
    linear_measurement = measurement(labels, linear_probs, LINEAR_THRESHOLD)
    print(f"\n== medios fuera, los seis pliegues juntos ({len(labels)} tuits)")
    print(_line(f"BETO, semilla {seed}, entrenado limpio", from_beto))
    print(_line(f"el lineal (umbral {LINEAR_THRESHOLD})", linear_measurement))
    delta, low, high = difference_with_interval(
        labels, from_beto["votos"], linear_measurement["votos"]
    )
    meets = from_beto["f1"] > linear_measurement["f1"]
    print(
        f"  F1 de BETO menos el del lineal: {delta:+.3f} [{low:+.3f}, {high:+.3f}] "
        "(información: la regla no mira el ruido)"
    )
    print(f"  => (b) {'CUMPLE' if meets else 'NO cumple'}: BETO por encima del lineal")
    _write(
        CACHE / "medios_fuera.json",
        {
            "semilla": seed,
            "f1_beto": from_beto["f1"],
            "f1_lineal": linear_measurement["f1"],
            "cumple": meets,
        },
    )


async def _check_parity(
    model_path: str, headlines: list[str], probabilities_here: list[float]
) -> None:
    """La etiqueta que da `dedicated.detect`, con el modelo guardado, es la de
    aquí: así lo medido es la señal, y las etiquetas no hay que configurarlas."""
    client = LocalNLPClient()
    for headline, probability in zip(headlines, probabilities_here, strict=True):
        result = await dedicated.detect(
            client, headline, model_path, dedicated.CLASSIFICATION
        )
        if not result.has_content():
            raise SystemExit(f"`detect` falló: {result.error}")
        expected = "clickbait" if probability > 0.5 else "factual news"
        if result.data["label"] != expected:
            raise SystemExit(
                f"PARIDAD ROTA: «{headline}» da {result.data['label']} en `detect` "
                f"y {expected} aquí ({probability:.4f})"
            )
    print(f"  paridad con `dedicated.detect`: {len(headlines)} titulares, iguales")


def test() -> None:
    """La elegida, UNA vez, en TA1C `test`, con las dos partes de la regla."""
    chosen = _read(CACHE / "validation.json")
    held_out = _read(CACHE / "medios_fuera.json")
    if chosen is None or held_out is None:
        raise SystemExit("Antes, `validation` y `medios-fuera`.")
    seed = chosen["semilla"]
    model_path = MODELS_DIR / f"semilla{seed}"
    rows = ta1c("test")
    headlines = [row["headline"] for row in rows]
    labels = [row["label"] for row in rows]

    path = CACHE / "test.json"
    saved = _read(path)
    if saved is not None:
        if saved["semilla"] != seed:
            raise SystemExit(
                f"`test` ya se abrió el {saved['fecha']} con la semilla {saved['semilla']}: no se vuelve a abrir."
            )
        print(
            f"== `test` ya se abrió el {saved['fecha']}: lo guardado, sin volver a ejecutar el modelo"
        )
    else:
        tokenizer = AutoTokenizer.from_pretrained(model_path)
        model = AutoModelForSequenceClassification.from_pretrained(model_path).to(
            _device()
        )
        saved = {
            **_conditions(),
            "semilla": seed,
            "probabilidades": probabilities(tokenizer, model, headlines),
        }
        _write(path, saved)
        del tokenizer, model
        _release()
        asyncio.run(
            _check_parity(
                str(model_path),
                headlines[:PARITY_SAMPLE],
                saved["probabilidades"][:PARITY_SAMPLE],
            )
        )

    clickbait = sum(labels) / len(labels)
    print(
        f"== TA1C test: {len(labels)} tuits, {clickbait:.1%} clickbait; "
        f"votar «clickbait» siempre da F1 {2 * clickbait / (1 + clickbait):.3f}"
    )
    from_beto = measurement(labels, saved["probabilidades"])
    linear_probs = [
        linear.predict(headline).unwrap()["probability"] for headline in headlines
    ]
    linear_measurement = measurement(labels, linear_probs, LINEAR_THRESHOLD)
    print(_line(f"BETO, semilla {seed}, abierto el {saved['fecha'][:16]}", from_beto))
    print(
        _line(
            f"el lineal de producción (umbral {LINEAR_THRESHOLD})", linear_measurement
        )
    )
    if round(linear_measurement["f1"], 3) != TEST_BAR:
        print(
            f"  ⚠️ el lineal NO reproduce el {TEST_BAR} de #231 ({linear_measurement['f1']:.4f})"
        )
    delta, low, high = difference_with_interval(
        labels, from_beto["votos"], linear_measurement["votos"]
    )
    print(
        f"  F1 de BETO menos el del lineal: {delta:+.3f} [{low:+.3f}, {high:+.3f}] (información)"
    )
    meets_a = from_beto["f1"] >= TEST_BAR
    print(
        f"  (a) {'CUMPLE' if meets_a else 'NO cumple'}: F1 {from_beto['f1']:.3f} frente al listón {TEST_BAR}"
    )
    print(
        f"  (b) {'CUMPLE' if held_out['cumple'] else 'NO cumple'}: con medios fuera, "
        f"BETO {held_out['f1_beto']:.3f} frente al lineal {held_out['f1_lineal']:.3f}"
    )
    print(f"  => {'SE QUEDA' if meets_a and held_out['cumple'] else 'NO se queda'}")


def timing() -> None:
    if torch.cuda.is_available():
        raise SystemExit(
            "La GPU está a la vista: lánzalo con CUDA_VISIBLE_DEVICES= para medir en CPU, como producción."
        )
    chosen = _read(CACHE / "validation.json")
    if chosen is None:
        raise SystemExit("Antes, `validation`.")
    model_path = str(MODELS_DIR / f"semilla{chosen['semilla']}")
    headlines = [row["headline"] for row in ta1c("validation")[:TIMING_SAMPLE]]
    with open("/proc/cpuinfo", encoding="utf-8") as file:
        processor = next(
            line.split(":", 1)[1].strip()
            for line in file
            if line.startswith("model name")
        )
    client = LocalNLPClient()
    start = time.perf_counter()
    pipe = client._get_pipeline(dedicated.CLASSIFICATION, model_path)
    load_time = time.perf_counter() - start
    for headline in headlines[:TIMING_WARMUP]:
        pipe(headline)
    seconds = []
    for headline in headlines:
        start = time.perf_counter()
        pipe(headline)
        seconds.append(time.perf_counter() - start)
    seconds.sort()
    print(
        f"== CPU: {processor}, {torch.get_num_threads()} hilos; {len(headlines)} titulares, uno a uno"
    )
    print(
        f"  carga {load_time:.1f} s · por titular: mediana {statistics.median(seconds):.3f} s, "
        f"p95 {seconds[int(0.95 * len(seconds)) - 1]:.3f} s ({pipe.device})"
    )


def _comma(number: float) -> str:
    """Tres decimales con coma, como el resto del proyecto."""
    return f"{number:.3f}".replace(".", ",")


def _thousands(number: int) -> str:
    return f"{number:,}".replace(",", ".")


def _cell(result: dict) -> str:
    return (
        f"{_comma(result['f1'])} (P {_comma(result['precision'])}, "
        f"R {_comma(result['recall'])})"
    )


def _versus_linear(
    rows: list[dict], beto_probabilities: list[float]
) -> tuple[dict, dict]:
    """La elegida y el lineal de producción, medidos sobre las mismas filas."""
    labels = [row["label"] for row in rows]
    linear_probs = [
        linear.predict(row["headline"]).unwrap()["probability"] for row in rows
    ]
    return measurement(labels, beto_probabilities), measurement(
        labels, linear_probs, LINEAR_THRESHOLD
    )


def _fingerprint(path: Path) -> str:
    summary = hashlib.sha256()
    with open(path, "rb") as file:
        for block in iter(lambda: file.read(2**20), b""):
            summary.update(block)
    return summary.hexdigest()


def _card(
    seed: int,
    metrics: dict[str, tuple[dict, dict]],
    cleaning: tuple[float, float],
    tweets: dict[str, int],
) -> str:
    """La ficha del modelo en el Hub (`README.md`), con las cifras de lo guardado."""
    beto_validation, linear_validation = metrics["validation"]
    beto_held_out, linear_held_out = metrics["fuera"]
    beto_test, linear_test = metrics["test"]
    clean, as_is = cleaning
    return f"""---
license: cc-by-4.0
language:
- es
base_model: {BASE}
pipeline_tag: text-classification
tags:
- clickbait
---

# BETO afinado para detectar clickbait en español

Clasifica un titular, o el tuit con el que un medio anuncia una noticia, como `Clickbait` o `Not Clickbait`. Es la señal dedicada en español del TFG *Agente inteligente basado en MCP para la detección y análisis de clickbait en medios digitales* (Universidad Rey Juan Carlos), que contrasta varias señales de distinta naturaleza en vez de emitir un veredicto único: [{PROJECT.removeprefix("https://")}]({PROJECT}).

```python
from transformers import pipeline

clasificador = pipeline("text-classification", model="{REPOSITORY}")
clasificador("No vas a creer lo que encontraron en este pueblo")
```

## Cómo se entrenó

- **Modelo base**: [BETO](https://huggingface.co/{BASE}) cased, revisión `{REVISION}`.
- **Datos**: los {_thousands(tweets["train"])} tuits de la parte `train` de [TA1C](https://github.com/gmordecki/TA1C), de 18 medios en español de 12 países, cada uno anotado por tres personas, con el reparto del propio corpus.
- **Limpieza al entrenar**: se quitan los enlaces, las cuentas (`@…`), las etiquetas (`#…`), los corchetes y las barras «|», que es donde los tuits llevan las marcas del medio. Al usarlo, el texto entra tal cual.
- **Receta, fijada antes de medir**: AdamW (tasa {f"{LEARNING_RATE:.0e}".replace("e-0", "e-")}, decaimiento {f"{DECAY:g}".replace(".", ",")}), lote {BATCH}, {EPOCHS} épocas, calentamiento lineal del {WARMUP * 100:.0f} %, recorte del gradiente a {CLIP:g}, {MAX_TOKENS} tokens y fp16 en la GPU. Se afinó el modelo entero, con una capa de clasificación nueva. Tres semillas: ésta es la {seed}, la de mejor F1 en `validation`.
- Vota la etiqueta más probable, sin umbral.

## Resultados

F1 de la clase clickbait, con su precisión (P) y su recall (R). Al lado, la regresión logística interpretable del mismo sistema, con su umbral de 0,35, sobre los mismos tuits.

| | Este modelo | La regresión logística |
|---|---|---|
| TA1C `validation` ({_thousands(tweets["validation"])} tuits) | {_cell(beto_validation)} | {_cell(linear_validation)} |
| Medios fuera ({_thousands(tweets["fuera"])} tuits) | {_cell(beto_held_out)} | {_cell(linear_held_out)} |
| TA1C `test` ({_thousands(tweets["test"])} tuits), abierto una vez | **{_cell(beto_test)}**, AUC {_comma(beto_test["auc"])} | {_cell(linear_test)} |

**Medios fuera**: seis pliegues de tres medios sobre `train` y `validation`. En cada uno se entrena con la misma receta y los otros quince medios, y se mide en esos tres. Es lo único que mide medios que el modelo no ha visto: en TA1C, los 18 medios están en las tres partes.

Los autores de TA1C publican un F1 de 0,84 en `test` con BETO afinado.

## Límites

- Se entrenó y se midió con tuits de medios, no con titulares de portada: fuera de ese registro, sin medir.
- En `test` están los mismos 18 medios que en `train`, así que acertar ahí puede ser, en parte, reconocer al medio. Con medios que no ha visto rinde igual ({_comma(beto_held_out["f1"])}), lo que sugiere que se apoya poco en eso.
- La limpieza quita las marcas evidentes del medio, no su estilo, y casi no cambia el resultado: en `validation`, la media de las tres semillas es {_comma(clean)} limpiando y {_comma(as_is)} sin limpiar.
- Es una caja negra: no explica sus decisiones. En el sistema del que forma parte se contrasta con señales interpretables.
- Sólo español.

## Licencia y atribución

Deriva de BETO y se publica con su misma licencia, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Lo que se cambió: se le añadió una capa de clasificación y se afinó entero con TA1C para distinguir el clickbait.

- **BETO**: Cañete, J., Chaperon, G., Fuentes, R., Ho, J.-H., Kang, H. y Pérez, J. (2020). *Spanish Pre-Trained BERT Model and Evaluation Data*. PML4DC at ICLR 2020. [github.com/dccuchile/beto](https://github.com/dccuchile/beto). Sus autores advierten de que no pueden asegurar que todos los textos con que se entrenó BETO tengan licencias compatibles con CC BY 4.0, sobre todo para uso comercial; el aviso vale también para este modelo.
- **TA1C**: Mordecki, G., Moncecchi, G. y Couto, J. (2025). *Te Ahorré Un Click: A Revised Definition of Clickbait and Detection in Spanish News*. En *Advances in Artificial Intelligence – IBERAMIA 2024*, LNCS, págs. 387–399. Springer. [doi:10.1007/978-3-031-80366-6_32](https://doi.org/10.1007/978-3-031-80366-6_32). Los datos, con licencia MIT: [github.com/gmordecki/TA1C](https://github.com/gmordecki/TA1C).
"""


def folder() -> None:
    """Prepara en `PUBLISH_DIR` lo que el autor sube al Hub, si la regla se cumplió.

    Los ficheros son los de la elegida tal cual se midieron, y la ficha se
    escribe con las cifras de lo guardado por las otras partes, recalculadas
    aquí: nada copiado a mano. La subida la hace el autor, con un token de
    escritura propio (el del `.env` es de lectura).
    """
    chosen = _read(CACHE / "validation.json")
    held_out = _read(CACHE / "medios_fuera.json")
    opened = _read(CACHE / "test.json")
    if chosen is None or held_out is None or opened is None:
        raise SystemExit("Antes, `validation`, `medios-fuera` y `test`.")
    seed = chosen["semilla"]
    if opened["semilla"] != seed or held_out["semilla"] != seed:
        raise SystemExit("`test` o `medios-fuera` no son de la semilla elegida.")
    source = MODELS_DIR / f"semilla{seed}"
    if sorted(path.name for path in source.iterdir()) != sorted(MODEL_FILES):
        raise SystemExit(f"{source} no trae exactamente {', '.join(MODEL_FILES)}.")

    validation_set = ta1c("validation")
    folds = [
        _read(CACHE / f"medios_fuera_{number}.json")
        for number in range(1, len(FOLDS) + 1)
    ]
    held_out_labels = [label for fold in folds for label in fold["etiquetas"]]
    metrics = {
        "validation": _versus_linear(
            validation_set,
            _read(CACHE / f"validation_semilla{seed}_limpio.json")["entrada_tal_cual"],
        ),
        "fuera": (
            measurement(
                held_out_labels,
                [probability for fold in folds for probability in fold["beto"]],
            ),
            measurement(
                held_out_labels,
                [probability for fold in folds for probability in fold["lineal"]],
                LINEAR_THRESHOLD,
            ),
        ),
        "test": _versus_linear(ta1c("test"), opened["probabilidades"]),
    }
    if metrics["test"][0]["f1"] < TEST_BAR or not held_out["cumple"]:
        raise SystemExit("La regla de #242 no se cumplió: no hay nada que publicar.")

    # Cuánto pesaba el atajo: la media de las tres semillas, entrenadas
    # limpias y tal cual, con la entrada tal cual.
    validation_labels = [row["label"] for row in validation_set]
    clean, as_is = (
        statistics.mean(
            measurement(
                validation_labels,
                _read(CACHE / f"validation_semilla{other}_{trained}.json")[
                    "entrada_tal_cual"
                ],
            )["f1"]
            for other in SEEDS
        )
        for trained in ("limpio", "tal_cual")
    )

    PUBLISH_DIR.mkdir(parents=True, exist_ok=True)
    for name in MODEL_FILES:
        shutil.copyfile(source / name, PUBLISH_DIR / name)
    tweets = {
        "train": len(ta1c("train")),
        "validation": len(validation_set),
        "fuera": len(held_out_labels),
        "test": len(opened["probabilidades"]),
    }
    (PUBLISH_DIR / "README.md").write_text(
        _card(seed, metrics, (clean, as_is), tweets), encoding="utf-8"
    )
    leftover = {path.name for path in PUBLISH_DIR.iterdir()} - {
        *MODEL_FILES,
        "README.md",
    }
    if leftover:
        raise SystemExit(
            f"En {PUBLISH_DIR} sobra {', '.join(sorted(leftover))}: quítalo."
        )

    print(f"== {PUBLISH_DIR}, para {REPOSITORY}")
    for path in sorted(PUBLISH_DIR.iterdir()):
        print(f"  {path.name:24} {_thousands(path.stat().st_size):>13} bytes")
    print(
        f"  sha256 de los pesos: {_fingerprint(PUBLISH_DIR / 'model.safetensors')[:12]}"
    )
    print(
        f"\nPara subirlo, con un token de escritura propio:\n"
        f"  .venv/bin/hf upload {REPOSITORY} {PUBLISH_DIR.relative_to(CACHE.parents[1])} ."
    )


def main() -> None:
    parts = {
        "memoria": memory,
        "validation": validation,
        "medios-fuera": held_out_outlets,
        "test": test,
        "tiempo": timing,
        "carpeta": folder,
    }
    part = sys.argv[1] if len(sys.argv) > 1 else ""
    if part not in parts:
        raise SystemExit(
            f"Uso: python -m backend.evaluation.eval_dedicated_es [{' | '.join(parts)}]"
        )
    parts[part]()


if __name__ == "__main__":
    main()

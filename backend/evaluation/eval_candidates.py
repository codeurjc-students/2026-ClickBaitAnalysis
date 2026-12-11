"""¿Quién ocupa la tercera plaza de `forma`? (issue #115)

`detect_clickbait` usa `facebook/bart-large-mnli`, elegido en E3-02 **por
eliminación**: era lo único que el serverless de HuggingFace servía para esto. La
condición del aplazamiento —«si llega la infra»— se cumplió en la Épica 5 con
`LocalNLPClient`, y nadie volvió a la nota. #109 midió el coste: 63,7 % de
acierto, la señal más floja de la dimensión.

Esto compara candidatos para sustituirlo. **No basta con que acierten más.**

LOS TRES CRITERIOS, y por qué son tres

1. **Acierto fuera de dominio**, contra la clase mayoritaria y no en absoluto. Con
   Webis al 69 % de negativos, responder «no» a todo ya da 69 %.

2. **Independencia del par acoplado.** Un candidato preciso que coincida con
   léxico+lineal no aporta nada: la plaza no necesita otra confirmación, necesita
   una señal capaz de discrepar con fundamento. Sin este criterio se elegiría el
   más exacto, que puede ser justamente el más redundante.

3. **Ausencia de memorización.** `elozano/bert-base-cased-clickbait-news` sacó un
   99,7 % en Chakraborty y un F1 de 0,185 en Webis: había memorizado el corpus con
   el que lo medíamos. De ahí el campo ``trained_on``, que no es documentación
   sino **lo que decide en qué corpus se le evalúa**: a cada candidato se le juzga
   por el material que NO vio. Para los que no declaran su dataset, el patrón
   —alto en uno, desplome en el otro— sigue delatándolo.

Los dos corpus miden cosas distintas y por eso se conservan los dos: Chakraborty
etiqueta **por fuente** (BuzzFeed = clickbait) y Webis por **juicio humano**
(`truthMean`). Un modelo entrenado en el primero puede lucir sin haber aprendido
clickbait; ninguno entrenado en el segundo puede evaluarse honestamente en él.

    NLP_BACKEND=local python -m backend.evaluation.eval_candidates
"""

import json
from dataclasses import dataclass
from pathlib import Path

# Se importan los MÓDULOS y no sus funciones porque ambos exportan una
# `stratified_sample` distinta —una estratifica pares, la otra ternas con
# `truthMean`— y con el prefijo delante se ve cuál es cuál en el punto de uso.
from backend.evaluation import eval_coupling as coupling
from backend.evaluation import eval_transfer as transf
from backend.evaluation.eval_external import load_external
from backend.evaluation.splits import load_split

_ROOT = Path(__file__).resolve().parents[2]

SEED = 24
N_CHAKRABORTY = 300  # la misma muestra de #109, para que el kappa sea comparable
N_WEBIS = 600

# Sonda para fijar el mapeo de etiquetas de los clasificadores: las convenciones
# no están normalizadas entre modelos y cablear el positivo al revés invertiría
# el resultado sin que ninguna excepción avisara.
CLICKBAIT_PROBE = "17 Things Nobody Tells You About Working From Home"
FACTUAL_PROBE = "Federal Reserve raises interest rates by 0.25 percent"

ZS_LABELS = ["clickbait", "factual news"]


@dataclass(frozen=True)
class Candidate:
    """Un modelo a evaluar, con lo que hace falta para juzgarlo con justicia.

    ``trained_on`` es el campo que gobierna la comparación: nombra el corpus que
    el modelo YA VIO, y por tanto aquel en el que su puntuación no significa nada.
    ``None`` significa que no vio ninguno de los dos —el caso de los NLI
    genéricos—, y entonces ambos corpus son test honesto.
    """

    alias: str
    model: str
    mode: str  # "zero-shot" | "clasificacion"
    trained_on: str | None
    note: str = ""

    def honest(self, corpus: str) -> bool:
        return self.trained_on != corpus


CANDIDATES: tuple[Candidate, ...] = (
    Candidate(
        alias="INCUMBENTE bart-large-mnli",
        model="facebook/bart-large-mnli",
        mode="zero-shot",
        trained_on=None,
        note="elegido en E3-02 por eliminación; línea base a batir",
    ),
    Candidate(
        alias="Stremie roberta-base",
        model="Stremie/roberta-base-clickbait",
        mode="clasificacion",
        trained_on="webis",
        note="declara Webis-Clickbait-17: entrenado con ETIQUETA HUMANA, no por fuente",
    ),
    Candidate(
        alias="DeBERTa-v3-base NLI",
        model="MoritzLaurer/DeBERTa-v3-base-mnli-fever-anli",
        mode="zero-shot",
        trained_on=None,
        note="NLI más fuerte que BART; conserva la inmunidad al sesgo de fuente",
    ),
)


def _cache_key(cand: Candidate, corpus: str, n: int) -> str:
    """Nombre del fichero de caché.

    El incumbente reutiliza las claves que ya escribieron #109 y
    `eval_transfer`: son las mismas predicciones sobre las mismas muestras,
    y recalcularlas serían minutos de BART tirados.
    """
    if cand.model == "facebook/bart-large-mnli":
        legacy = {
            "chakraborty": f"zero_shot_dev_{n}_{SEED}",
            "webis": f"zero_shot_webis_{n}_{SEED}",
        }
        return legacy[corpus]
    slug = cand.model.replace("/", "_")
    return f"cand_{slug}_{corpus}_{n}_{SEED}"


def _cached(key: str, headlines: list[str], compute) -> list[int]:
    """Caché en disco con verificación de que corresponde a ESTA muestra.

    Se comparan los titulares y no sólo el nombre del fichero: una clave que
    coincidiera por casualidad daría un resultado equivocado en silencio, que es
    peor que no tener caché.
    """
    file = _ROOT / "var" / f"{key}.json"
    if file.exists():
        saved = json.loads(file.read_text(encoding="utf-8"))
        if saved["headlines"] == headlines:
            print(f"      (reusando {file.name})")
            return saved["veredictos"]
        print(f"      ({file.name} no corresponde a esta muestra: recalculando)")

    verdicts = compute()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        json.dumps({"headlines": headlines, "veredictos": verdicts}), encoding="utf-8"
    )
    return verdicts


def predict(cand: Candidate, headlines: list[str], corpus: str) -> list[int]:
    """Veredictos 0/1 del candidato, con caché."""

    def compute() -> list[int]:
        from transformers import pipeline

        if cand.mode == "zero-shot":
            pipe = pipeline("zero-shot-classification", model=cand.model)
            output = pipe(headlines, candidate_labels=ZS_LABELS)
            return [int(s["labels"][0] == "clickbait") for s in output]

        pipe = pipeline("text-classification", model=cand.model)
        probe = pipe([CLICKBAIT_PROBE, FACTUAL_PROBE])
        if probe[0]["label"] == probe[1]["label"]:
            raise RuntimeError(
                f"{cand.model}: la sonda no separa los dos casos ({probe}); "
                "el mapeo de etiquetas no se puede fijar automáticamente"
            )
        positive = probe[0]["label"]
        print(f"      etiqueta positiva: «{positive}»")
        return [int(s["label"] == positive) for s in pipe(headlines)]

    print(f"    {cand.alias} sobre {corpus} ({len(headlines)})...", flush=True)
    return _cached(_cache_key(cand, corpus, len(headlines)), headlines, compute)


def _pct(x: float) -> str:
    return f"{x * 100:.1f} %"


if __name__ == "__main__":
    # --- las dos muestras, con las mismas semillas que #109 ---
    dev = coupling.stratified_sample(load_split("dev"), N_CHAKRABORTY, seed=SEED)
    webis = transf.stratified_sample(load_external(), N_WEBIS, seed=SEED)

    corpus = {
        "chakraborty": {
            "headlines": [p[0] for p in dev],
            "y": [p[1] for p in dev],
            "truth": None,
            "etiqueta": "por FUENTE (BuzzFeed = clickbait)",
        },
        "webis": {
            "headlines": [d[0] for d in webis],
            "y": [d[1] for d in webis],
            "truth": [d[2] for d in webis],
            "etiqueta": "por JUICIO HUMANO (truthMean)",
        },
    }

    print("LAS DOS MUESTRAS")
    for name, c in corpus.items():
        base = transf.majority_class(c["y"])
        print(
            f"  {name:12} n={len(c['y']):>4}  positivos {_pct(sum(c['y']) / len(c['y']))}"
            f"  ·  mayoritaria {_pct(base)}  ·  etiqueta {c['etiqueta']}"
        )

    # El par acoplado, para medir independencia. Se calcula una vez por corpus.
    for c in corpus.values():
        c["lex"], c["lin"] = coupling.predictions(c["headlines"])

    print("\n\nEVALUACIÓN")
    summary = []
    for cand in CANDIDATES:
        print(f"\n{'=' * 78}\n{cand.alias}  ·  {cand.model}")
        if cand.note:
            print(f"  {cand.note}")
        seen = cand.trained_on or "ninguno de los dos"
        print(f"  entrenado en: {seen}")
        print(f"{'=' * 78}")

        print(f"\n  {'corpus':26} {'acierto':>8} {'prec':>7} {'rec':>7} {'F1':>7}")
        for name, c in corpus.items():
            pred = predict(cand, c["headlines"], name)
            m = transf.metrics(c["y"], pred)
            mark = "" if cand.honest(name) else "  <- CONTAMINADO (lo vio)"
            print(
                f"  {name:26} {_pct(m['acierto']):>8} {m['precision']:>7.3f} "
                f"{m['recall']:>7.3f} {m['f1']:>7.3f}{mark}"
            )
            c[cand.alias] = pred
            if cand.honest(name):
                summary.append((cand.alias, name, m))

        # --- criterio 2: ¿discrepa del par acoplado, o lo confirma? ---
        print("\n  INDEPENDENCIA en el test honesto (kappa contra el par acoplado)")
        for name, c in corpus.items():
            if not cand.honest(name):
                continue
            for other in ("lex", "lin"):
                a = coupling.agreement(c[cand.alias], c[other])
                other_name = "lexical" if other == "lex" else "linear"
                print(
                    f"    {name:12} vs {other_name:8} acuerdo {_pct(a['observado']):>8}"
                    f"   kappa {a['kappa']:>6.3f}"
                )

    # --- criterio 3 aplicado: respuesta a la intensidad, donde Webis es honesto ---
    print(
        f"\n\n{'=' * 78}\nRESPUESTA A LA INTENSIDAD (tercios de `truthMean`, solo positivos)"
    )
    print(f"{'=' * 78}")
    c = corpus["webis"]
    honest_ones = {
        cand.alias: c[cand.alias] for cand in CANDIDATES if cand.honest("webis")
    }
    honest_ones["lexical"] = c["lex"]
    rows = transf.recall_by_intensity(c["y"], c["truth"], honest_ones)

    header = f"  {'tramo':12} {'n':>4} {'truthMean':>10}"
    for name in honest_ones:
        header += f" {name[:13]:>14}"
    print(header)
    for label, row in zip(("tibios", "medios", "flagrantes"), rows, strict=True):
        line = f"  {label:12} {row['n']:>4} {row['truth_medio']:>10.2f}"
        for name in honest_ones:
            line += f" {_pct(row[name]):>14}"
        print(line)

    print("\n\nRESUMEN · sólo tests honestos")
    print(f"  {'candidato':28} {'corpus':14} {'F1':>7} {'acierto':>9}")
    for alias, name, m in summary:
        print(f"  {alias:28} {name:14} {m['f1']:>7.3f} {_pct(m['acierto']):>9}")
    print("\n  Recuerda los tres criterios: acierto fuera de dominio, INDEPENDENCIA")
    print("  del par acoplado, y ausencia del patrón de memorización.")

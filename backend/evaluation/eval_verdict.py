"""¿Debe el engaño pisar a la forma en el veredicto? (issue #124)

Hasta #124, `_overall` derivaba la etiqueta global con una jerarquía: si la
dimensión de engaño decía «sí», el veredicto era `deceptive` dijera lo que dijera
la forma. Desde #124 corre «veto si discrepa» (abajo), elegida con este guion; la
regla de antes queda escrita aquí, en `rule_before_124`, para que la
comparación se pueda repetir. El
razonamiento —un titular sobrio cuyo cuerpo no cumple es clickbait aunque las
señales de forma no lo vean— era bueno. Lo que #92 midió después es que la única
señal de esa dimensión, la incoherencia, acierta el 12 % de las veces justo
donde decide sola. Esto mide lo que le pasa al VEREDICTO, no a la señal.

LAS TRES REGLAS, Y DÓNDE DIFIEREN

Sólo difieren cuando el engaño dice «sí» y la forma no lo apoya: dice «no» o sus
señales discrepan. En todo lo demás, las tres son la de antes de #124:

- la de antes de #124: `deceptive`;
- sin veto (opción 2 de #124): `ambiguous`. La discrepancia ENTRE dimensiones se
  declara igual que la que hay DENTRO de una;
- cascada (opción 4): el engaño sólo cuenta si la forma dice «sí»; si no, manda
  la forma (`factual` con la forma en «no», `ambiguous` con discrepancia).

LA REGLA, FIJADA ANTES DE MEDIR (comentario en #124, 4 oct 2026)

La de antes se queda sólo si `deceptive` acierta al menos la mitad de las veces
cuando la forma no lo apoya: precisión ≥ 0,50, el suelo que #92 fijó para una
señal que pisa a las demás. Si no llega, la elección entre las otras dos la hace
el autor con los datos de la sección 3.

CON EL CÓDIGO DE PRODUCCIÓN, NO CON LAS CACHÉS DE #92

Cada par pasa por `analyze()` del orquestador. Las similitudes que #92 guardó en
`var/` se calcularon con el cuerpo entero, y producción lo recorta a 1.000
caracteres antes de comparar (`IncoherenceDetector._lead`): reutilizarlas sería
medir un sistema que no es el que corre. El resultado de cada par se guarda en
`var/`, así que sólo la primera ejecución es lenta, y si se corta se retoma
donde se quedó. La caché lleva la huella de todo lo que decide el resultado
—el código y los datos de las señales, el orquestador, los modelos efectivos y,
desde #93, los umbrales efectivos—, para que una caché de otro sistema no se
cuele en silencio.

La etiqueta humana es la de clickbait de Webis (`truthMean`): no hay una de
engaño. Es la misma limitación que la de #92.

LO QUE SE AÑADIÓ AL VER LOS DATOS (4 oct 2026)

La regla dio por buena la de antes (59,6 % ≥ 0,50), pero la sección 2 enseñó que
ese número junta dos casos opuestos: con la forma en discrepancia, `deceptive`
acertó el 68,4 %; con las tres señales de forma en «no», el 13,3 %. De ahí sale
una cuarta regla que NO estaba en la fijada antes de medir, «veto si
discrepa»: el engaño desempata una forma dividida, pero no contradice a una
forma unánime, y entonces el veredicto es `ambiguous`. El destino es una
decisión de postura del autor, no de los datos —`factual` daría las mismas
cifras, porque ninguna de las dos cuenta como clickbait—: la discrepancia entre
dimensiones se enseña, no se resuelve.

Por elegirse viendo los datos, se valida como en #92 (sección 4): el criterio se
aplica por subgrupo en una mitad y se comprueba en la otra.

    NLP_BACKEND=local python -m backend.evaluation.eval_verdict

Con un número detrás, prueba sólo los primeros pares y no toca la caché.
"""

import asyncio
import hashlib
import json
import random
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError
from sklearn.metrics import precision_recall_fscore_support

from backend.analysis.domain import (
    AnalyzeRequest,
    Dimension,
    DimensionVerdict,
    OverallVerdict,
)
from backend.analysis.orchestrator import _overall, analyze
from backend.core.language import ENGLISH, Language
from backend.evaluation.eval_ambiguity import is_unanimous
from backend.evaluation.eval_incoherence import (
    CALIBRATION_HALF,
    SEED,
    SPLIT,
    load_pairs,
)
from backend.integrations.nlp.factory import (
    get_incoherence_detector,
    get_invocation,
    get_model_id,
    get_threshold,
    languages_of,
)

_ROOT = Path(__file__).resolve().parents[2]
CACHE = _ROOT / "var" / f"veredicto_{SPLIT}.json"

# Lo que decide el resultado de un par. Si cambia cualquiera de estos ficheros,
# la caché deja de valer.
DECIDING = (
    _ROOT / "backend" / "integrations" / "nlp",
    _ROOT / "backend" / "analysis" / "orchestrator.py",
    _ROOT / "backend" / "analysis" / "domain.py",
)
SIGNALS_WITH_MODEL = ("detect_clickbait", "analyze_sentiment")

# El suelo de la regla (#124), fijado antes de medir: el mismo de #92.
MIN_PRECISION = 0.50
# Cada cuántos pares se guarda lo hecho, para poder retomar.
EVERY = 500
POSITIVES = {OverallVerdict.DECEPTIVE, OverallVerdict.STYLISTIC_CLICKBAIT}

Rule = Callable[[list[DimensionVerdict]], OverallVerdict]


# ----------------------------------------------------------- las condiciones


def _by_language(signal: str) -> list[tuple[str, Language]]:
    """Cada idioma que analiza la señal, con la clave con la que va en las
    condiciones: la de siempre en inglés, y con el idioma detrás en los demás.

    Desde #230 los modelos y los umbrales son por idioma. Webis-17 se analiza en
    inglés, pero los pocos pares que no se detectan en inglés los decidiría un
    modelo en su idioma si se configurara uno: si no entrara en la huella, una
    caché de otro sistema se colaría sin avisar (#119). Sin ninguno, las claves
    y los valores son los de antes.
    """
    return [
        (signal if language == ENGLISH else f"{signal} ({language})", language)
        for language in languages_of(signal)
    ]


def models() -> dict[str, str]:
    """Los modelos EFECTIVOS: los de la ficha, o los de la configuración si hay."""
    effective = {
        key: get_model_id(signal, language)
        for signal in SIGNALS_WITH_MODEL
        for key, language in _by_language(signal)
    }
    # Desde #159, en la dedicada deciden también el modo y las etiquetas: el
    # mismo id como zero-shot es otra señal.
    for key, language in _by_language("detect_clickbait"):
        effective[key] = get_invocation("detect_clickbait", language).model_dump_json()
    for key, language in _by_language("detect_clickbait_incoherence"):
        effective[key] = get_incoherence_detector(language).model_id
    return effective


def thresholds() -> dict[str, float]:
    """Los umbrales EFECTIVOS (#93): los de los detectores, o los configurados.

    Van en la huella porque deciden el voto de dos señales: sin ellos, una
    ejecución con otro umbral reutilizaría la caché del anterior sin avisar.
    """
    effective = {
        key: get_threshold("detect_clickbait_lexical", language)
        for key, language in _by_language("detect_clickbait_lexical")
    }
    for key, language in _by_language("detect_clickbait_incoherence"):
        effective[key] = get_incoherence_detector(language).threshold
    return effective


def fingerprint() -> str:
    """Un resumen de todo lo que decide el resultado de un par."""
    summary = hashlib.sha256()
    files = []
    for path in DECIDING:
        if path.is_dir():
            files += [
                file
                for file in path.rglob("*")
                if file.is_file() and "__pycache__" not in file.parts
            ]
        else:
            files.append(path)
    for file in sorted(files):
        summary.update(str(file.relative_to(_ROOT)).encode())
        summary.update(file.read_bytes())
    summary.update(json.dumps(models(), sort_keys=True).encode())
    summary.update(json.dumps(thresholds(), sort_keys=True).encode())
    return summary.hexdigest()[:12]


def _git(*arguments: str) -> str:
    output = subprocess.run(
        ["git", *arguments], cwd=_ROOT, capture_output=True, text=True, check=False
    )
    return output.stdout.strip()


def conditions(pairs: list[dict]) -> None:
    uncommitted = _git(
        "status",
        "--porcelain",
        "--",
        *(str(path.relative_to(_ROOT)) for path in DECIDING),
    )
    print("== condiciones")
    print(f"  fecha: {datetime.now(UTC).astimezone().isoformat(timespec='seconds')}")
    print(
        f"  commit: {_git('rev-parse', '--short', 'HEAD')}"
        + (
            "  ⚠️ CON CAMBIOS SIN COMMITEAR en lo que decide el resultado"
            if uncommitted
            else ""
        )
    )
    print(f"  huella: {fingerprint()}")
    for signal, model in models().items():
        print(f"  {signal}: {model}")
    print(
        "  umbrales: "
        + " · ".join(
            f"{signal} {threshold:g}" for signal, threshold in thresholds().items()
        )
    )
    print(f"  pares titular–cuerpo de Webis-17 ({SPLIT}): {len(pairs)}")
    # Producción corre en CPU; aquí, si hay GPU, las librerías la usan. Las
    # diferencias de coma flotante sólo moverían un caso en el filo del corte.
    import torch

    print(f"  torch {torch.__version__} · GPU disponible: {torch.cuda.is_available()}")


# --------------------------------------------------- pasar cada par por analyze()


async def _analyze(pair: dict) -> dict:
    """Lo que el veredicto necesita de un par, sacado de `analyze()`."""
    row = {"id": pair["id"], "label": pair["label"], "unanime": is_unanimous(pair)}
    try:
        request = AnalyzeRequest(headline=pair["headline"], content=pair["content"])
    except ValidationError:
        # Un titular en blanco: la API lo rechazaría con un 422.
        return {**row, "rechazado": True}
    response = await analyze(request)
    incoherence = next(
        signal
        for signal in response.signals
        if signal.name == "detect_clickbait_incoherence"
    )
    return {
        **row,
        "senales": {
            signal.name: {"estado": signal.status.value, "voto": signal.is_clickbait}
            for signal in response.signals
        },
        "similitud": (incoherence.data or {}).get("similarity"),
        "dimensiones": [
            dimension.model_dump(mode="json") for dimension in response.dimensions
        ],
        "veredicto": response.verdict.value,
    }


def _resume(key: str, ids: list[str]) -> list[dict]:
    """Lo ya hecho con este mismo sistema y estos mismos pares, o nada."""
    if not CACHE.exists():
        return []
    saved = json.loads(CACHE.read_text(encoding="utf-8"))
    if saved["huella"] != key or saved["ids"] != ids:
        print("  (la caché es de otro sistema o de otros pares: se empieza de cero)")
        return []
    return saved["filas"]


def _save(key: str, ids: list[str], rows: list[dict]) -> None:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(
        json.dumps({"huella": key, "ids": ids, "filas": rows}), encoding="utf-8"
    )


async def evaluate(pairs: list[dict], *, use_cache: bool = True) -> list[dict]:
    """Pasa cada par por `analyze()`, guardando cada `EVERY` pares."""
    key = fingerprint()
    ids = [pair["id"] for pair in pairs]
    rows = _resume(key, ids) if use_cache else []
    if len(rows) == len(pairs):
        print("  (reusando los resultados guardados)")
        return rows
    if rows:
        print(f"  (retomando en el par {len(rows)})")

    start = time.perf_counter()
    done_at_start = len(rows)
    for index in range(len(rows), len(pairs)):
        rows.append(await _analyze(pairs[index]))
        done = index + 1
        if done % EVERY == 0 or done == len(pairs):
            if use_cache:
                _save(key, ids, rows)
            pace = (time.perf_counter() - start) / (done - done_at_start)
            remain = pace * (len(pairs) - done) / 60
            print(
                f"  {done}/{len(pairs)} · {pace:.3f} s por par · quedan ~{remain:.0f} min",
                flush=True,
            )
    return rows


# ------------------------------------------------------------------ las reglas


def _form_without_support(
    dimensions: list[DimensionVerdict],
) -> DimensionVerdict | None:
    """La dimensión de forma, si este par es de los que separan las reglas.

    Son los pares donde el engaño dice «sí» y la forma no lo apoya: dice «no» o
    sus señales discrepan. Una forma que no votó no cuenta como falta de apoyo:
    no hay nada con lo que discrepar.
    """
    by_dimension = {verdict.dimension: verdict for verdict in dimensions}
    deception = by_dimension.get(Dimension.DECEPTION)
    form = by_dimension.get(Dimension.FORM)
    if (
        deception is None
        or not deception.is_clickbait
        or form is None
        or form.is_clickbait
    ):
        return None
    return form


def rule_before_124(dimensions: list[DimensionVerdict]) -> OverallVerdict:
    """La jerarquía que tenía `_overall` hasta #124, escrita aquí.

    Producción la cambió por lo que midió este guion, así que importarla ya no
    reproduciría la comparación: se copia tal como era (`orchestrator.py` en
    `66891c5`), y `check` vigila que la de producción sea «veto si discrepa».
    """
    if not dimensions:
        return OverallVerdict.NO_DATA
    by_dimension = {verdict.dimension: verdict for verdict in dimensions}
    deception = by_dimension.get(Dimension.DECEPTION)
    form = by_dimension.get(Dimension.FORM)
    if deception is not None and deception.is_clickbait:
        return OverallVerdict.DECEPTIVE
    if form is not None and form.is_clickbait:
        return OverallVerdict.STYLISTIC_CLICKBAIT
    if any(verdict.is_clickbait is None for verdict in dimensions):
        return OverallVerdict.AMBIGUOUS
    return OverallVerdict.FACTUAL


def rule_without_veto(dimensions: list[DimensionVerdict]) -> OverallVerdict:
    if _form_without_support(dimensions) is not None:
        return OverallVerdict.AMBIGUOUS
    return rule_before_124(dimensions)


def cascade_rule(dimensions: list[DimensionVerdict]) -> OverallVerdict:
    if _form_without_support(dimensions) is not None:
        without_deception = [
            verdict
            for verdict in dimensions
            if verdict.dimension != Dimension.DECEPTION
        ]
        return rule_before_124(without_deception)
    return rule_before_124(dimensions)


def _subgroup(form: DimensionVerdict) -> str:
    """En cuál de los dos casos de la sección 2 cae una forma sin apoyo."""
    return "forma «no»" if form.is_clickbait is False else "forma en discrepancia"


SUBGROUPS = ("forma «no»", "forma en discrepancia")


def _rule_with_veto_in(subgroups_with_veto: set[str]) -> Rule:
    """La jerarquía de antes de #124, sin el veto donde no se conserva."""

    def rule(dimensions: list[DimensionVerdict]) -> OverallVerdict:
        form = _form_without_support(dimensions)
        if form is not None and _subgroup(form) not in subgroups_with_veto:
            return OverallVerdict.AMBIGUOUS
        return rule_before_124(dimensions)

    return rule


def rule_veto_if_disagrees(dimensions: list[DimensionVerdict]) -> OverallVerdict:
    """Elegida AL VER la sección 2: el engaño sólo pisa a una forma dividida."""
    form = _form_without_support(dimensions)
    if form is not None and form.is_clickbait is False:
        return OverallVerdict.AMBIGUOUS
    return rule_before_124(dimensions)


RULES: dict[str, Rule] = {
    "antes de #124": rule_before_124,
    "sin veto": rule_without_veto,
    "cascada": cascade_rule,
    "veto si discrepa": rule_veto_if_disagrees,
}


# ---------------------------------------------------------------- las medidas


def _dimensions(row: dict) -> list[DimensionVerdict]:
    return [DimensionVerdict.model_validate(saved) for saved in row["dimensiones"]]


def _pct(part: int, total: int) -> str:
    return f"{100 * part / total:.1f} %" if total else "—"


def _prf(labels: list[int], predicted: list[int]) -> str:
    precision, recall, f1, _ = precision_recall_fscore_support(
        labels, predicted, average="binary", zero_division=0
    )
    return f"P {precision:.3f} · R {recall:.3f} · F1 {f1:.3f}"


def check(rows: list[dict]) -> None:
    """Cada señal por separado, para cotejar con #124 y #92 antes de leer nada."""
    print(f"\n{'=' * 78}\n1 · COMPROBACIÓN: CADA SEÑAL POR SEPARADO\n{'=' * 78}")
    for signal in (
        "detect_clickbait",
        "detect_clickbait_lexical",
        "detect_clickbait_linear",
        "detect_clickbait_incoherence",
    ):
        states = Counter(row["senales"][signal]["estado"] for row in rows)
        voted = [row for row in rows if row["senales"][signal]["voto"] is not None]
        labels = [row["label"] for row in voted]
        votes = [int(row["senales"][signal]["voto"]) for row in voted]
        print(f"  {signal:30} {_prf(labels, votes)} · {dict(states)}")
    print(
        "  Para cotejar: #124 da F1 0,758 a la dedicada en este split, y #92, P 0,649"
    )
    print("  a la incoherencia en su mitad de test (aquí es el corpus entero).")

    # Dos comprobaciones. La primera, que reaplicar `_overall` sobre lo guardado
    # da lo mismo que dio `analyze()`: comparar reglas sobre la caché es fiel.
    # La segunda, desde #124, que lo que corre en producción es lo que se eligió.
    distinct = sum(
        1 for row in rows if _overall(_dimensions(row)).value != row["veredicto"]
    )
    print(
        f"\n  `_overall` frente al veredicto que dio `analyze()`: {distinct} distintos (tiene que ser 0)"
    )
    distinct = sum(
        1
        for row in rows
        if _overall(_dimensions(row)) != rule_veto_if_disagrees(_dimensions(row))
    )
    print(
        f"  `_overall` frente a «veto si discrepa»: {distinct} distintos (desde #124, tiene que ser 0)"
    )


def apply_rule(rows: list[dict]) -> None:
    """La regla de #124: ¿acierta `deceptive` donde la forma no lo apoya?"""
    print(
        f"\n{'=' * 78}\n2 · LA REGLA: PRECISIÓN DE `deceptive` DONDE LA FORMA NO LO APOYA\n{'=' * 78}"
    )
    at_stake = [(row, _form_without_support(_dimensions(row))) for row in rows]
    at_stake = [(row, form) for row, form in at_stake if form is not None]
    groups = {
        "forma «no»": [row for row, form in at_stake if form.is_clickbait is False],
        "forma en discrepancia": [
            row for row, form in at_stake if form.is_clickbait is None
        ],
        "las dos": [row for row, _ in at_stake],
    }
    for name, group in groups.items():
        hits = sum(row["label"] for row in group)
        print(
            f"  {name:22} {len(group):>6} pares · clickbait según los anotadores: {hits:>5} · precisión {_pct(hits, len(group))}"
        )
    all_indices = groups["las dos"]
    print(f"\n  en juego: {_pct(len(all_indices), len(rows))} de los pares")
    if not all_indices:
        print("  -> ningún par en juego: la regla no se puede aplicar")
        return
    precision = sum(row["label"] for row in all_indices) / len(all_indices)
    if precision >= MIN_PRECISION:
        print(
            f"  -> {precision:.3f} ≥ {MIN_PRECISION}: SE QUEDA la regla de antes de #124"
        )
    else:
        print(
            f"  -> {precision:.3f} < {MIN_PRECISION}: CAE la regla de antes de #124; la elección es del autor (sección 3)"
        )


def compare(rows: list[dict]) -> None:
    """Lo que cambia con cada regla, para elegir entre las alternativas."""
    print(f"\n{'=' * 78}\n3 · PARA ELEGIR: LO QUE CAMBIA CON CADA REGLA\n{'=' * 78}")
    verdicts = {
        name: [rule(_dimensions(row)) for row in rows] for name, rule in RULES.items()
    }
    labels = [row["label"] for row in rows]
    unanimous = [index for index, row in enumerate(rows) if row["unanime"]]

    print("\n  Cuántos titulares caen en cada etiqueta:")
    print(f"  {'':16}" + "".join(f"{label.value:>23}" for label in OverallVerdict))
    for name, items in verdicts.items():
        count = Counter(items)
        print(
            f"  {name:16}"
            + "".join(
                f"{count[label]:>14} ({_pct(count[label], len(items)):>6})"
                for label in OverallVerdict
            )
        )

    print(
        "\n  «Es clickbait» (`deceptive` o `stylistic_clickbait`) frente a la etiqueta humana:"
    )
    for name, items in verdicts.items():
        predicted = [int(verdict in POSITIVES) for verdict in items]
        in_unanimous = _prf(
            [labels[index] for index in unanimous],
            [predicted[index] for index in unanimous],
        )
        print(
            f"  {name:16} todo: {_prf(labels, predicted)}   ·   unánimes ({len(unanimous)}): {in_unanimous}"
        )

    print("\n  Dentro de cada etiqueta, cuántos son clickbait según los anotadores:")
    for name, items in verdicts.items():
        parts = []
        for label in (
            OverallVerdict.DECEPTIVE,
            OverallVerdict.AMBIGUOUS,
            OverallVerdict.FACTUAL,
        ):
            inner = [
                labels[index] for index, verdict in enumerate(items) if verdict == label
            ]
            parts.append(f"{label.value} {_pct(sum(inner), len(inner))}")
        print(f"  {name:16} " + " · ".join(parts))

    print("\n  Lo que cambia respecto a la regla de antes de #124:")
    for name in ("sin veto", "cascada", "veto si discrepa"):
        changes = Counter(
            (verdicts["antes de #124"][index].value, verdict.value)
            for index, verdict in enumerate(verdicts[name])
            if verdict != verdicts["antes de #124"][index]
        )
        if not changes:
            print(f"  {name:16} (ninguno)")
        for (before, after), how_many in sorted(changes.items()):
            clickbait = sum(
                labels[index]
                for index, verdict in enumerate(verdicts[name])
                if verdicts["antes de #124"][index].value == before
                and verdict.value == after
            )
            print(
                f"  {name:16} {before} → {after}: {how_many} pares, {_pct(clickbait, how_many)} clickbait según los anotadores"
            )


def _subgroup_labels(rows: list[dict], indices: list[int], subgroup: str) -> list[int]:
    """La etiqueta humana de los pares de una mitad que caen en un subgrupo."""
    labels = []
    for index in indices:
        form = _form_without_support(_dimensions(rows[index]))
        if form is not None and _subgroup(form) == subgroup:
            labels.append(rows[index]["label"])
    return labels


def validate_in_halves(rows: list[dict]) -> None:
    """La regla elegida al ver los datos, elegida en una mitad y medida en la otra.

    El mismo reparto que #92, con su semilla y su proporción. En la mitad de
    elección se aplica el criterio de la sección 2 por subgrupo —el veto se
    queda donde `deceptive` acierta al menos `MIN_PRECISION`—; en la de
    comprobación se mira si cada subgrupo cae del mismo lado del corte, y si la
    regla que sale mejora a la de antes sobre datos que no la eligieron.
    """
    print(
        f"\n{'=' * 78}\n4 · LA REGLA ELEGIDA AL VER LOS DATOS, VALIDADA EN DOS MITADES\n{'=' * 78}"
    )
    indices = list(range(len(rows)))
    random.Random(SEED).shuffle(indices)
    cutoff = int(len(indices) * CALIBRATION_HALF)
    selection, verification = indices[:cutoff], indices[cutoff:]
    print(
        f"  elección: {len(selection)} pares · comprobación: {len(verification)} (el reparto de #92)"
    )

    with_veto = set()
    print(
        f"\n  {'precisión de `deceptive`':24} {'en la elección':>26} {'en la comprobación':>24}"
    )
    for subgroup in SUBGROUPS:
        in_selection = _subgroup_labels(rows, selection, subgroup)
        in_verification = _subgroup_labels(rows, verification, subgroup)
        if not in_selection or not in_verification:
            print(f"  {subgroup:24} sin pares en alguna mitad")
            continue
        selection_precision = sum(in_selection) / len(in_selection)
        verification_precision = sum(in_verification) / len(in_verification)
        if selection_precision >= MIN_PRECISION:
            with_veto.add(subgroup)
        same_side = (selection_precision >= MIN_PRECISION) == (
            verification_precision >= MIN_PRECISION
        )
        decision = "→ veto" if subgroup in with_veto else "→ sin veto"
        print(
            f"  {subgroup:24} {_pct(sum(in_selection), len(in_selection)):>8} de {len(in_selection):>4} {decision:>11}"
            f" {_pct(sum(in_verification), len(in_verification)):>12} de {len(in_verification):>4}"
            f"  {'mismo lado del corte' if same_side else 'CAMBIA DE LADO'}"
        )

    chosen = _rule_with_veto_in(with_veto)
    agrees = with_veto == {"forma en discrepancia"}
    print(
        f"\n  regla elegida en la primera mitad: veto en {sorted(with_veto) or 'ninguno'}"
        + (" — es «veto si discrepa»" if agrees else " — NO es «veto si discrepa»")
    )

    labels = [rows[index]["label"] for index in verification]
    unanimous = [index for index in verification if rows[index]["unanime"]]
    print(
        "\n  En la mitad de comprobación, «es clickbait» frente a la etiqueta humana:"
    )
    for name, rule in (("antes de #124", rule_before_124), ("elegida", chosen)):
        predicted = [
            int(rule(_dimensions(rows[index])) in POSITIVES) for index in verification
        ]
        unanimous_predicted = [
            int(rule(_dimensions(rows[index])) in POSITIVES) for index in unanimous
        ]
        in_unanimous = _prf(
            [rows[index]["label"] for index in unanimous], unanimous_predicted
        )
        print(
            f"  {name:16} todo: {_prf(labels, predicted)}   ·   unánimes ({len(unanimous)}): {in_unanimous}"
        )


def main() -> None:
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    pairs = load_pairs()[:limit]
    conditions(pairs)
    if limit:
        print(f"  PRUEBA con los primeros {limit}: no se lee ni se escribe la caché")
    rows = asyncio.run(evaluate(pairs, use_cache=limit is None))
    valid = [row for row in rows if not row.get("rechazado")]
    print(f"  rechazados por la API (titular en blanco): {len(rows) - len(valid)}")
    check(valid)
    apply_rule(valid)
    compare(valid)
    validate_in_halves(valid)


if __name__ == "__main__":
    main()

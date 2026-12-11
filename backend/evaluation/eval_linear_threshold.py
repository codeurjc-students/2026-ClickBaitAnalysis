"""¿Merece la pena calibrar el umbral del lineal, como el de la incoherencia? (#93)

``linear.predict`` declara clickbait con ``probability >= 0.5``. Al hacer
configurables los umbrales de los detectores (#93) salió la pregunta de si ese
0,5 debía calibrarse con el método de #92 (``eval_incoherence``): elegir el
corte en unos datos y comprobarlo en otros. Este guion responde a la pregunta
previa, **¿mover el corte cambia algo?**, recorriendo la curva en los dos
dominios.

LO QUE NO SE VE LEYENDO EL CÓDIGO

Un titular en el que el léxico no encuentra ninguna pista tiene el vector vacío:
``w·x = 0`` y la probabilidad es ``sigmoid(intercept)``, LA MISMA para todos.
El umbral no puede separar esos titulares entre sí: si queda por debajo de ese
valor los marca todos, y si queda por encima, ninguno. Sólo reordena los que
tienen alguna pista. Por eso el guion cuenta cuántos titulares salen con el
vector vacío y cuántos clickbait hay entre ellos: es el techo de recall que
ningún umbral levanta, y lo que ataca #75 (ver la ficha).

LOS DATOS

- ``dev`` de Chakraborty (#72), que es el split para afinar umbrales. El
  ``test`` no se toca: está congelado.
- ``validation170630`` de Webis-17, el grande (19.484). Las cifras de Webis de la
  ficha salieron del pequeño (``train170331``, #76), así que no coinciden con
  éstas.

Los pesos son los de ``linear_clickbait.json``: si #75 o #78 reentrenan el
modelo, la curva se vuelve a sacar.

Ejecutar:  python -m backend.evaluation.eval_linear_threshold
"""

import math

# El lineal que midió #93, congelado desde #78 en `linear_cues`. El umbral del
# lineal nuevo se mira con `eval_retraining --umbral`.
from backend.evaluation import linear_cues as linear
from backend.evaluation.eval_external import load_external
from backend.evaluation.splits import load_split

THRESHOLDS = (0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70, 0.80)
SPLIT_WEBIS = "validation170630"


def probability_without_cues() -> float:
    """La probabilidad que da el modelo a un titular con el vector vacío."""
    return 1 / (1 + math.exp(-linear.weights()["intercept"]))


def curve(name: str, pairs: list[tuple[str, int]]) -> None:
    """Precisión, recall y F1 del lineal en cada umbral, con el techo de recall
    que deja el vector vacío."""
    p_empty = probability_without_cues()
    probabilities = [
        linear.predict(headline).data["probability"] for headline, _ in pairs
    ]
    labels = [label for _, label in pairs]
    positives = sum(labels)

    empties = [abs(probability - p_empty) < 1e-12 for probability in probabilities]
    empty_clickbait = sum(
        1 for empty, label in zip(empties, labels, strict=True) if empty and label
    )

    print(
        f"\n== {name}: {len(pairs)} titulares, {positives} clickbait "
        f"({positives / len(pairs):.1%})"
    )
    print(
        f"   vector vacío: {sum(empties)} ({sum(empties) / len(pairs):.1%}); "
        f"clickbait entre ellos: {empty_clickbait} -> techo de recall "
        f"{1 - empty_clickbait / positives:.1%}"
    )
    print("   umbral  precisión  recall  F1     marcados")
    for threshold in THRESHOLDS:
        flags = [probability >= threshold for probability in probabilities]
        hits = sum(
            1 for flagged, label in zip(flags, labels, strict=True) if flagged and label
        )
        precision = hits / sum(flags) if any(flags) else 0.0
        recall = hits / positives
        f1 = (
            2 * precision * recall / (precision + recall) if precision + recall else 0.0
        )
        print(
            f"   {threshold:.2f}    {precision:.3f}      {recall:.3f}   {f1:.3f}  "
            f"{sum(flags) / len(pairs):.1%}"
        )


if __name__ == "__main__":
    intercept = linear.weights()["intercept"]
    print(
        f"intercepto {intercept:.3f} -> probabilidad con el vector vacío "
        f"{probability_without_cues():.3f}"
    )
    curve("Chakraborty dev", load_split("dev"))
    curve(
        f"Webis-17 {SPLIT_WEBIS}",
        [(headline, label) for headline, label, _ in load_external(SPLIT_WEBIS)],
    )

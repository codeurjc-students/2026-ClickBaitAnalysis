"""Extracto vendorizable del Webis-Clickbait-17 completo (issue #121).

El corpus se distribuye como un zip de **937 MB** que no entra en el repositorio:
la mayor parte son imágenes de los tuits, que no usamos. Este módulo saca de ahí
lo que sí sirve y lo parte en dos por una razón de tamaño:

- **Titulares** (1,1 MB) → ``data/external/``, versionado. Es lo que consumen las
  cuatro señales de ``forma``.
- **Cuerpos de artículo** (29 MB) → ``var/``, gitignorado y regenerable. Sólo
  hacen falta para calibrar el umbral de ``engano``, y 29 MB en git no se
  justifican por eso.

QUÉ SE GUARDA, Y POR QUÉ CADA COSA

- ``id`` — el extracto anterior (#76) no lo guardaba, así que comparar los dos
  splits obligó a cruzarlos por texto normalizado. Con el id los cruces son
  exactos.
- ``truthJudgments`` — los CINCO juicios individuales, no sólo su media. Es lo
  que permite medir el acuerdo entre anotadores y, con él, el techo de la tarea
  (ver ``eval_ambiguity``). Sin esto, un F1 de 0,63 no se puede interpretar.
- ``targetTitle`` va al fichero de cuerpos y **no** al de titulares, a propósito:
  es el titular del artículo, distinto del tuit el 75 % de las veces, y la
  anotación humana se hizo sobre el TUIT. Usarlo con esa etiqueta sería etiquetar
  mal, y tenerlo lejos del fichero que consumen las señales evita la tentación.

Se descartan las instancias con ``postText`` vacío (54 de 19.538): un titular
vacío no es un caso difícil, es un caso inexistente, y contarlo como fallo de las
señales falsearía sus métricas a la baja.

    python -m backend.evaluation.webis_extract var/webis/clickbait17-train-170630.zip
"""

import gzip
import json
import sys
import zipfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]

HEADLINES_DESTINATION = (
    _ROOT / "data" / "external" / "webis17_validation170630.jsonl.gz"
)
BODIES_DESTINATION = (
    _ROOT / "var" / "webis" / "webis17_validation170630_cuerpos.jsonl.gz"
)

# El zip se llama «train-170630» pero la carpeta de dentro dice «validation»: es
# la nomenclatura del Clickbait Challenge, donde el 170331 es el split de
# entrenamiento y éste el de validación. Son DISJUNTOS (medido: 1 titular en
# común de 2.380), así que no es una versión mayor del que ya teníamos, es el
# otro trozo. Confundirlos llevaría a evaluar un modelo sobre su entrenamiento.
FOLDER = "clickbait17-validation-170630"


def extract(zip_path: Path) -> dict:
    """Escribe los dos ficheros y devuelve el recuento."""
    z = zipfile.ZipFile(zip_path)

    with z.open(f"{FOLDER}/truth.jsonl") as f:
        truth = {}
        for line in f:
            record = json.loads(line)
            truth[record["id"]] = record

    HEADLINES_DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    BODIES_DESTINATION.parent.mkdir(parents=True, exist_ok=True)

    written = empties = unlabeled = 0
    with (
        z.open(f"{FOLDER}/instances.jsonl") as f,
        gzip.open(HEADLINES_DESTINATION, "wt", encoding="utf-8") as ft,
        gzip.open(BODIES_DESTINATION, "wt", encoding="utf-8") as fc,
    ):
        for line in f:
            record = json.loads(line)
            label = truth.get(record["id"])
            if label is None:
                unlabeled += 1
                continue

            headline = " ".join(record["postText"]).strip()
            if not headline:
                empties += 1
                continue

            ft.write(
                json.dumps(
                    {
                        "id": record["id"],
                        "headline": headline,
                        "label": 1 if label["truthClass"] == "clickbait" else 0,
                        "truthMean": label["truthMean"],
                        "truthJudgments": label["truthJudgments"],
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            fc.write(
                json.dumps(
                    {
                        "id": record["id"],
                        "targetTitle": record.get("targetTitle", ""),
                        "paragraphs": record.get("targetParagraphs", []),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            written += 1

    return {"escritos": written, "vacios": empties, "sin_etiqueta": unlabeled}


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__.strip().splitlines()[-1].strip())
        raise SystemExit(1)

    source = Path(sys.argv[1])
    if not source.exists():
        print(f"no encuentro {source}")
        print("Descárgalo de https://zenodo.org/records/5530410 (CC BY 4.0)")
        raise SystemExit(1)

    result = extract(source)
    print(f"{result['escritos']} instancias escritas")
    if result["vacios"]:
        print(f"  {result['vacios']} descartadas por tener postText vacío")
    if result["sin_etiqueta"]:
        print(f"  {result['sin_etiqueta']} descartadas por no tener etiqueta")
    for destination in (HEADLINES_DESTINATION, BODIES_DESTINATION):
        print(f"  {destination.stat().st_size / 1e6:8.2f} MB  {destination}")

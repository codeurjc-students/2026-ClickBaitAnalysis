"""Extracto vendorizable de TA1C, el corpus de clickbait en español (issue #229).

TA1C («Te Ahorré Un Click», IberLEF 2025) son 3.500 tuits de 18 medios de 12
países hispanohablantes, cada uno etiquetado por tres personas (κ de Fleiss
0,825; manda la mayoría), con el artículo enlazado. Se distribuye como un
tarball de 6,4 MB (`TA1C_dataset_complete.tar.gz`, en
https://github.com/gmordecki/TA1C, rama `master`) con tres CSV, uno por parte
del reparto del propio corpus. Este módulo lo parte como el de Webis-17 (#121):

- **Teasers, etiquetas y reparto** → ``data/external/``, versionado. Es lo que
  consumen las señales que sólo miran el titular.
- **Artículos** (titular, subtítulo y cuerpo) → ``var/``, gitignorado y
  regenerable. Sólo hacen falta para la incoherencia, como en Webis-17.

QUÉ SE GUARDA, Y POR QUÉ

- ``headline`` es el **Teaser Text**: el titular, el texto del tuit o los dos,
  según el criterio del corpus, que es lo que leyó quien anotó. Es el texto
  CRUDO, no el «preprocesado» que el corpus sugiere (emojis y menciones
  sustituidos por palabras), porque producción recibe titulares crudos y la
  normalización es cosa de cada señal (``linear.features`` ya quita menciones y
  enlaces).
- ``parte`` es el reparto del propio corpus (``train`` 2.100, ``validation`` 700,
  ``test`` 700), no uno nuevo: así las cifras se pueden comparar con las
  publicadas, que se midieron en su ``test``.
- ``anotaciones`` son las tres etiquetas individuales, como los
  ``truthJudgments`` de Webis-17: sin ellas no se puede medir el acuerdo.
- El titular del artículo va al fichero de cuerpos y **no** al de teasers, por
  lo mismo que en Webis-17: la anotación se hizo sobre el teaser.

    python -m backend.evaluation.ta1c_extract /tmp/ta1c/TA1C_dataset_complete.tar.gz
"""

import csv
import gzip
import io
import json
import sys
import tarfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]

TEASERS_DESTINATION = _ROOT / "data" / "external" / "ta1c.jsonl.gz"
BODIES_DESTINATION = _ROOT / "var" / "ta1c" / "ta1c_cuerpos.jsonl.gz"

PARTS = ("train", "validation", "test")
# Las dos únicas etiquetas del corpus; otra cosa es un fichero que no es éste.
LABELS = {"Clickbait": 1, "No": 0}


def _rows(tarball: tarfile.TarFile, part: str) -> list[dict[str, str]]:
    """Las filas del CSV de una parte, leídas sin descomprimir a disco."""
    file = tarball.extractfile(f"TA1C_dataset_{part}_complete.csv")
    if file is None:
        raise SystemExit(f"el tarball no trae el CSV de {part}")
    text = io.TextIOWrapper(file, encoding="utf-8", newline="")
    return list(csv.DictReader(text))


def extract(tarball_path: Path) -> dict[str, int]:
    """Escribe los dos ficheros y devuelve cuántas filas hay de cada parte."""
    # Hay cuerpos de artículo de más de 128 KB, el límite por defecto del módulo.
    csv.field_size_limit(10**8)
    TEASERS_DESTINATION.parent.mkdir(parents=True, exist_ok=True)
    BODIES_DESTINATION.parent.mkdir(parents=True, exist_ok=True)

    tally = {}
    with (
        tarfile.open(tarball_path) as tarball,
        gzip.open(TEASERS_DESTINATION, "wt", encoding="utf-8") as teasers,
        gzip.open(BODIES_DESTINATION, "wt", encoding="utf-8") as bodies,
    ):
        for part in PARTS:
            rows = _rows(tarball, part)
            for row in rows:
                labels = [
                    row["Tag Value"],
                    row["First Annotator Tag"],
                    row["Second Annotator Tag"],
                    row["Third Annotator Tag"],
                ]
                unknown = set(labels) - set(LABELS)
                if unknown:
                    raise SystemExit(
                        f"etiqueta desconocida {unknown} en el tuit {row['Tweet ID']}"
                    )
                teasers.write(
                    json.dumps(
                        {
                            "id": row["Tweet ID"],
                            "parte": part,
                            "medio": row["Media Name"],
                            "pais": row["Media Origin"],
                            "headline": row["Teaser Text"].strip(),
                            "label": LABELS[row["Tag Value"]],
                            "anotaciones": [LABELS[label] for label in labels[1:]],
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
                bodies.write(
                    json.dumps(
                        {
                            "id": row["Tweet ID"],
                            "titulo": row["Article Title"],
                            "subtitulo": row["Article Subtitle"],
                            "cuerpo": row["Article Cleaned Text"],
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
            tally[part] = len(rows)
    return tally


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__.strip().splitlines()[-1].strip())
        raise SystemExit(1)

    source = Path(sys.argv[1])
    if not source.exists():
        print(f"no encuentro {source}")
        print(
            "Descárgalo de https://github.com/gmordecki/TA1C "
            "(TA1C_dataset_complete.tar.gz, rama master)"
        )
        raise SystemExit(1)

    for part, rows in extract(source).items():
        print(f"{part}: {rows}")
    for destination in (TEASERS_DESTINATION, BODIES_DESTINATION):
        print(f"  {destination.stat().st_size / 1e6:8.2f} MB  {destination}")

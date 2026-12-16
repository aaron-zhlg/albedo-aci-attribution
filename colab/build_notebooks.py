"""Rebuild the two Colab notebooks from the Python files, which are the source of truth.

The repository is private, so each notebook carries its scripts inside it and needs no clone.
Run after every change to a script:  python colab/build_notebooks.py
"""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def cell(kind, text, hidden=False):
    c = {"cell_type": kind, "metadata": {"cellView": "form"} if hidden else {}, "source": text.strip("\n").splitlines(True)}
    if kind == "code":
        c |= {"execution_count": None, "outputs": []}
    return c


def embed(path):
    return cell("code", f"%%writefile {path.name}\n{path.read_text()}")


def write(name, cells):
    nb = {"cells": cells, "metadata": {"colab": {"provenance": []}, "language_info": {"name": "python"},
                                       "kernelspec": {"name": "python3", "display_name": "Python 3"}},
          "nbformat": 4, "nbformat_minor": 0}
    for i, c in enumerate(nb["cells"]):
        c["metadata"]["id"] = f"cell{i}"
    (HERE / name).write_text(json.dumps(nb, indent=1, ensure_ascii=False) + "\n")
    print("wrote", name)


MOUNT = """
from google.colab import drive
drive.mount("/content/drive")
DATA_DIR = "/content/drive/MyDrive/albedo-aci"  # @param {type:"string"}
"""

write("1_download_data.ipynb", [
    cell("markdown", """
# 1. Download the data to Google Drive

Before the first run, open **Secrets** (key icon on the left), add these three and switch on *Notebook access* for each:
`EARTHDATA_USERNAME`, `EARTHDATA_PASSWORD`, `CDSAPI_KEY`.

Then choose **Runtime → Run all**. No GPU is needed.

**If the session stops, choose Run all again.** Finished files on Drive are skipped, so only the piece that was running is repeated.
"""),
    cell("code", MOUNT + """
TOPIC = "china"  # @param ["china", "aci", "all"]
# china: topic 3, start here.   aci: topic 4, several TB of raw downloads.
"""),
    cell("code", """
%pip install -q earthaccess cdsapi pyhdf netCDF4 h5netcdf zarr gcsfs

import os
from google.colab import userdata
for name in ("EARTHDATA_USERNAME", "EARTHDATA_PASSWORD", "CDSAPI_KEY"):
    os.environ[name] = userdata.get(name).strip()
"""),
    embed(HERE / "download_data.py"),
    cell("markdown", "Progress so far:"),
    cell("code", """
!python download_data.py --data-dir "$DATA_DIR" --topic $TOPIC --status
"""),
    cell("markdown", "Download. A second pass retries anything that failed in the first."),
    cell("code", """
!python -u download_data.py --data-dir "$DATA_DIR" --topic $TOPIC || python -u download_data.py --data-dir "$DATA_DIR" --topic $TOPIC
"""),
    cell("code", """
!python download_data.py --data-dir "$DATA_DIR" --topic $TOPIC --status
drive.flush_and_unmount()  # wait until everything has reached Drive
"""),
])

write("2_run_experiments.ipynb", [
    cell("markdown", """
# 2. Run the experiments

Reads the data that notebook 1 stored on Drive. Choose **Runtime → Run all**.
Tables and figures are saved to `albedo-aci/results/` on Drive and shown below.
"""),
    cell("code", MOUNT),
    cell("code", "%pip install -q netCDF4 h5netcdf statsmodels"),
    embed(HERE / "albedo_data.py"),
    cell("markdown", "## Topic 3: China's SO₂ cuts and downwind clouds"),
    embed(ROOT / "china-clean-air-clouds" / "run_china.py"),
    cell("code", """
!python run_china.py --data-dir "$DATA_DIR"
"""),
    cell("code", """
from pathlib import Path
from IPython.display import Image, display
for f in sorted(Path(DATA_DIR, "results/china").glob("*.png")):
    display(Image(str(f)))
"""),
    cell("markdown", "## Topic 4: which part of ACI sets the albedo response?"),
    embed(ROOT / "aci-decomposition" / "run_aci.py"),
    cell("code", """
!python run_aci.py --data-dir "$DATA_DIR"
"""),
    cell("code", """
for f in sorted(Path(DATA_DIR, "results/aci").glob("*.png")):
    display(Image(str(f)))
"""),
])

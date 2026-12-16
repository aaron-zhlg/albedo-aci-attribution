# Albedo decline and recent warming: aerosol vs cloud vs ACI attribution

Research project on why Earth's planetary albedo has been falling and how much of the
resulting increase in absorbed sunlight comes from aerosol–radiation interactions (ARI),
aerosol–cloud interactions (ACI), and cloud changes driven by warming, circulation or
internal variability.

**Core question:** can these contributions be separated with observations — or can one of
them (in particular ACI from recent emission cuts) be shown to dominate?

## How to start

Everything runs on Google: the code on **Colab**, the data on **Google Drive**. Nothing is stored on your computer.

You need a Google account with free Drive space, and two free data accounts.

**1. Create the data accounts** (once)

- **NASA Earthdata:** register at https://urs.earthdata.nasa.gov. Under *Applications → Authorized Apps*, approve **LAADS Web**, **NASA GESDISC DATA ARCHIVE** and **ASDC**.
- **Copernicus CDS:** register at https://cds.climate.copernicus.eu and copy the API key from your profile page. Accept the licences at the bottom of the *Download* tab of these datasets:
  [ERA5 monthly, single levels](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels-monthly-means?tab=download),
  [ERA5 monthly, pressure levels](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-pressure-levels-monthly-means?tab=download),
  [CLARA-A3 clouds](https://cds.climate.copernicus.eu/datasets/satellite-cloud-properties?tab=download), and for topic 4 also
  [ERA5 daily, single levels](https://cds.climate.copernicus.eu/datasets/derived-era5-single-levels-daily-statistics?tab=download) and
  [ERA5 daily, pressure levels](https://cds.climate.copernicus.eu/datasets/derived-era5-pressure-levels-daily-statistics?tab=download).

**2. Open the download notebook**

Go to https://colab.research.google.com → *GitHub* tab → tick *Include private repos* and sign in → choose this repository → `colab/1_download_data.ipynb`.
If that does not work, download the file from GitHub and use Colab's *Upload* tab instead.

**3. Add your passwords to Colab** (once)

Click the key icon (*Secrets*) on the left. Add these names with your values, and switch on *Notebook access* for each:

```
EARTHDATA_USERNAME
EARTHDATA_PASSWORD
CDSAPI_KEY
```

**4. Run it**

Choose *Runtime → Run all* and allow access to Drive. `TOPIC` starts as `china`, the smaller topic.

**If Colab disconnects, choose *Run all* again.** Finished files are skipped; only the piece that was running is repeated. The table at the top shows how much is left.

**5. Run the experiments**

When the download is complete, open `colab/2_run_experiments.ipynb` the same way and choose *Run all*. Tables and figures appear in the notebook and are saved in `My Drive/albedo-aci/results/`.

### What to expect

| | Topic 3 (`china`) | Topic 4 (`aci`) |
| --- | --- | --- |
| Downloaded from NASA and Copernicus | about 160 GB | about 2.6 TB |
| Read from a public ERA5 copy on Google Cloud | about 700 GB | about 1 TB |
| Kept on Drive | a few GB | a few tens of GB |

- These are estimates. Raw files are deleted as soon as they are reduced, so they never reach Drive.
- Expect several Colab sessions for topic 3 and many for topic 4. Speed on Colab has not been measured yet.
- Free Colab sessions last at most 12 hours. Colab Pro+ allows up to 24 hours and keeps running with the browser closed.
- ERA5 for 2023 and 2024 and all CLARA data come from the Copernicus queue, where a request can wait from minutes to hours. The other datasets download at the same time, and a new session keeps your place in the queue.

## Topics

| Folder | Question | Proposal |
| --- | --- | --- |
| [`china-clean-air-clouds/`](china-clean-air-clouds/) | Topic 3: did China's SO₂ rise and fall leave a fingerprint on NW Pacific clouds? | [doc](https://claude.ai/artifact/E6Q8dDAVfjaFwty1NUsCeS) |
| [`aci-decomposition/`](aci-decomposition/) | Topic 4: which part of ACI (Twomey, cloud water or cover) sets the albedo response? | [doc](https://claude.ai/artifact/QMCKtt1zFbY3uVimQuoB4c) |

## Status

| Stage | Status |
| --- | --- |
| Literature review | Done: [`literature/review.md`](literature/review.md) |
| Choice of topics | Done: two selected from [`proposals.md`](proposals.md) |
| Download script | Tried on real files for every dataset, with values checked, except ERA5 for 2023–2024, whose request is still in the Copernicus queue. Resuming after a forced stop was tested. Not yet run on Colab |
| Experiment scripts | Written; recover the known answers on synthetic data. **No scientific results yet** |

## Layout

```
colab/
  1_download_data.ipynb     start here: downloads the data to Drive
  2_run_experiments.ipynb   runs both experiments on the data in Drive
  download_data.py          the download script (resumable)
  albedo_data.py            reads the stored data; statistics shared by both topics
  build_notebooks.py        rebuilds the notebooks after a script changes
china-clean-air-clouds/     topic 3: run_china.py
aci-decomposition/          topic 4: run_aci.py
proposals.md       candidate research topics (for expert review)
literature/
  review.md        literature review (English), with references table
  figures/         figures used in the review
  papers/          PDFs of the reviewed papers (private copies; do not redistribute)
  fulltext/        plain-text extracts of papers/, for grep and agent search
  notes/           working notes (initial Chinese reading list)
scripts/
  extract_text.py  regenerates literature/fulltext from literature/papers (needs pypdf)
```

Live, commentable version of the review: https://claude.ai/artifact/AjVFJ3p3SyWifTf64VFHnf

## Notes

- The repo is private because `literature/papers/` holds publisher PDFs, some of which
  (e.g. the Science author copy) may not be redistributed.
- Missing PDF: Manshausen et al. 2022, *Nature* (paywalled).

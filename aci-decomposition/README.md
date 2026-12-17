# Topic 4: which part of ACI sets the albedo response?

When aerosol falls, clouds form fewer, larger droplets. That dims them directly (the Twomey effect), and they may then also lose water or cover (the adjustments). This study measures the three terms in three natural experiments and tests whether they agree.

- Proposal, with expert feedback: https://claude.ai/artifact/QMCKtt1zFbY3uVimQuoB4c
- How to start: [main README](../README.md#how-to-start), with `TOPIC = "aci"`

## What `run_aci.py` tests

| Experiment | Method | Output |
| --- | --- | --- |
| A. Global droplet decline | Regional trends in droplet number, cloud water and cloud fraction since 2002, with meteorology held fixed: do water and cover change more where droplet number changes more? | `A_box_trends.csv`, `A_trends.png` |
| B. Shipping sulfur cap, 2020 | SE Atlantic shipping lane minus the ocean on both sides, before and after January 2020 | `B_lane_minus_sides.csv`, `shipping_lane.png` |
| C. China's emission cuts | Response of NW Pacific clouds to East Asian SO₂ emissions, 1980–2022 | `C_annual.csv` |

The two cloud responses (change in water and in cover per change in droplet number) are then converted into the Twomey, cloud-water and cloud-cover parts of the albedo change: `cloud_responses.csv`, `albedo_terms.csv`, `albedo_terms.png`.

Results are written to `My Drive/albedo-aci/results/aci/`. An experiment whose data is not downloaded yet is skipped, so C can run as soon as the topic 3 data is there.

## Data

| Dataset | Use | Period |
| --- | --- | --- |
| MODIS Aqua daily (MYD08_D3) | Cloud water, cover, optical thickness and droplet size (A) | 2002–2024 |
| ERA5 daily | Meteorology (A). Public copy on Google Cloud to 2022, Copernicus CDS from 2023 | 2002–2024 |
| CERES daily (SSF1deg, Aqua) | Reflected sunlight (A) | 2002–2024 |
| MODIS Aqua pixel data (MYD06_L2) | Clouds around the shipping lane (B) | 2017–2023 |
| OMI NO₂ | Locates the shipping lane (B) | 2004–2024 |
| CLARA-A3, ERA5 monthly, CEDS, PDO index | Experiment C | 1980–2024 |

The published droplet-number record (Gryspeerdt et al. 2022, to 2020) is optional: run the download script with `--only modis_nd`. No script uses it yet; it is meant for checking the droplet number computed here.

## Before trusting the numbers

- **Check the shipping lane.** `LANE` in `run_aci.py` is an approximate straight line. Compare it with the NO₂ track in `shipping_lane.png` and adjust it if they do not match.
- **Orbit drift.** Aqua's overpass time drifts after about 2022, which can create false trends in A. Repeat the analysis without the last years.
- **Droplet number** is computed from optical thickness and droplet size of single-layer liquid clouds, assuming adiabatic clouds. In A it is computed from 1° daily means, which is less exact than from pixels.
- **ERA5 daily changes source in 2023,** from a 1° copy to the 0.25° original averaged to 1°. Humidity is converted to the same definition. The queue for these 24 months is slow: in a test, one month took more than a day. A and B can be run on the data that is there.
- The albedo terms use one mean cloud state for all regions, so compare the shares of the terms rather than the absolute W m⁻².

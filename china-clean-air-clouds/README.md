# Topic 3: China's SO₂ cuts and downwind cloud darkening

Did China's SO₂ emissions leave a fingerprint on clouds over the NW Pacific? Emissions rose until about 2006, then fell in two steps (about 2006 and 2013), while the climate warmed throughout. A cloud signal that reverses with emissions cannot come from steady warming alone.

- Proposal, with expert feedback: https://claude.ai/artifact/E6Q8dDAVfjaFwty1NUsCeS
- How to start: [main README](../README.md#how-to-start), with `TOPIC = "china"`

## What `run_china.py` tests

| Test | Method | Output |
| --- | --- | --- |
| Reversal (main test) | Annual regression of cloud properties on SO₂ emissions, global ocean warming and the PDO, 1980–2022, with and without meteorology | `emission_effect.csv`, `emission_effect.png` |
| Phases | Trends in the growth, first-decline and steep-decline phases, for six assumed peak years | `phase_trends.csv`, `time_series.png` |
| Distance | The same regression near the coast, further out and in the remote Pacific | `emission_effect.csv` |
| Season | Winter–spring, when outflow is strong, against summer | `emission_effect.csv` |
| India | Emissions there kept rising: is the response per Tg SO₂ similar? | `emission_effect.csv` |
| Satellite cross-check | CLARA-A3 against MODIS, 2003–2020 | `clara_vs_modis.csv` |

Results are written to `My Drive/albedo-aci/results/china/`.

## Data

| Dataset | Use | Period |
| --- | --- | --- |
| CLARA-A3 (AVHRR) | Cloud properties, the only record that covers the growth phase | 1980–2024 |
| ERA5 monthly | Sea surface temperature and meteorology. Public copy on Google Cloud to 2022, Copernicus CDS from 2023 | 1980–2024 |
| CEDS | SO₂ and NOx emissions by country | to 2022 |
| PDO index (NOAA) | Pacific decadal variability | to 2024 |
| MODIS Aqua monthly | Satellite cross-check | 2002–2024 |
| MERRA-2 monthly, CERES EBAF | Sulfate, aerosol optical depth and reflected sunlight; regional means are stored in `monthly_box_means.csv` | 1980 / 2000–2024 |

Optional datasets that no script uses yet can be added by running the download script with `--only modis_terra_monthly,omi_so2,omi_no2,modis_nd`.

## Limits to keep in mind

- The CEDS inventory ends in 2022, so the regressions do too.
- NOAA satellites were replaced every few years and their orbits drifted, which can create false jumps before 2000. The MODIS cross-check covers only the later years.
- The emission index covers China, Korea, Japan and Taiwan. Southeast Asia and shipping are not included.
- The climate-model comparison in the proposal is not implemented.

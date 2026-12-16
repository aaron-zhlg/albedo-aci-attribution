"""Read the data that download_data.py stored, plus the statistics both topics share."""
from pathlib import Path

import numpy as np
import pandas as pd
import statsmodels.api as sm
import xarray as xr

CCF = ["sst", "eis", "r700", "w700", "wind"]  # cloud-controlling factors
EAST_ASIA = ["chn", "kor", "prk", "jpn", "twn", "hkg"]
SOUTH_ASIA = ["ind", "pak", "bgd", "lka"]


def files(data_dir, name, start=None, end=None):
    """Stored files of a dataset, optionally limited to years start..end."""
    found = sorted(Path(data_dir, name).glob(f"{name}_*.nc"))
    years = [f.stem.rsplit("_", 1)[1][:4] for f in found]
    keep = [f for f, y in zip(found, years)
            if not y.isdigit() or ((start is None or int(y) >= start) and (end is None or int(y) <= end))]
    if not keep:
        raise FileNotFoundError(f"no '{name}' data in {data_dir}; run download_data.py --only {name}")
    return keep


def load(data_dir, name, variables=None, start=None, end=None):
    """Load a monthly dataset into memory."""
    parts = []
    for f in files(data_dir, name, start, end):
        with xr.open_dataset(f) as d:
            parts.append((d[variables] if variables else d).load())
    d = xr.concat(parts, "time") if len(parts) > 1 else parts[0]
    return d.sel(time=slice(str(start) if start else None, str(end) if end else None))


def emissions(data_dir, countries, species="SO2"):
    """Annual emissions in Tg, summed over countries (CEDS, to 2022)."""
    d = pd.read_csv(Path(data_dir, "ceds", "ceds_all.csv"))
    d = d[(d.source == "country_total") & (d.em == species) & d.country.isin(countries)]
    return d.groupby("year").kt.sum() / 1e3


def pdo(data_dir):
    d = pd.read_csv(Path(data_dir, "pdo", "pdo_all.csv"), parse_dates=["time"])
    return d.set_index("time").pdo


def add_factors(e):
    """Add estimated inversion strength (Wood & Bretherton 2006) and wind speed to ERA5 fields."""
    t2, td, t7, ps = e.t2m, e.d2m, e.t700, e.sp / 100
    lts = t7 * (1000 / 700) ** 0.286 - t2 * (1000 / ps) ** 0.286
    t85 = (t2 + t7) / 2
    qs = 0.622 * 6.112 * np.exp(17.67 * (t85 - 273.15) / (t85 - 29.65)) / 850
    gamma = 9.81 / 1004 * (1 - (1 + 2.5e6 * qs / (287 * t85)) / (1 + 2.5e6**2 * qs / (1004 * 461 * t85**2)))
    z700 = 287 * t85 / 9.81 * np.log(ps / 700)
    e["eis"] = lts - gamma * (z700 - 125 * (t2 - td))
    e["wind"] = np.hypot(e.u10, e.v10)
    return e


def box_mean(d, west, east, south, north, ocean):
    """Area-weighted ocean mean over a box; west > east means the box crosses the date line."""
    lon = (d.lon >= west) & (d.lon <= east) if west <= east else (d.lon >= west) | (d.lon <= east)
    region = ocean & lon & (d.lat >= south) & (d.lat <= north)
    return d.where(region).weighted(np.cos(np.deg2rad(d.lat))).mean(["lat", "lon"])


def annual(s, months=None, min_months=None):
    """Annual (or seasonal) means; December counts towards the next year in a season that has it."""
    s = s.dropna()
    year = s.index.year
    if months:
        keep = s.index.month.isin(months)
        year = np.where((s.index.month == 12) & (1 in months), year + 1, year)
        s, year = s[keep], year[keep]
    g = s.groupby(year)
    return g.mean()[g.count() >= (min_months or (len(months) if months else 10))]


def ols(y, x, lags=2):
    """Regression with autocorrelation-robust (Newey-West) errors on the shared, complete rows."""
    d = pd.concat([y.rename("y"), pd.DataFrame(x)], axis=1).dropna()
    if len(d) < len(d.columns) + 5:
        return None
    return sm.OLS(d.y, sm.add_constant(d.drop(columns="y"))).fit(
        cov_type="HAC", cov_kwds={"maxlags": lags, "use_correction": True}, use_t=True)


def coefficient(fit, name):
    lo, hi = fit.conf_int().loc[name]
    return {"estimate": fit.params[name], "low": lo, "high": hi, "p": fit.pvalues[name], "n": int(fit.nobs)}

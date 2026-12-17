"""Topic 4: which part of aerosol-cloud interaction sets the albedo response?

    python run_aci.py --data-dir /content/drive/MyDrive/albedo-aci

Three natural experiments each give a change in droplet number Nd caused by emissions, and the change
in liquid water path L and liquid cloud fraction f that came with it:
  A global   regional trends 2003-2024: do L and f fall more where Nd falls more?
  B shipping SE Atlantic shipping lane minus its surroundings, 2017-2019 against 2020-2023
  C China    response of Nd, L and f to East Asian SO2 emissions, 1980-2022
The responses dlnL/dlnNd and df/dlnNd are then turned into the three albedo terms:
  Twomey  f Ac(1-Ac)/3          cloud water  f 5/6 Ac(1-Ac) dlnL/dlnNd          cover  (Ac-As) df/dlnNd

Writes tables and figures to DATA_DIR/results/aci. Experiments whose data is missing are skipped.
"""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import xarray as xr

import albedo_data as ad

BOX = 10                          # degrees, size of the regions in test A
NW_PACIFIC = (122, 145, 25, 45)
# Test B: the lane is approximated by a straight line through these two (lon, lat) points.
# Check it against shipping_lane.png, which shows the satellite NO2 track.
LANE = ((7.7, -20.0), (0.4, -10.0))
LANE_HALF_WIDTH, SIDE = 1.0, (2.5, 5.5)   # degrees of longitude from the lane centre
RNG = np.random.default_rng(0)


def droplet_number(cot, re):
    """Adiabatic droplet number in cm-3; cot and re (micron) limited to reliable retrievals."""
    ok = (cot > 4) & (re > 4)
    return (1.37e-5 * np.sqrt(cot) * (re * 1e-6) ** -2.5 * 1e-6).where(ok)


# ---------------------------------------------------------------- test A

def monthly_boxes(data_dir, out):
    """One pass over the daily files: monthly means on 10-degree ocean boxes. Cached per month."""
    cache = out / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    era = {f.stem[-6:]: f for f in ad.files(data_dir, "era5_daily")}
    ceres = {f.stem[-6:]: f for f in Path(data_dir, "ceres_daily").glob("*.nc")}
    sea = True
    for f in (min(era.values()), max(era.values())):  # the two ERA5 sources differ at some coasts
        with xr.open_dataset(f) as e:
            sea = sea & np.isfinite(e.sst.sel(lat=slice(-60, 60))).any("time").load()
    parts = []
    for f in ad.files(data_dir, "modis_daily"):
        month = f.stem[-6:]
        done = cache / f"boxes_{month}.nc"
        if not done.exists():
            if month not in era:
                continue
            with xr.open_dataset(f) as m, xr.open_dataset(era[month]) as e:
                region = dict(lat=slice(-60, 60))
                m, e = m.sel(region).load(), ad.add_factors(e.sel(region).load())
            ocean = np.isfinite(e.sst).any("time") & sea
            warm = (m.ctt > 268) & ocean          # liquid-topped scenes
            d = xr.Dataset({"ln_nd": np.log(droplet_number(m.cot_1l, m.re_1l)), "ln_lwp": np.log(m.lwp_1l.where(m.lwp_1l > 0))})
            d = d.where(warm & np.isfinite(d.ln_nd))
            d["cf_liq"], d["cf"] = m.cf_liq.where(ocean), m.cf.where(ocean)
            for c in ad.CCF:
                d[c] = e[c].where(ocean)
            if month in ceres:
                with xr.open_dataset(ceres[month]) as r:
                    r = r.sel(region).load()
                for v in ("sw_all", "sw_clr", "insol"):
                    d[v] = r[v].where(ocean)
            weight = np.cos(np.deg2rad(d.lat))
            blocks = dict(lat=BOX, lon=BOX)
            # mean over all valid cell-days of the box
            total = (d.sum("time") * weight).coarsen(blocks).sum()
            norm = (np.isfinite(d).sum("time") * weight).coarsen(blocks).sum()
            n_ocean = ocean.coarsen(blocks).mean()
            box = (total / norm).where((n_ocean > 0.5) & (norm > 0))
            box = box.expand_dims(time=[pd.Timestamp(f"{month[:4]}-{month[4:]}-01")])
            tmp = done.with_suffix(".part")
            box.to_netcdf(tmp)
            tmp.rename(done)
        with xr.open_dataset(done) as b:
            parts.append(b.load())
    return xr.concat(parts, "time").sortby("time")


def trends_without_meteorology(d, variables):
    """Trend per decade of each variable in each box after removing the part explained by the CCFs.

    The sensitivity to the CCFs is fitted on detrended anomalies, so the emission-driven trend cannot
    leak into it; the fitted part, including its trend, is then subtracted.
    """
    t = ((d.time.dt.year - 2013) + (d.time.dt.month - 6.5) / 12).values / 10
    month = d.time.dt.month.values
    season = np.stack([month == m for m in range(1, 13)], 1).astype(float)
    base = np.column_stack([season, t])
    rows = []
    for i in range(d.sizes["lat"]):
        for j in range(d.sizes["lon"]):
            box = d.isel(lat=i, lon=j)
            x = np.stack([box[c].values for c in ad.CCF], 1)
            row = {"lat": float(box.lat), "lon": float(box.lon)}
            for v in variables:
                y = box[v].values
                ok = np.isfinite(y) & np.isfinite(x).all(1)
                if ok.sum() < 60 or len(np.unique(month[ok])) < 8:
                    break
                b = base[ok][:, base[ok].any(0)]
                joint = np.linalg.lstsq(np.column_stack([b, x[ok] - x[ok].mean(0)]), y[ok], rcond=None)[0]
                row[v] = joint[b.shape[1] - 1]  # trend with CCFs held fixed
                row[f"{v}_raw"] = np.linalg.lstsq(b, y[ok], rcond=None)[0][-1]
            else:
                rows.append(row)
    return pd.DataFrame(rows)


def test_global(data_dir, out):
    d = monthly_boxes(data_dir, out)
    years = len(np.unique(d.time.dt.year))
    if years < 8:
        raise FileNotFoundError(f"test A needs at least 8 years of daily data; found {years}")
    t = trends_without_meteorology(d, ["ln_nd", "ln_lwp", "cf_liq"])
    if len(t) < 20:
        raise FileNotFoundError("test A needs at least 5 years of complete months in most regions")
    t.to_csv(out / "A_box_trends.csv", index=False)
    weight = np.cos(np.deg2rad(t.lat)).values

    def responses(s, w):
        return [np.polyfit(s.ln_nd, s[v], 1, w=np.sqrt(w))[0] for v in ("ln_lwp", "cf_liq")]

    # neighbouring boxes are not independent: resample 30-degree blocks
    block = (t.lat // 30).astype(int) * 100 + (t.lon // 30).astype(int)
    groups = [np.flatnonzero(block == b) for b in block.unique()]
    draws = []
    for _ in range(2000):
        k = np.concatenate([groups[g] for g in RNG.integers(0, len(groups), len(groups))])
        draws.append([*responses(t.iloc[k], weight[k]), np.average(t.ln_nd.values[k], weights=weight[k])])
    north = t.lat > 0
    fig, axes = plt.subplots(1, 2, figsize=(10, 4), constrained_layout=True)
    for ax, v, name in zip(axes, ("ln_lwp", "cf_liq"), ("ln L", "liquid cloud fraction")):
        for sel, color, label in ((north, "#c0392b", "north"), (~north, "#2c7fb8", "south")):
            ax.scatter(t.ln_nd[sel], t[v][sel], s=14, color=color, label=label)
        ax.axline((t.ln_nd.mean(), t[v].mean()), slope=np.polyfit(t.ln_nd, t[v], 1)[0], color="black", lw=1)
        ax.set(xlabel="trend in ln Nd per decade", ylabel=f"trend in {name} per decade")
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].legend(frameon=False)
    fig.savefig(out / "A_trends.png", dpi=150)
    point = [*responses(t, weight), np.average(t.ln_nd, weights=weight)]
    return summary("A global", point, draws, "change per decade"), d


# ---------------------------------------------------------------- test B

def lane_distance(lat, lon):
    (x0, y0), (x1, y1) = LANE
    centre = x0 + (lat - y0) * (x1 - x0) / (y1 - y0)
    return lon - centre


def test_shipping(data_dir, out):
    monthly = []
    for f in ad.files(data_dir, "shipping_l2"):
        with xr.open_dataset(f) as d:
            monthly.append(d.sum("time").expand_dims(time=[pd.Timestamp(d.time.values[0]).to_period("M").to_timestamp()]).load())
    d = xr.concat(monthly, "time")
    distance = abs(lane_distance(d.lat, d.lon))
    band = (d.lat > -20) & (d.lat < -5)
    lane = band & (distance < LANE_HALF_WIDTH)
    side = band & (distance > SIDE[0]) & (distance < SIDE[1])

    def contrast(top, bottom, use_log):
        # ratios by latitude row first, so that lane and sides are compared at the same latitude
        values = [(d[top].where(r).sum("lon") / d[bottom].where(r).sum("lon")) for r in (lane, side)]
        values = [np.log(v.where(v > 0)) if use_log else v for v in values]
        return (values[0] - values[1]).mean("lat").to_series()

    s = pd.DataFrame({"ln_nd": contrast("sum_nd", "n_nd", True), "ln_lwp": contrast("sum_lwp", "n_liquid", True),
                      "cf_liq": contrast("n_liquid", "n_pixel", False)}).dropna()
    s.to_csv(out / "B_lane_minus_sides.csv")
    if not ((s.index.year < 2020).any() and (s.index.year >= 2020).any()):
        raise FileNotFoundError("test B needs shipping_l2 data from both before and after January 2020")

    def step(x):
        # compare the same calendar months, so that the season cancels
        g = x.groupby([x.index.year >= 2020, x.index.month]).mean()
        before, after = (g.loc[k] if k in g.index.get_level_values(0) else g.iloc[:0].droplevel(0) for k in (False, True))
        c = (after - before).dropna().mean()
        return c if np.isfinite(c.ln_nd) else None

    change = step(s)
    if change is None:
        raise FileNotFoundError("test B needs the same calendar months before and after 2020")
    draws = []
    # resample three-month blocks within each period
    periods = [s[s.index.year < 2020], s[s.index.year >= 2020]]
    for _ in range(2000):
        parts = []
        for q in periods:
            starts = RNG.integers(0, max(len(q) - 2, 1), int(np.ceil(len(q) / 3)))
            parts.append(q.iloc[np.concatenate([np.arange(a, min(a + 3, len(q))) for a in starts])])
        c = step(pd.concat(parts))
        if c is not None:
            draws.append([c.ln_lwp / c.ln_nd, c.cf_liq / c.ln_nd, c.ln_nd])

    try:
        no2 = ad.load(data_dir, "omi_no2", ["column"], 2005, 2019).column.mean("time").sel(lat=slice(-25, 0), lon=slice(-15, 15))
        fig, ax = plt.subplots(figsize=(6, 5), constrained_layout=True)
        (no2 - no2.rolling(lon=21, center=True, min_periods=5).mean()).plot(ax=ax, cmap="RdBu_r", robust=True,
                                                                         cbar_kwargs={"label": "NO2 minus smoothed NO2"})
        lat = np.array([-20, -5])
        ax.plot(lon_of_lane(lat), lat, color="black", label="lane used in test B")
        ax.legend()
        fig.savefig(out / "shipping_lane.png", dpi=150)
    except FileNotFoundError as e:
        print("no lane check:", e)
    point = [change.ln_lwp / change.ln_nd, change.cf_liq / change.ln_nd, change.ln_nd]
    return summary("B shipping", point, draws, "step in 2020")


def lon_of_lane(lat):
    return -lane_distance(lat, 0.0)


# ---------------------------------------------------------------- test C

def test_china(data_dir, out):
    era5 = ad.load(data_dir, "era5_monthly", ["sst"])
    ocean = np.isfinite(era5.sst).all("time")  # the two ERA5 sources differ at some coasts
    clara = ad.load(data_dir, "clara", ["nd", "lwp", "cf_low"])
    box = ad.box_mean(clara, *NW_PACIFIC, ocean).to_dataframe()
    y = pd.DataFrame({"ln_nd": np.log(ad.annual(box.nd)), "ln_lwp": np.log(ad.annual(box.lwp)),
                      "cf_liq": ad.annual(box.cf_low) / 100})
    warming = ad.annual(ad.box_mean(era5, -180, 180, -60, 60, ocean).sst.to_series())
    so2 = ad.emissions(data_dir, ad.EAST_ASIA)
    d = pd.concat([y, so2.rename("so2"), warming.rename("warming"), ad.annual(ad.pdo(data_dir)).rename("pdo")],
                  axis=1).dropna()
    if len(d) < 20:
        raise FileNotFoundError(f"test C needs at least 20 years of CLARA and ERA5 data; found {len(d)}")
    d.to_csv(out / "C_annual.csv")

    x = np.column_stack([np.ones(len(d)), d[["so2", "warming", "pdo"]]])
    outcome = d[["ln_nd", "ln_lwp", "cf_liq"]].values
    beta = np.linalg.lstsq(x, outcome, rcond=None)[0]
    fitted, resid = x @ beta, outcome - x @ beta
    peak_to_2022 = d.so2.iloc[-1] - d.so2.max()

    def result(b):
        return [b[1, 1] / b[1, 0], b[1, 2] / b[1, 0], b[1, 0] * peak_to_2022]

    draws = []
    for _ in range(2000):  # moving-block bootstrap of the residuals, three-year blocks
        starts = RNG.integers(0, len(d) - 2, len(d) // 3 + 1)
        k = np.concatenate([np.arange(a, a + 3) for a in starts])[:len(d)]
        draws.append(result(np.linalg.lstsq(x, fitted + resid[k], rcond=None)[0]))
    return summary("C China", result(beta), draws, "emission peak to latest year")


# ---------------------------------------------------------------- decomposition

def summary(name, point, draws, meaning):
    return {"test": name, "point": np.array(point), "draws": np.array(draws), "meaning": meaning}


def decompose(tests, boxes, out):
    """Albedo change per unit ln Nd, using mean cloud and albedo values from the data of test A."""
    weight = np.cos(np.deg2rad(boxes.lat)) if boxes is not None else None
    if boxes is not None and "sw_all" in boxes:
        m = {v: float(boxes[v].weighted(weight).mean()) for v in ("cf_liq", "cf", "sw_all", "sw_clr", "insol")}
        clear, scene = m["sw_clr"] / m["insol"], m["sw_all"] / m["insol"]
        cloud, f, insol = (scene - (1 - m["cf"]) * clear) / m["cf"], m["cf_liq"], m["insol"]
        origin = "CERES and MODIS means over ocean, 60S-60N"
    else:
        clear, cloud, f, insol, origin = 0.13, 0.40, 0.30, 360.0, "assumed typical values: CERES daily data is missing"
    print(f"\nAlbedo inputs ({origin}): cloud {cloud:.2f}, clear sky {clear:.2f}, "
          f"liquid cloud fraction {f:.2f}, insolation {insol:.0f} W m-2")

    def terms(r):
        r = np.atleast_2d(r)
        twomey = np.full(len(r), f * cloud * (1 - cloud) / 3)
        return np.stack([twomey, f * 5 / 6 * cloud * (1 - cloud) * r[:, 0], (cloud - clear) * r[:, 1]], 1)

    rows, plot = [], []
    for t in tests:
        point, draws = terms(t["point"])[0], terms(t["draws"])
        low, high = np.percentile(draws, [2.5, 97.5], axis=0)
        for name, value, lo, hi in zip(("Twomey", "cloud water", "cloud cover"), point, low, high):
            rows.append({"test": t["test"], "term": name, "albedo per ln Nd": value, "low": lo, "high": hi,
                         "share of total": value / point.sum()})
        dln = t["point"][2]
        (l0, f0, n0), (l1, f1, n1) = np.percentile(t["draws"], [2.5, 97.5], axis=0)
        plot.append({"test": t["test"], "dlnL/dlnNd": t["point"][0], "dlnL low": l0, "dlnL high": l1,
                     "df/dlnNd": t["point"][1], "df low": f0, "df high": f1, "change in ln Nd": dln,
                     "ln Nd low": n0, "ln Nd high": n1, "change means": t["meaning"],
                     "absorbed sunlight (W m-2)": -insol * point.sum() * dln,
                     "Nd change resolved": bool(n0 * n1 > 0)})
    terms_table, responses = pd.DataFrame(rows), pd.DataFrame(plot)
    terms_table.to_csv(out / "albedo_terms.csv", index=False)
    responses.to_csv(out / "cloud_responses.csv", index=False)

    fig, axes = plt.subplots(1, 3, figsize=(12, 3.5), sharey=True, constrained_layout=True)
    for ax, name in zip(axes, ("Twomey", "cloud water", "cloud cover")):
        s = terms_table[terms_table.term == name].iloc[::-1]
        ax.hlines(s.test, s.low, s.high, color="#333333")
        ax.plot(s["albedo per ln Nd"], s.test, "o", color="#333333")
        ax.axvline(0, color="grey", lw=1)
        ax.set_title(name)
        ax.set_xlabel("albedo change per unit ln Nd")
        ax.spines[["top", "right"]].set_visible(False)
    fig.savefig(out / "albedo_terms.png", dpi=150)
    print("\nCloud responses to droplet number\n")
    print(responses.round(3).T.to_string(header=False))
    print("\nAlbedo terms, 95% interval\n")
    print(terms_table.round(4).to_string(index=False))
    for t in responses[~responses["Nd change resolved"]].test:
        print(f"\nWarning: in test {t} the change in Nd is not distinguishable from zero, "
              "so its responses (ratios to that change) are not meaningful.")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", required=True)
    args = p.parse_args()
    out = Path(args.data_dir, "results", "aci")
    out.mkdir(parents=True, exist_ok=True)
    tests, boxes = [], None
    for run in (test_global, test_shipping, test_china):
        try:
            result = run(args.data_dir, out)
            if run is test_global:
                result, boxes = result
            tests.append(result)
        except FileNotFoundError as e:
            print(f"skipping {run.__name__}: {e}")
    if not tests:
        raise SystemExit("No experiment has enough data yet; run download_data.py first.")
    decompose(tests, boxes, out)
    plt.close("all")
    print(f"\nTables and figures are in {out}")


if __name__ == "__main__":
    main()

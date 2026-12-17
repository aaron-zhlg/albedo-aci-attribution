"""Topic 3: did China's SO2 rise and fall leave a fingerprint on downwind clouds?

    python run_china.py --data-dir /content/drive/MyDrive/albedo-aci

Reads what download_data.py stored. Writes tables (CSV) and figures (PNG) to DATA_DIR/results/china.

Tests, following the proposal:
  1 reversal    cloud = a + b * emissions + c * warming + d * PDO [+ meteorology], annual, 1980-2022
  2 phases      trends in the growth, first-decline and steep-decline phases; other peak years
  3 gradient    is the emission effect weaker further downwind?
  4 season      is it stronger in winter and spring, when outflow is strongest?
  5 India       emissions rose throughout: is the response to emissions the same there?
  6 cross-check CLARA-A3 against MODIS for 2003-2020
"""
import argparse
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

import albedo_data as ad

# west, east, south, north
BOXES = {
    "near (122-145E)": (122, 145, 25, 45),
    "middle (145-170E)": (145, 170, 25, 45),
    "remote (170E-160W)": (170, -160, 25, 45),
    "Arabian Sea": (62, 74, 8, 22),
    "Bay of Bengal": (82, 94, 8, 20),
}
NEAR, MIDDLE, REMOTE = list(BOXES)[:3]
INDIA = list(BOXES)[3:]
# variable -> (label, use logarithm, sign expected when emissions rise)
CLOUD = {"nd": ("droplet number", True, 1), "re": ("droplet radius", True, -1), "cot": ("optical thickness", True, 1),
         "lwp": ("in-cloud liquid water", True, 0), "cf_low": ("low cloud fraction (%)", False, 0)}


def prepare(data_dir):
    """Monthly box means of every variable: {box: DataFrame}. Cached, since Drive is slow."""
    cache = Path(data_dir, "results", "china", "monthly_box_means.csv")
    sources = [f for n in ("era5_monthly", "clara", "merra2", "modis_aqua_monthly", "ceres_ebaf")
               for f in Path(data_dir, n).glob("*.nc")]
    if cache.exists() and cache.stat().st_mtime > max(f.stat().st_mtime for f in sources):
        d = pd.read_csv(cache, parse_dates=["time"]).set_index(["box", "time"])
        return {b: d.loc[b] for b in d.index.levels[0]}
    era5 = ad.add_factors(ad.load(data_dir, "era5_monthly"))
    ocean = np.isfinite(era5.sst).all("time")  # the two ERA5 sources differ at some coasts
    sets = {"": era5[ad.CCF], "clara_": ad.load(data_dir, "clara", list(CLOUD) + ["cf"])}
    for prefix, name, variables in (("merra2_", "merra2", ["SO4CMASS", "SUEXTTAU", "TOTEXTTAU"]),
                                    ("modis_", "modis_aqua_monthly", ["cot", "re", "lwp", "cf", "cf_liq"]),
                                    ("ceres_", "ceres_ebaf", ["toa_sw_all", "toa_cre_sw"])):
        try:
            sets[prefix] = ad.load(data_dir, name, variables)
        except FileNotFoundError as e:
            print("skipping:", e)
    out = {}
    for box, (w, e, s, n) in BOXES.items():
        parts = [ad.box_mean(d, w, e, s, n, ocean).to_dataframe().add_prefix(p) for p, d in sets.items()]
        out[box] = pd.concat(parts, axis=1)
    # global-ocean SST: the warming term, which regional aerosol barely affects
    world = ad.box_mean(era5[["sst"]], -180, 180, -60, 60, ocean).sst.to_series()
    for box in out:
        out[box]["sst_global"] = world
    cache.parent.mkdir(parents=True, exist_ok=True)
    pd.concat(out, names=["box", "time"]).to_csv(cache)
    return out


def yearly(frame, name, use_log, months=None):
    s = ad.annual(frame[name], months)
    return np.log(s) * 100 if use_log else s  # logs in percent


def response(frame, y, emission, pdo, meteorology, months=None):
    """Emission effect on y per Tg SO2, controlling for warming, PDO and optionally meteorology."""
    x = {"emission": emission, "warming": ad.annual(frame.sst_global, months), "pdo": ad.annual(pdo, months)}
    if meteorology:
        x |= {c: ad.annual(frame[c], months) for c in ad.CCF}
    return ad.ols(y, x)


def slope(y, first, last):
    y = y.loc[first:last].dropna()
    fit = ad.ols(y, {"year": pd.Series(y.index, y.index, dtype=float)}, lags=1) if len(y) > 5 else None
    return {k: v * 10 if k in ("estimate", "low", "high") else v
            for k, v in ad.coefficient(fit, "year").items()} if fit else None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", required=True)
    p.add_argument("--peak-year", type=int, default=2006)
    args = p.parse_args()
    out = Path(args.data_dir, "results", "china")
    out.mkdir(parents=True, exist_ok=True)

    data = prepare(args.data_dir)
    pdo = ad.pdo(args.data_dir)
    east, south = (ad.emissions(args.data_dir, c) for c in (ad.EAST_ASIA, ad.SOUTH_ASIA))
    source = {b: south if b in INDIA else east for b in BOXES}

    # tests 1, 3, 5: emission effect by box; test 4: by season in the near box
    rows = []
    for box in BOXES:
        for v, (label, use_log, sign) in CLOUD.items():
            for met in (False, True):
                fit = response(data[box], yearly(data[box], f"clara_{v}", use_log), source[box], pdo, met)
                if fit is not None:
                    rows.append({"box": box, "season": "year", "variable": label, "meteorology controlled": met,
                                 "expected sign": sign, **ad.coefficient(fit, "emission")})
    for season, months in {"winter-spring": [12, 1, 2, 3, 4, 5], "summer": [6, 7, 8]}.items():
        for v, (label, use_log, sign) in CLOUD.items():
            fit = response(data[NEAR], yearly(data[NEAR], f"clara_{v}", use_log, months), east, pdo, False, months)
            if fit is not None:
                rows.append({"box": NEAR, "season": season, "variable": label, "meteorology controlled": False,
                             "expected sign": sign, **ad.coefficient(fit, "emission")})
    effects = pd.DataFrame(rows)
    if effects.empty:
        raise SystemExit("Too few years of ERA5 and CLARA data for the regressions; finish the download first.")
    effects.to_csv(out / "emission_effect.csv", index=False)

    # test 2: phase trends and sensitivity to the assumed peak year
    rows = []
    for peak in range(args.peak_year - 2, args.peak_year + 4):
        for phase, first, last in (("growth", 1980, peak), ("first decline", peak, 2013), ("steep decline", 2013, 2024)):
            for v, (label, use_log, _) in CLOUD.items():
                t = slope(yearly(data[NEAR], f"clara_{v}", use_log), first, last)
                if t:
                    rows.append({"peak year": peak, "phase": phase, "variable": label, **t})
    pd.DataFrame(rows).to_csv(out / "phase_trends.csv", index=False)

    # test 6: do the two satellite records agree where they overlap?
    rows = []
    if "modis_re" in data[NEAR]:
        for box in BOXES:
            for v in ("re", "cot", "lwp"):
                a, b = (yearly(data[box], f"{s}_{v}", True).loc[2003:2020] for s in ("clara", "modis"))
                both = pd.concat([a, b], axis=1).dropna()
                if len(both) > 5:
                    rows.append({"box": box, "variable": CLOUD[v][0], "correlation": both.corr().iloc[0, 1],
                                 "CLARA trend (%/decade)": np.polyfit(both.index, both.iloc[:, 0], 1)[0] * 10,
                                 "MODIS trend (%/decade)": np.polyfit(both.index, both.iloc[:, 1], 1)[0] * 10})
        pd.DataFrame(rows).to_csv(out / "clara_vs_modis.csv", index=False)

    figures(out, data, east, effects, args.peak_year)
    main_test = effects[(effects.season == "year") & ~effects["meteorology controlled"]]
    print("\nEffect per Tg SO2 (percent, or percentage points for cloud fraction), 95% interval\n")
    print(main_test.drop(columns=["season", "meteorology controlled"]).round(3).to_string(index=False))
    print(f"\nTables and figures are in {out}")


def figures(out, data, east, effects, peak):
    fig, axes = plt.subplots(len(CLOUD) + 1, 1, figsize=(8, 13), sharex=True, constrained_layout=True)
    axes[0].plot(east.loc[1980:], color="black")
    axes[0].set_title("East Asian SO2 emissions (Tg per year)", loc="left", fontsize=10)
    for ax, (v, (label, use_log, _)) in zip(axes[1:], CLOUD.items()):
        for box, color in ((NEAR, "#c0392b"), (REMOTE, "#2c7fb8")):
            y = yearly(data[box], f"clara_{v}", use_log)
            ax.plot(y - y.mean(), color=color, label=box)
        ax.set_title(f"{label.capitalize()}, anomaly" + (" (%)" if use_log else ""), loc="left", fontsize=10)
    for ax in axes:
        for year in (peak, 2013):
            ax.axvline(year, color="grey", ls=":", lw=1)
        ax.spines[["top", "right"]].set_visible(False)
    axes[1].legend(frameon=False, fontsize=8)
    fig.savefig(out / "time_series.png", dpi=150)

    main_test = effects[(effects.season == "year") & ~effects["meteorology controlled"]]
    fig, axes = plt.subplots(1, len(CLOUD), figsize=(15, 3.5), sharey=True, constrained_layout=True)
    for ax, (label, _, _) in zip(axes, CLOUD.values()):
        d = main_test[main_test.variable == label].iloc[::-1]
        ax.errorbar(d.estimate, d.box, xerr=[d.estimate - d.low, d.high - d.estimate], fmt="o", color="#333333")
        ax.axvline(0, color="grey", lw=1)
        ax.set_title(label, fontsize=10)
        ax.set_xlabel("change per Tg SO2" + ("" if "(%)" in label else " (%)"), fontsize=9)
        ax.spines[["top", "right"]].set_visible(False)
    fig.savefig(out / "emission_effect.png", dpi=150)
    plt.close("all")


if __name__ == "__main__":
    main()

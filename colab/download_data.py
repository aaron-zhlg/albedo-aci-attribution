"""Download every input dataset, reduce it, and store it on Google Drive. Safe to stop and re-run.

The work is cut into units (one dataset x one year or month). A unit is downloaded to local disk,
reduced to the variables and grid the experiments need, written as one small NetCDF file to
DATA_DIR, and its raw files are deleted. A unit whose output file exists is finished; a re-run
skips it. An interruption therefore costs at most the unit that was running.

    python download_data.py --data-dir /content/drive/MyDrive/albedo-aci --topic china
    python download_data.py --data-dir ... --topic all --status        # progress only
    python download_data.py --data-dir ... --only modis_daily --start 2010-01 --end 2010-03

Credentials come from the environment: EARTHDATA_USERNAME, EARTHDATA_PASSWORD, CDSAPI_KEY.
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import xarray as xr

CDS_URL = "https://cds.climate.copernicus.eu/api"
CEDS_URL = "https://zenodo.org/api/records/12803197/files/CEDS_v_2024_07_08_{}.zip/content"
PDO_URL = "https://www.ncei.noaa.gov/pub/data/cmb/ersst/v5/index/ersst.v5.pdo.dat"
ND_URL = "https://dap.ceda.ac.uk/badc/deposited2022/modis_cdnc_sampling_gridded/data"
ERA5_ZARR = ("gs://weatherbench2/datasets/era5/"
             "1959-2023_01_10-6h-360x181_equiangular_with_poles_conservative.zarr")
ERA5_ZARR_LAST_YEAR = 2022
SHIP_BOX = (-15.0, -25.0, 15.0, 0.0)  # W, S, E, N: SE Atlantic shipping corridor
SHIP_RES = 0.25

LAT = np.arange(-89.5, 90, 1.0)
LON = np.arange(-179.5, 180, 1.0)

# our name -> variable name in the MODIS level-3 files (monthly files add "_Mean")
MODIS_VARS = {
    "cf": "Cloud_Fraction_Day_Mean",
    "ctt": "Cloud_Top_Temperature_Day_Mean",
    "lwp": "Cloud_Water_Path_Liquid_Mean",
    "cot": "Cloud_Optical_Thickness_Liquid_Mean",
    "re": "Cloud_Effective_Radius_Liquid_Mean",
    "lwp_1l": "Cloud_Water_Path_1L_Liquid_Mean",
    "cot_1l": "Cloud_Optical_Thickness_1L_Liquid_Mean",
    "re_1l": "Cloud_Effective_Radius_1L_Liquid_Mean",
    "cf_liq": "Cloud_Retrieval_Fraction_Liquid",
    "aod": "Aerosol_Optical_Depth_Land_Ocean_Mean",
    "sza": "Solar_Zenith_Mean",
}
MERRA2_VARS = ["SO4CMASS", "SO4SMASS", "SUEXTTAU", "TOTEXTTAU", "DUEXTTAU", "SSEXTTAU"]
EBAF_VARS = ["toa_sw_all_mon", "toa_sw_clr_c_mon", "toa_lw_all_mon", "toa_net_all_mon", "solar_mon",
             "toa_cre_sw_mon", "cldarea_total_daynight_mon"]
ERA5_SINGLE = {"sst": "sea_surface_temperature", "t2m": "2m_temperature",
               "sp": "surface_pressure", "u10": "10m_u_component_of_wind", "v10": "10m_v_component_of_wind"}
ERA5_PRESSURE = {"t": "temperature", "r": "relative_humidity", "w": "vertical_velocity"}


class FatalForDataset(Exception):
    """Retrying other units of this dataset is pointless (login, licence)."""


# ---------------------------------------------------------------- grid and file helpers

def overlap(src, dst_edges, period=None):
    """Weights (dst, src): length of overlap between each source cell and each target cell."""
    src = np.asarray(src, float)
    half = np.median(np.abs(np.diff(src))) / 2
    shifts = (0,) if period is None else (-period, 0, period)
    w = np.zeros((len(dst_edges) - 1, len(src)))
    for s in shifts:
        lo, hi = src - half + s, src + half + s
        if period is None:
            lo, hi = np.clip(lo, -90, 90), np.clip(hi, -90, 90)
        w += np.clip(np.minimum(hi, dst_edges[1:, None]) - np.maximum(lo, dst_edges[:-1, None]), 0, None)
    return w


def to_1deg(a, lat, lon, min_valid=0.5):
    """Average (..., lat, lon) onto the 1-degree grid, ignoring NaN; NaN where too little is valid."""
    a = np.asarray(a, np.float64)
    wy, wx = overlap(lat, np.arange(-90, 91.0)), overlap(lon, np.arange(-180, 181.0), 360)
    ok = np.isfinite(a)
    total = np.einsum("yi,...ij,xj->...yx", wy, np.where(ok, a, 0), wx, optimize=True)
    weight = np.einsum("yi,...ij,xj->...yx", wy, ok.astype(float), wx, optimize=True)
    full = wy.sum(1)[:, None] * wx.sum(1)[None, :]
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(weight >= min_valid * full, total / weight, np.nan).astype("f4")


def grid_dataset(fields, times):
    """Stack a list of {name: 2-D array} into a Dataset on the 1-degree grid."""
    names = list(fields[0])
    return xr.Dataset({n: (("time", "lat", "lon"), np.stack([f[n] for f in fields]).astype("f4")) for n in names},
                      coords={"time": pd.DatetimeIndex(times), "lat": LAT, "lon": LON}).sortby("time")


def publish(src: Path, dest: Path):
    """Copy to Drive under a temporary name, check the size, then rename."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    shutil.copyfile(src, tmp)
    if tmp.stat().st_size != src.stat().st_size:
        raise OSError(f"incomplete copy to {dest}")
    os.replace(tmp, dest)


def save(ds: xr.Dataset, dest: Path, work: Path):
    local = work / dest.name
    enc = {v: {"zlib": True, "complevel": 4, "shuffle": True} for v in ds.data_vars if ds[v].ndim > 1}
    ds.to_netcdf(local, encoding=enc)
    publish(local, dest)


# ---------------------------------------------------------------- downloading

_local = threading.local()
_auth = None


def earthdata_session():
    global _auth
    import earthaccess
    if _auth is None:
        if not (os.environ.get("EARTHDATA_USERNAME") and os.environ.get("EARTHDATA_PASSWORD")):
            raise FatalForDataset("EARTHDATA_USERNAME / EARTHDATA_PASSWORD are not set")
        _auth = earthaccess.login(strategy="environment")
        if not _auth.authenticated:
            _auth = None
            raise FatalForDataset("Earthdata login failed: check username and password")
    if not hasattr(_local, "session"):
        _local.session = earthaccess.get_requests_https_session()
    return _local.session


def fetch(url, dest: Path, earthdata=False, tries=6):
    """Download one file, continuing where a dropped connection left off.

    It gives up after several tries in a row without progress, and never leaves a partial file
    under its final name.
    """
    part = dest.with_name(dest.name + ".part")
    part.unlink(missing_ok=True)
    failures = 0
    while True:
        have = part.stat().st_size if part.exists() else 0
        try:
            session = earthdata_session() if earthdata else requests
            # identity: sizes and offsets must refer to the stored bytes
            headers = {"Accept-Encoding": "identity"} | ({"Range": f"bytes={have}-"} if have else {})
            with session.get(url, stream=True, timeout=(30, 180), headers=headers) as r:
                if r.status_code in (401, 403):
                    raise FatalForDataset(f"access refused ({r.status_code}) for {url}")
                if r.status_code == 416:  # the server does not accept this offset: start over
                    part.unlink()
                r.raise_for_status()
                if earthdata and "text/html" in r.headers.get("Content-Type", ""):
                    raise FatalForDataset(f"got a login page instead of data for {url}; "
                                          "authorise the application in your Earthdata profile")
                resumed = r.status_code == 206
                size = int(r.headers.get("Content-Length") or 0) + (have if resumed else 0)
                with open(part, "ab" if resumed else "wb") as f:
                    for block in r.iter_content(1 << 20):
                        f.write(block)
                if r.headers.get("Content-Length") and size != part.stat().st_size:
                    raise OSError("truncated download")
            part.rename(dest)
            return dest
        except (requests.RequestException, OSError) as e:
            now = part.stat().st_size if part.exists() else 0
            failures = 0 if now > have else failures + 1
            if failures == tries:
                part.unlink(missing_ok=True)
                raise
            print(f"    connection lost for {dest.name} at {now / 1e6:.0f} MB: {type(e).__name__}", flush=True)
            time.sleep(5 * 2 ** failures)


def fetch_and_reduce(urls, reduce, work: Path, threads, earthdata=True):
    """Download in parallel and reduce one by one, deleting each raw file; returns results in order."""
    results, window = [], threads * 2
    with ThreadPoolExecutor(threads) as pool:
        pending = []
        urls = iter(urls)

        def top_up():
            while len(pending) < window:
                url = next(urls, None)
                if url is None:
                    return
                pending.append(pool.submit(fetch, url, work / url.rsplit("/", 1)[-1], earthdata))

        top_up()
        try:
            while pending:
                path = pending.pop(0).result()
                try:
                    results.append(reduce(path))
                except Exception as e:
                    raise RuntimeError(f"cannot read {path.name}: {e}") from e
                path.unlink()
                top_up()
        except BaseException:
            for p in pending:
                p.cancel()
            raise
    return results


def granule_time(name):
    """Date (and swath time) encoded in a NASA file name."""
    if m := re.search(r"\.A(\d{4})(\d{3})(?:\.(\d{4}))?\.", name):
        t = pd.Timestamp(int(m[1]), 1, 1) + pd.Timedelta(days=int(m[2]) - 1)
        return t + pd.Timedelta(hours=int(m[3][:2]), minutes=int(m[3][2:])) if m[3] else t
    if m := re.search(r"_(\d{4})m(\d{2})(\d{2})_", name):
        return pd.Timestamp(int(m[1]), int(m[2]), int(m[3]))
    if m := re.search(r"\.(\d{4})(\d{2})(?:\.nc4|\.hdf|$)", name):
        return pd.Timestamp(int(m[1]), int(m[2]), 1)
    raise ValueError(f"no date in {name}")


def nasa_urls(short_name, version, start, end, **query):
    """{time: url} of the files dated in [start, end]; the newest processing wins for a repeated date."""
    import earthaccess
    for attempt in range(4):
        try:
            granules = earthaccess.search_data(short_name=short_name, version=version, count=-1,
                                               temporal=(str(start.date()), str(end.date())), **query)
            break
        except Exception:
            if attempt == 3:
                raise
            time.sleep(10 * (attempt + 1))
    found = {}
    for url in sorted(g.data_links()[0] for g in granules if g.data_links()):
        t = granule_time(url.rsplit("/", 1)[-1])
        if start <= t < end + pd.Timedelta(days=1):
            found[t] = url
    return dict(sorted(found.items()))


# ---------------------------------------------------------------- readers for raw files

def hdf4(path):
    from pyhdf.SD import SD, SDC
    return SD(str(path), SDC.READ)


def sds(f, name, index=None):
    """Read one HDF4 variable as float with fill values, scale and offset applied."""
    s = f.select(name)
    a = s.attributes()
    raw = s[:] if index is None else s[index]
    out = raw.astype("f8")
    out[raw == a.get("_FillValue", np.nan)] = np.nan
    out[np.abs(out) > 1e30] = np.nan
    s.endaccess()
    return (out - a.get("add_offset", 0.0)) * a.get("scale_factor", 1.0)


def read_modis_l3(path, suffix=""):
    f = hdf4(path)
    out = {}
    for name, var in MODIS_VARS.items():
        if suffix and name == "cf_liq":
            var += "_FMean"  # the monthly files name it this way
        else:
            var += suffix
        out[name] = sds(f, var)[::-1].astype("f4")  # north-first -> south-first
    f.end()
    return out


def read_ceres_day(path):
    f = hdf4(path)
    lat = f.select("latitude")[:]
    out = {}
    for name, var in {"sw_all": "all_toa_sw", "sw_clr": "clr_toa_sw", "insol": "toa_sw_insol"}.items():
        a = sds(f, var).astype("f4")
        out[name] = a[:, ::-1] if lat[0] > lat[-1] else a
    f.end()
    return out


def read_omi(path):
    import h5py
    with h5py.File(path, "r") as h:
        grid = h["HDFEOS/GRIDS"]
        fields = grid[list(grid)[0]]["Data Fields"]
        no2 = "ColumnAmountNO2TropCloudScreened" in fields
        d = fields["ColumnAmountNO2TropCloudScreened" if no2 else "ColumnAmountSO2"]
        a = d[:].astype("f8")
        a[a < -1e29] = np.nan
        if not no2:  # keep clear, high-sun scenes; large negative values are retrieval noise
            for var, limit in (("CloudRadianceFraction", 0.3), ("SolarZenithAngle", 65)):
                c = fields[var][:]
                a[(c > limit) | (c < -1e29)] = np.nan
    return a


def read_swath(path):
    """Bin the pixels of one MYD06_L2 swath onto the shipping-box grid; returns sums and counts."""
    west, south, east, north = SHIP_BOX
    ny, nx = round((north - south) / SHIP_RES), round((east - west) / SHIP_RES)
    f = hdf4(path)
    lat5, lon5, sza5 = sds(f, "Latitude"), sds(f, "Longitude"), sds(f, "Solar_Zenith")
    cot = sds(f, "Cloud_Optical_Thickness")
    ny1, nx1 = cot.shape
    # each 5-km geolocation cell covers 5 x 5 one-km pixels; edge pixels take the last cell
    i = np.minimum(np.arange(ny1) // 5, lat5.shape[0] - 1)[:, None]
    j = np.minimum(np.arange(nx1) // 5, lat5.shape[1] - 1)[None, :]
    lat, lon, sza = lat5[i, j], lon5[i, j], sza5[i, j]
    inside = (lat >= south) & (lat < north) & (lon >= west) & (lon < east) & (sza < 65)
    if not inside.any():
        f.end()
        return None
    cell = (((lat[inside] - south) / SHIP_RES).astype(int) * nx + ((lon[inside] - west) / SHIP_RES).astype(int))
    mask = f.select("Cloud_Mask_1km")[:][..., 0][inside].astype(np.uint8)
    determined, cloudy = (mask & 1) == 1, ((mask >> 1) & 3) <= 1  # confident or probably cloudy
    phase = f.select("Cloud_Phase_Optical_Properties")[:][inside]
    layers = f.select("Cloud_Multi_Layer_Flag")[:][inside]
    cot, re_, lwp = cot[inside], sds(f, "Cloud_Effective_Radius")[inside], sds(f, "Cloud_Water_Path")[inside]
    f.end()
    liquid = (phase == 2) & (layers <= 1) & np.isfinite(cot) & np.isfinite(re_) & np.isfinite(lwp)
    sampled = liquid & (cot > 4) & (re_ > 4)  # usual limits for a reliable droplet number
    nd = np.where(sampled, 1.37e-5 * np.sqrt(np.maximum(cot, 0)) * (np.maximum(re_, 1) * 1e-6) ** -2.5 * 1e-6, 0)
    n = ny * nx

    def count(sel, weight=None):
        return np.bincount(cell[sel], None if weight is None else weight[sel], n).reshape(ny, nx)

    return {"n_pixel": count(determined), "n_cloud": count(determined & cloudy), "n_liquid": count(liquid),
            "n_nd": count(sampled), "sum_cot": count(liquid, cot), "sum_re": count(liquid, re_),
            "sum_lwp": count(liquid, lwp), "sum_nd": count(sampled, nd)}


# ---------------------------------------------------------------- one function per dataset

def make_ceds(period, work, args):
    frames = []
    for kind in ("aggregate", "supplementary_bunkers"):
        z = fetch(CEDS_URL.format(kind), work / f"{kind}.zip")
        with zipfile.ZipFile(z) as archive:
            for name in archive.namelist():
                base = name.rsplit("/", 1)[-1]
                if not re.match(r"(S\.)?(SO2|NOx)_.*\.csv$", base):
                    continue
                if kind == "aggregate" and not re.match(r"(SO2|NOx)_CEDS_emissions_by_country_v", base):
                    continue
                d = pd.read_csv(archive.open(name)).rename(columns={"iso": "country"})
                years = [c for c in d if re.fullmatch(r"X\d{4}", c)]
                ids = [c for c in ("em", "country", "sector", "fuel") if c in d]
                d = d.melt(id_vars=ids, value_vars=years, var_name="year", value_name="kt")
                d["year"] = d["year"].str[1:].astype(int)
                d["source"] = "country_total" if kind == "aggregate" else "bunkers"
                frames.append(d[d.year >= 1950])
    return pd.concat(frames, ignore_index=True)


def make_pdo(period, work, args):
    text = fetch(PDO_URL, work / "pdo.dat").read_text().splitlines()
    rows = [line.split() for line in text if re.match(r"\s*\d{4}\s", line)]
    return pd.DataFrame([{"time": f"{r[0]}-{m:02d}-01", "pdo": float(v)} for r in rows
                         for m, v in enumerate(r[1:], 1) if abs(float(v)) < 90])


def make_ebaf(period, work, args):
    import earthaccess
    links = sorted(g.data_links()[0] for g in
                   earthaccess.search_data(short_name="CERES_EBAF", version="Edition4.2.1", count=-1))
    path = fetch(links[-1], work / "ebaf.nc", earthdata=True)
    with xr.open_dataset(path) as d:
        d = d[[v for v in EBAF_VARS if v in d]].load()
    lon = ((d.lon + 180) % 360) - 180
    d = d.assign_coords(lon=lon, time=d.time.dt.floor("D") - pd.to_timedelta(d.time.dt.day - 1, "D")).sortby("lon")
    return d.rename({v: v.removesuffix("_mon") for v in d.data_vars})


def cds_call(method, path, **kw):
    """One call to the CDS API, retried on network and server errors."""
    if not os.environ.get("CDSAPI_KEY"):
        raise FatalForDataset("CDSAPI_KEY is not set")
    for attempt in range(6):
        try:
            r = requests.request(method, f"{os.environ.get('CDSAPI_URL') or CDS_URL}/retrieve/v1/{path}",
                                 headers={"PRIVATE-TOKEN": os.environ["CDSAPI_KEY"]}, timeout=120, **kw)
            if r.status_code < 500 and r.status_code != 429:
                return r
            error = f"server error {r.status_code}"
        except requests.RequestException as e:
            error = type(e).__name__
        time.sleep(10 * 2 ** attempt)
    raise OSError(f"CDS not reachable: {error}")


def cds_submit(dataset, request):
    r = cds_call("POST", f"processes/{dataset}/execution", json={"inputs": request})
    if r.status_code in (401, 403):
        raise FatalForDataset(f"{dataset}: {r.text[:500]}")
    r.raise_for_status()
    return r.json()["jobID"]


def cds_retrieve(dataset, request, work: Path, data_dir: Path):
    """Run one CDS request and return the NetCDF files it produced.

    The job number is kept on Drive, so a new session keeps the place in the queue.
    """
    key = hashlib.sha1(json.dumps([dataset, request], sort_keys=True).encode()).hexdigest()[:16]
    note = data_dir / "cds_jobs" / key
    note.parent.mkdir(parents=True, exist_ok=True)
    job = note.read_text().strip() if note.exists() else ""
    rejected, began, told = 0, time.time(), 0
    while True:
        if not job:
            job = cds_submit(dataset, request)
            note.write_text(job)
        r = cds_call("GET", f"jobs/{job}")
        state = r.json().get("status") if r.ok else "expired"
        if state == "successful":
            r = cds_call("GET", f"jobs/{job}/results")
            if r.ok:
                break
            state = "expired"
        if state in ("accepted", "running"):
            if time.time() - began > told + 900:
                told = time.time() - began
                print(f"    {dataset}: {state}, waiting for {told / 60:.0f} min", flush=True)
            time.sleep(20)
            continue
        reason = "" if state == "expired" else cds_call("GET", f"jobs/{job}/results").json().get("traceback", "")
        note.unlink(missing_ok=True)
        job = ""
        if state == "failed":
            raise RuntimeError(f"CDS could not process the request: {reason[-300:]}")
        rejected += 1  # rejected because the server's queue is full, or the result has expired
        if rejected > 20:
            raise RuntimeError(f"CDS job {state} {rejected} times: {reason[-200:]}")
        if state != "expired":
            print(f"    {dataset}: {state}, trying again in 5 min ({reason.strip()[:90]})", flush=True)
            time.sleep(300)
    target = fetch(r.json()["asset"]["value"]["href"], work / "cds.download")
    note.unlink(missing_ok=True)
    folder = Path(tempfile.mkdtemp(dir=work))
    if zipfile.is_zipfile(target):
        with zipfile.ZipFile(target) as z:
            z.extractall(folder)
        target.unlink()
    else:
        target.rename(folder / "data.nc")
    return sorted(folder.rglob("*.nc"))


def check_complete(ds):
    """Refuse to store a reanalysis file in which a variable is missing or empty."""
    need_vars = [*ERA5_SINGLE, "d2m", *(f"{k}700" for k in ERA5_PRESSURE)]
    bad = [v for v in need_vars if v not in ds or not np.isfinite(ds[v]).any("time").any()]
    if bad:
        raise ValueError(f"variables missing or empty: {bad}")
    return ds


def standard_era5(paths):
    """Open CDS ERA5 files and return 1-degree fields with short names (t700, r700, ...)."""
    out = {}
    for p in paths:
        with xr.open_dataset(p) as d:
            d = d.rename({a: b for a, b in (("valid_time", "time"), ("latitude", "lat"), ("longitude", "lon"),
                                            ("pressure_level", "level")) if a in d.dims})
            lat, lon = d.lat.values, d.lon.values
            for v in d.data_vars:
                if v not in ("sst", "t2m", "sp", "u10", "v10", "t", "r", "w", "q"):
                    continue
                a = d[v]
                if "level" in a.dims:
                    for lev in a.level.values:
                        out[f"{v}{int(lev)}"] = (a.time.values, to_1deg(a.sel(level=lev).transpose("time", "lat", "lon"), lat, lon))
                else:
                    out[v] = (a.time.values, to_1deg(a.transpose("time", "lat", "lon"), lat, lon))
    return xr.merge([xr.Dataset({k: (("time", "lat", "lon"), a)}, {"time": t, "lat": LAT, "lon": LON})
                     for k, (t, a) in out.items()])


def humidity_over_water(r, t):
    """Convert ERA5 relative humidity to the definition used in the public copy.

    The CDS gives it relative to ice below -23 C and to a mix of ice and water up to 0 C; the public
    copy always uses water. Without this, high latitudes jump by up to 27 points in 2023.
    """
    water = np.exp(17.502 * (t - 273.16) / (t - 32.19))
    ice = np.exp(22.587 * (t - 273.16) / (t + 0.7))
    part = ((t - 250.16) / 23).clip(0, 1) ** 2
    return (r * (part * water + (1 - part) * ice) / water).astype("f4")


def add_dewpoint(ds):
    """2 m dewpoint (K) over the ocean, taking the 1000 hPa specific humidity as that of surface air.

    The public ERA5 copy has no valid 2 m dewpoint. Both sources use this derivation, which avoids
    a jump where one takes over from the other.
    """
    q = ds.q1000.clip(1e-6)
    e = q * ds.sp / 100 / (0.622 + 0.378 * q)  # vapour pressure, hPa
    x = np.log(e / 6.112)
    ds["d2m"] = np.minimum(243.5 * x / (17.67 - x) + 273.15, ds.t2m).astype("f4")
    return check_complete(ds.drop_vars("q1000"))


def era5_public(year, month):
    """Daily means of one month from the public copy on Google Cloud: no queue, no account."""
    z = xr.open_zarr(ERA5_ZARR, storage_options={"token": "anon"}, chunks=None).sel(time=f"{year}-{month:02d}")
    jobs = {k: z[v] for k, v in ERA5_SINGLE.items()}
    jobs |= {f"{k}700": z[v].sel(level=700) for k, v in ERA5_PRESSURE.items()}
    jobs["q1000"] = z["specific_humidity"].sel(level=1000)

    def load(item):
        name, a = item
        a = a.transpose("time", "latitude", "longitude").load().resample(time="1D").mean(skipna=False)
        return name, a.time.values, to_1deg(a.values, a.latitude.values, a.longitude.values)

    with ThreadPoolExecutor(5) as pool:
        parts = list(pool.map(load, jobs.items()))
    ds = xr.Dataset({n: (("time", "lat", "lon"), a) for n, _, a in parts},
                    {"time": parts[0][1], "lat": LAT, "lon": LON})
    if float(ds.r700.max()) < 5:  # stored as a fraction there, percent on the CDS
        ds["r700"] = ds.r700 * 100
    return ds


def era5_cds(products, request, work, args):
    files = cds_retrieve(products[0], {**request, "variable": list(ERA5_SINGLE.values())}, work, args.data_dir)
    for variables, level in ((list(ERA5_PRESSURE.values()), "700"), (["specific_humidity"], "1000")):
        files += cds_retrieve(products[1], {**request, "variable": variables, "pressure_level": [level]}, work, args.data_dir)
    ds = standard_era5(files)
    ds["r700"] = humidity_over_water(ds.r700, ds.t700)
    return add_dewpoint(ds)


def make_era5_monthly(period, work, args):
    year = period.start.year
    if year <= ERA5_ZARR_LAST_YEAR:
        months = []
        for m in range(1, 13):
            d = era5_public(year, m).mean("time", skipna=False)
            months.append(d.expand_dims(time=[pd.Timestamp(year, m, 1)]))
        return add_dewpoint(xr.concat(months, "time").astype("f4"))
    request = dict(product_type=["monthly_averaged_reanalysis"], year=[str(year)],
                   month=[f"{m:02d}" for m in range(1, 13)], time=["00:00"], data_format="netcdf",
                   download_format="unarchived")
    return era5_cds(("reanalysis-era5-single-levels-monthly-means", "reanalysis-era5-pressure-levels-monthly-means"),
                    request, work, args)


def make_era5_daily(period, work, args):
    year, month = period.start.year, period.start.month
    if year <= ERA5_ZARR_LAST_YEAR:
        return add_dewpoint(era5_public(year, month))
    request = dict(product_type="reanalysis", year=str(year), month=[f"{month:02d}"],
                   day=[f"{d:02d}" for d in range(1, period.days + 1)], daily_statistic="daily_mean",
                   time_zone="utc+00:00", frequency="6_hourly")
    return era5_cds(("derived-era5-single-levels-daily-statistics", "derived-era5-pressure-levels-daily-statistics"),
                    request, work, args)


def make_clara(period, work, args):
    year = period.start.year
    kind = "thematic" if year <= 2020 else "interim"
    files = cds_retrieve("satellite-cloud-properties", dict(
        product_family="clara_a3", origin="eumetsat",
        variable=["cloud_fraction", "cloud_physical_properties_of_the_liquid_phase"],
        climate_data_record_type=f"{kind}_climate_data_record", time_aggregation="monthly_mean",
        year=[str(year)], month=[f"{m:02d}" for m in range(1, 13)], day=["01"]), work, args.data_dir)
    # native units -> %, g m-2, 1, micron, cm-3
    wanted = {"cfc": ("cf", 1), "cfc_day": ("cf_day", 1), "cfc_low": ("cf_low", 1), "lwp": ("lwp", 1e3),
              "lwp_allsky": ("lwp_allsky", 1e3), "cot_liq": ("cot", 1), "cre_liq": ("re", 1e6),
              "cdnc_liq": ("nd", 1e-6)}
    parts = {}
    for p in files:
        stamp = re.search(r"mm(\d{4})(\d{2})01", p.name)
        t = pd.Timestamp(int(stamp[1]), int(stamp[2]), 1)
        with xr.open_dataset(p) as d:
            for v, (name, scale) in wanted.items():
                if v in d:
                    a = d[v].isel(time=0).transpose("lat", "lon").values * scale
                    parts.setdefault(t, {})[name] = to_1deg(a, d.lat.values, d.lon.values, 0.25)
    empty = np.full((180, 360), np.nan, "f4")
    times = sorted(parts)
    return grid_dataset([{n: parts[t].get(n, empty) for n, _ in wanted.values()} for t in times], times)


def make_merra2(period, work, args):
    urls = nasa_urls("M2TMNXAER", "5.12.4", period.start, period.end)

    def read(path):
        with xr.open_dataset(path) as d:
            return {v: to_1deg(d[v].isel(time=0).values, d.lat.values, d.lon.values) for v in MERRA2_VARS}

    return need(urls, period, "month") and grid_dataset(fetch_and_reduce(urls.values(), read, work, args.threads), list(urls))


def make_modis_monthly(short_name):
    def make(period, work, args):
        urls = nasa_urls(short_name, "6.1", period.start, period.end)
        need(urls, period, "month")
        return grid_dataset(fetch_and_reduce(urls.values(), lambda p: read_modis_l3(p, "_Mean"), work,
                                             min(args.threads, 4)), list(urls))
    return make


def make_modis_daily(period, work, args):
    urls = nasa_urls("MYD08_D3", "6.1", period.start, period.end)
    need(urls, period, "day")
    return grid_dataset(fetch_and_reduce(urls.values(), read_modis_l3, work, args.threads), list(urls))


def make_modis_nd(period, work, args):
    year = period.start.year
    r = requests.get(f"{ND_URL}/{year}/", timeout=120)
    r.raise_for_status()
    names = sorted(set(re.findall(r"modis_nd\.\d{4}\.\d{3}\.A\.v1\.nc", r.text)))
    files = {}
    for n in names:
        t = pd.Timestamp(year, 1, 1) + pd.Timedelta(days=int(n.split(".")[2]) - 1)
        if period.start <= t <= period.end:
            files[t] = f"{ND_URL}/{year}/{n}"
    need(files, period, "day")

    def read(path):
        # The latitudes in these files are labelled south to north, but the data run north to south:
        # only when flipped do they match MODIS and CLARA. One variable also has unparsable time units.
        with xr.open_dataset(path, decode_times=False) as d:
            return {a: d[b].isel(time=0).transpose("lat", "lon").values[::-1].astype("f4")
                    for a, b in (("nd", "Nd_G18"), ("n", "Num_G18"), ("nd_all", "Nd_all"), ("n_all", "Num_all"))}

    return grid_dataset(fetch_and_reduce(files.values(), read, work, args.threads, earthdata=False), list(files))


def make_omi(short_name):
    def make(period, work, args):
        urls = nasa_urls(short_name, "003", period.start, period.end)
        need(urls, period, "day")
        total, count = {}, {}

        def read(path):
            a, m = read_omi(path), granule_time(path.name).month
            ok = np.isfinite(a)
            total[m] = total.get(m, 0) + np.where(ok, a, 0)
            count[m] = count.get(m, 0) + ok

        fetch_and_reduce(urls.values(), read, work, args.threads)
        months = sorted(total)
        with np.errstate(invalid="ignore", divide="ignore"):
            mean = np.stack([np.where(count[m] > 0, total[m] / count[m], np.nan) for m in months])
        step = 0.25
        return xr.Dataset({"column": (("time", "lat", "lon"), mean.astype("f4")),
                           "days": (("time", "lat", "lon"), np.stack([count[m] for m in months]).astype("i2"))},
                          {"time": [pd.Timestamp(period.start.year, m, 1) for m in months],
                           "lat": np.arange(-90 + step / 2, 90, step), "lon": np.arange(-180 + step / 2, 180, step)})
    return make


def make_ceres_daily(period, work, args):
    urls = nasa_urls("CER_SSF1deg-Day_Aqua-MODIS", "Edition4A", period.start, period.end)
    need(urls, period, "month")
    data = fetch_and_reduce(list(urls.values()), read_ceres_day, work, 1)[0]
    days = pd.date_range(period.start, period.end)
    return xr.Dataset({n: (("time", "lat", "lon"), a[:len(days)]) for n, a in data.items()},
                      {"time": days, "lat": LAT, "lon": LON})


def make_shipping(period, work, args):
    urls = nasa_urls("MYD06_L2", "6.1", period.start, period.end, bounding_box=SHIP_BOX, day_night_flag="day")
    need(urls, period, "day")
    by_day = {}

    def read(path):
        part = read_swath(path)
        if part:
            day = granule_time(path.name).normalize()
            if day in by_day:
                for k, v in part.items():
                    by_day[day][k] = by_day[day][k] + v
            else:
                by_day[day] = part

    fetch_and_reduce(urls.values(), read, work, args.threads)
    days = sorted(by_day)
    west, south, east, north = SHIP_BOX
    return xr.Dataset({k: (("time", "lat", "lon"), np.stack([by_day[d][k] for d in days]).astype("f4"))
                       for k in by_day[days[0]]},
                      {"time": days, "lat": np.arange(south + SHIP_RES / 2, north, SHIP_RES),
                       "lon": np.arange(west + SHIP_RES / 2, east, SHIP_RES)})


def need(files, period, step):
    """Report gaps. Satellites have real outages, so gaps are recorded, not treated as errors."""
    if not files:
        raise LookupError(f"no files published for {period.label}")
    expected = period.days if step == "day" else period.months
    have = len({t.normalize() for t in files})
    if have < expected:
        print(f"    note: {period.label} has {have} of {expected} {step}s in the archive", flush=True)
    return True


# ---------------------------------------------------------------- catalogue

class Period:
    def __init__(self, start, end, label):
        self.start, self.end, self.label = pd.Timestamp(start), pd.Timestamp(end), label
        self.days = (self.end - self.start).days + 1
        self.months = (self.end.year - self.start.year) * 12 + self.end.month - self.start.month + 1


# name: (function, unit, first month, last month or None, topics, raw GB per unit)
# Datasets without a topic are not used by the experiments yet; get them with --only.
DATASETS = {
    "pdo": (make_pdo, "all", None, None, "china aci", 0.001),
    "ceds": (make_ceds, "all", None, None, "china aci", 0.05),
    "ceres_ebaf": (make_ebaf, "all", None, None, "china", 2),
    "era5_monthly": (make_era5_monthly, "year", "1980-01", None, "china aci", 16),
    "clara": (make_clara, "year", "1980-01", None, "china aci", 0.45),
    "merra2": (make_merra2, "year", "1980-01", None, "china", 0.75),
    "modis_aqua_monthly": (make_modis_monthly("MYD08_M3"), "year", "2002-07", None, "china", 4.4),
    "modis_terra_monthly": (make_modis_monthly("MOD08_M3"), "year", "2000-03", None, "", 4.4),
    "omi_no2": (make_omi("OMNO2d"), "year", "2004-10", None, "aci", 4.3),
    "omi_so2": (make_omi("OMSO2e"), "year", "2004-10", None, "", 1.2),
    "modis_nd": (make_modis_nd, "month", "2002-07", "2020-12", "", 0.27),
    "era5_daily": (make_era5_daily, "month", "2002-07", None, "aci", 1.4),
    "modis_daily": (make_modis_daily, "month", "2002-07", None, "aci", 5.5),
    "ceres_daily": (make_ceres_daily, "month", "2002-07", None, "aci", 0.9),
    "shipping_l2": (make_shipping, "month", "2017-01", "2023-12", "aci", 9),
}


# The Copernicus queue can take hours, so these run in processes of their own beside the rest.
SLOW_LANES = [["era5_monthly", "era5_daily"], ["clara"]]


def units(name, start, end):
    _, unit, first, last, _, _ = DATASETS[name]
    if unit == "all":
        return [Period("1980-01-01", "2024-12-31", "all")]
    lo = max(pd.Period(first, "M"), pd.Period(start, "M"))
    hi = min(pd.Period(last or end, "M"), pd.Period(end, "M"))
    if unit == "month":
        return [Period(p.start_time.normalize(), p.end_time.normalize(), f"{p.year}{p.month:02d}")
                for p in pd.period_range(lo, hi, freq="M")]
    # A year is always the whole year from the record start, whatever --start/--end say, so that a
    # short test run can never leave a partial year behind that looks finished.
    first = pd.Period(first, "M")
    return [Period(max(pd.Timestamp(y, 1, 1), first.start_time), pd.Timestamp(y, 12, 31), str(y))
            for y in range(lo.year, hi.year + 1)]


def output(data_dir: Path, name, period):
    ext = "csv" if name in ("pdo", "ceds") else "nc"
    return data_dir / name / f"{name}_{period.label}.{ext}"


def status(data_dir, names, start, end):
    print(f"{'dataset':22}{'done':>12}{'raw GB left':>14}")
    for n in names:
        todo = units(n, start, end)
        done = sum(output(data_dir, n, p).exists() for p in todo)
        print(f"{n:22}{f'{done}/{len(todo)}':>12}{(len(todo) - done) * DATASETS[n][5]:>14.1f}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", required=True, type=Path, help="where results are kept (a Drive folder)")
    p.add_argument("--topic", choices=["china", "aci", "all"], default="all")
    p.add_argument("--only", help="comma-separated dataset names; overrides --topic")
    p.add_argument("--start", default="1980-01", help="YYYY-MM")
    p.add_argument("--end", default="2024-12", help="YYYY-MM")
    p.add_argument("--threads", type=int, default=8)
    p.add_argument("--work-dir", type=Path, default=Path(tempfile.gettempdir()) / "albedo_raw")
    p.add_argument("--status", action="store_true", help="show progress and exit")
    args = p.parse_args()

    names = args.only.split(",") if args.only else [
        n for n, d in DATASETS.items() if (d[4] if args.topic == "all" else args.topic in d[4].split())]
    unknown = [n for n in names if n not in DATASETS]
    if unknown:
        p.error(f"unknown dataset {unknown}; choose from {', '.join(DATASETS)}")
    if args.status:
        return status(args.data_dir, names, args.start, args.end)

    args.data_dir.mkdir(parents=True, exist_ok=True)
    slow = [[n for n in lane if n in names] for lane in SLOW_LANES]
    lanes = [lane for lane in [[n for n in names if not any(n in s for s in slow)], *slow] if lane]
    if len(lanes) > 1:
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))  # so that the lanes are stopped too
        children = [subprocess.Popen([sys.executable, "-u", __file__, "--data-dir", str(args.data_dir), "--only", ",".join(lane),
                                      "--start", args.start, "--end", args.end, "--threads", str(args.threads),
                                      "--work-dir", str(args.work_dir / lane[0])]) for lane in lanes]
        try:
            codes = [c.wait() for c in children]
        except BaseException:
            for c in children:
                c.terminate()
            raise
        if any(codes):
            sys.exit("\nSome files failed (listed above). Run the same command again to retry them.")
        print("\nAll requested data is in place.")
        return

    failed = []
    for name in names:
        todo = [u for u in units(name, args.start, args.end) if not output(args.data_dir, name, u).exists()]
        print(f"== {name}: {len(todo)} to do", flush=True)
        for period in todo:
            dest, began = output(args.data_dir, name, period), time.time()
            shutil.rmtree(args.work_dir, ignore_errors=True)  # leftovers of an interrupted run
            args.work_dir.mkdir(parents=True)
            try:
                result = DATASETS[name][0](period, args.work_dir, args)
                if isinstance(result, pd.DataFrame):
                    local = args.work_dir / dest.name
                    result.to_csv(local, index=False)
                    publish(local, dest)
                else:
                    save(result, dest, args.work_dir)
                print(f"  {name} {period.label} done, {dest.stat().st_size / 1e6:.1f} MB, "
                      f"{time.time() - began:.0f} s", flush=True)
            except FatalForDataset as e:
                print(f"  {name} stopped: {e}", flush=True)
                failed.append(name)
                break
            except Exception as e:
                print(f"  {name} {period.label} FAILED: {type(e).__name__}: {e}", flush=True)
                if os.environ.get("DEBUG"):
                    traceback.print_exc()
                failed.append(f"{name} {period.label}")
    shutil.rmtree(args.work_dir, ignore_errors=True)
    if failed:
        print(f"\n{len(failed)} failed: {', '.join(failed[:20])}. Run the same command again to retry them.")
        sys.exit(1)
    print(f"== finished: {', '.join(names)}", flush=True)


if __name__ == "__main__":
    main()

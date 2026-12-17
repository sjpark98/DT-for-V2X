"""Prepare real Tysons data for the first launch. No credentials or background services."""

import csv
import gzip
import hashlib
import shutil
import tempfile
from pathlib import Path

import requests

from .records import FIELDS, RAW

SAMPLE_URL = "https://data.transportation.gov/resource/eezi-v4pm.csv"
FULL_URL = "https://data.transportation.gov/api/v3/views/eezi-v4pm/export.csv"
START = 1479223581858
SAMPLE_QUERY = {
    "$select": "obu_id as sender_id,time_received as timestamp,latitude as lat_deg,longitude as lon_deg,heading as heading_deg,speed as speed_mps",
    "$where": f"time_received between {START - 60000} and {START + 60000}",
    "$limit": 50000,
    "$order": "time_received,obu_id",
}
MAP = Path(__file__).resolve().parents[1] / "examples/maps/tysons.osm.gz"
AMCD_CREDIT = (
    "Advanced Messaging Concept Development Team (2016). Advanced Messaging Concept Development Basic Safety Message. "
    "Provided by ITS DataHub through data.transportation.gov. https://doi.org/10.21949/1504488\n"
    "Source https://data.transportation.gov/d/eezi-v4pm. CC BY-SA 3.0 https://creativecommons.org/licenses/by-sa/3.0/\n"
    "Processed for replay by selecting fields, filtering fixes and replacing sender IDs with clip-local numbers."
)


def recording(cache: Path, full=False):
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / ("amcd-full.csv" if full else "amcd-tysons-120s.csv")
    if target.is_file():
        return target
    print(
        "Downloading USDOT AMCD",
        "full recording" if full else "two-minute Tysons excerpt",
        flush=True,
    )
    url, params = (FULL_URL, {"accessType": "DOWNLOAD"}) if full else (SAMPLE_URL, SAMPLE_QUERY)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        dest = Path(tmp) / target.name
        try:
            with requests.get(
                url,
                params=params,
                headers={"User-Agent": "DT-for-V2X/1.0 (+https://github.com/sjpark98/DT-for-V2X)"},
                timeout=(15, 120),
                stream=True,
            ) as r:
                r.raise_for_status()
                with dest.open("wb") as fd:
                    for chunk in r.iter_content(1024 * 1024):
                        fd.write(chunk)
        except requests.RequestException as exc:
            raise ValueError(
                "USDOT download failed. Retry, use --bsm PATH for a local recording, or use --demo for the offline example."
            ) from exc
        with dest.open(encoding="utf-8-sig", newline="") as fd:
            rows = csv.reader(fd)
            header = next(rows, [])
            required = RAW if full else FIELDS
            if not set(required) <= set(header) or not next(rows, None):
                raise ValueError("USDOT returned an empty or unexpected CSV. Supply --bsm PATH.")
        dest.replace(target)
    return target


def local_map(cache: Path):
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / ("tysons-" + hashlib.sha256(MAP.read_bytes()).hexdigest()[:12] + ".osm")
    if not target.is_file():
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            dest = Path(tmp) / target.name
            with gzip.open(MAP, "rb") as f, dest.open("wb") as out:
                shutil.copyfileobj(f, out)
            dest.replace(target)
    return target


def setup(args):
    """Apply defaults only to unspecified fields of the real starter clip."""
    cache = args.out / "cache"
    args.bsm = recording(cache, args.full_amcd)
    args.osm = args.osm or local_map(cache)
    if args.terrain is None:
        args.terrain = True
    if args.center is None:
        args.center = [38.9245, -77.2375]
        if args.start_ms is None:
            args.start_ms = START
    for key, default in dict(
        radius=350, stations=max(2, len(args.bs or [])), vehicles=6, seconds=4
    ).items():
        if getattr(args, key) is None:
            setattr(args, key, default)

# Simulation guide

[Back to the project](README.md) · [Vehicle policy example](examples/customize.py) · [Radio settings](examples/radio.json)

## Installation and remote access

The [launcher](run.py) supports Git clones and extracted GitHub source ZIPs. It downloads SceneBaker at the pinned revision, using a checksum for the source archive. For a manual installation from a clone, run the following from the repository root.

```bash
GIT_LFS_SKIP_SMUDGE=1 git submodule update --init third_party/scene-baker
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m dt_v2x --browser
```

For remote use, run `python run.py --no-browser` on the simulation server. In a separate terminal on your local computer, run `ssh -N -L 8891:127.0.0.1:8891 user@server` and open [the forwarded app](http://127.0.0.1:8891). Use your actual SSH account and host. **Saved on the server** identifies a folder on that host. Run the copied Python code in the repository there, or use a shared filesystem. Choose a mounted destination at launch with `--out /path/to/results`. On a separate computer, download the ZIP and pass its path to the same functions.

## Supply a recording and a map

With no data arguments, the launcher requests six fields from a 120-second window around the example via the [USDOT AMCD API](https://data.transportation.gov/d/eezi-v4pm). Use `--full-amcd` for the full CSV. Both options use a [local map of Tysons](examples/maps/README.md) and SRTM terrain by default. The map extent limits the selectable area. `--no-terrain` disables elevation downloads.

To supply a recording manually, download the CSV from [USDOT AMCD](https://data.transportation.gov/d/eezi-v4pm). The loader also accepts normalized CSV and Parquet files with the six columns below. CSV headers can use the raw AMCD names.

| AMCD CSV | Normalized name | Units |
|---|---|---|
| OBU ID | `sender_id` | Vehicle identifier |
| Time Received | `timestamp` | Unix milliseconds |
| Latitude | `lat_deg` | WGS84 degrees |
| Longitude | `lon_deg` | WGS84 degrees |
| Heading | `heading_deg` | Degrees clockwise from north |
| Speed | `speed_mps` | Meters per second |

Convert raw encoded fields to physical units before importing a different BSM format. [records.py](dt_v2x/records.py) drops invalid observations, keeps the last row per sender and timestamp, and sorts by time. The overview subsamples points for display. All eligible records remain available for replay.

For the Tysons example, place your files under `data/`. A complete OpenStreetMap XML extract with a `bounds` element can be obtained from [OpenStreetMap export](https://www.openstreetmap.org/export). Include the selected circle and a margin of at least 60 m. Omit `--osm` to request the area through Overpass. Terrain mode reads cached SRTM tiles such as `N38W078.hgt.gz` or requests missing tiles. For a fully local run, provide both the map and required terrain tiles or disable terrain.

```bash
python -m dt_v2x --bsm data/amcd_bsm.csv \
  --osm data/map.osm --terrain --tiles data/terrain \
  --center 38.9245 -77.2375 --radius 350 \
  --stations 2 --vehicles 6 --seed 47 \
  --start-ms 1479223581858 --seconds 4
```

The example uses a Tysons recording with vehicles on Leesburg Pike. These values describe one illustrative clip. New map snapshots, preprocessing choices and terrain availability can change results. Omit the center and start time to let the app suggest them for a different recording.

- Add `--export` to run without the browser. The last line gives the output path.
- Repeat `--bs LAT LON` for the first few stations. The remaining positions are sampled automatically. In the browser, select any station by its label. Changing regions clears previous manual choices.
- Use `--seed` for repeatable placement on a fixed scene. The radio profile has a separate `seed` for ray and signal simulation.
- Change ray search effort with `--samples`. This value applies per source. More vehicles, stations, time steps and reflections increase runtime.

This is a single-user app. Keep it on a trusted interface. The browser receives geographical data. Online map and terrain requests include bounding boxes or tile names. Exports include vehicle fixes and times even though original sender IDs are omitted. Only import trusted Python modules with `--policy`. Restart the app to load edits to the policy.

## Use the Python API

```python
from pathlib import Path
from dt_v2x.project import Project
from dt_v2x.radio import Radio
from examples.customize import packet_fn, resource_fn

project = Project(
    root=Path("outputs"),
    data=Path("data/amcd_bsm.csv"),
    osm=Path("data/map.osm"),
    radio=Radio(frequency_hz=3.5e9, site_height_m=10),
)
area = project.prepare(center=[38.9245, -77.2375], radius=350)
result = project.run(
    area["key"],
    start=1479223581858,
    seconds=4,
    count=2,
    manual=[[38.9242086728, -77.2387652016], None],
    seed=47,
    vehicles=6,
    packet_fn=packet_fn,
    resource_fn=resource_fn,
)
print(result["summary"])
print(project.last_run / "bundle.zip")
```

The manual coordinates must pass the current map checks. Use `manual=None` to place every station automatically. For an offline test, use `Project("outputs")` with `project.info["regions"][0]["center"]` and `area["windows"][0]`. To work directly with paths after running, read `result["frames"]` or `replay.json`.

## Measure and retrace links

The UI sends station coordinates to the simulation engine. It validates each point and transforms latitude and longitude to the same east, north and up coordinates as the vehicles. The solver uses those coordinates directly. Each completed run preserves the geographic coordinates, antenna heights and Cartesian locations in `replay.json`. Python source files stay unchanged.

Open an existing run from your Python environment. Use the default folder after launching locally, or pass the output root to `latest_run`. If you use a specific run path, later simulations cannot change which files this example reads.

```python
import json
import numpy as np
import pandas as pd
from dt_v2x.channel import latest_run, get_channel, read_replay

folder = latest_run("outputs")
replay = read_replay(folder)
print(replay["sites"])
links = pd.read_csv(folder / "links.csv")
print(links.head())
packets = pd.read_csv(folder / "packets.csv")
if not (packets.paths > 0).any():
    raise ValueError("No resolved packets. Try another location or time.")
row = packets[packets.paths > 0].iloc[0]
key = dict(vehicle=int(row.vehicle), bs=int(row.bs), frame_ms=int(row.frame_ms))
ch = get_channel(replay, **key)
print(ch.a, ch.delay_s * 1e9, ch.doppler_hz)
print("RMS delay spread in ns", ch.rms_delay_ns)
offsets = np.asarray(json.loads(row.tone_indices)) * replay["radio"]["spacing_hz"]
H = ch.cfr(offsets)
print("Equal-power gain in dB", ch.gain_db(offsets))
print("Predicted desired power in dBm", ch.rx_dbm(row.power_dbm, offsets))
print("Packet power and SINR", row.rx_dbm, row.sinr_db)
```

The saved path coefficients already include carrier phase. `cfr` sums them coherently at the specified **frequency offsets in Hz**. Optional `dt_s` applies the recorded per-ray Doppler over a short time within this snapshot. Use successive frames for changes in geometry. `gain_db` averages linear power across the chosen tones before taking the logarithm. `rx_dbm` uses equal power per tone. The packet table uses actual QAM symbols and within-packet Doppler, so its result can differ. A blocked link has an empty CIR, zero linear response and undefined RMS delay spread. A missing observation raises an error. All channel values are simulated using measured motion.

For a new [Sionna RT solve](https://nvlabs.github.io/sionna/rt/api/paths_solvers.html) at a saved position, use the following code.

```python
from dt_v2x.channel import load_snapshot, trace_snapshot

scene, paths = trace_snapshot(folder, **key)
a, tau = paths.cir(normalize_delays=False, out_type="numpy")
print(a.shape, tau.shape)

# Restore every active vehicle as a transmitter and every station as a receiver.
uplink = load_snapshot(folder, frame_ms=key["frame_ms"])
print(list(uplink.transmitters), list(uplink.receivers))
from sionna.rt import PathSolver
new_paths = PathSolver()(uplink, samples_per_src=replay["samples_per_src"], **replay["options"])
```

`trace_snapshot` defaults to the app's reciprocal station-to-vehicle search. `load_snapshot` defaults to vehicle-to-station direction. Both accept `uplink=True` or `uplink=False`. A finite search can discover different paths when the direction, batch size, scene or sampling changes. Use `get_channel` when you need the exact saved coefficients.

For a quick summary run `python -m dt_v2x.channel --vehicle 0 --bs 0 --frame-ms 0 --trace`. The exported `channel.py` also works directly from the run folder. NumPy suffices to read saved data. Recomputing paths requires Sionna RT. Load scene files and Python scripts only from trusted sources.

To reuse the saved positions in the UI, run `python run.py --layout path/to/run`. You can pass the ZIP or `replay.json` instead. Use the same input recording and map flags as the original run. The app restores the area, time window, vehicles and fixed sites, then revalidates their locations against the loaded map. Supply your radio and policy flags again to reproduce those settings.

## From coordinates to channels

1. **Map and positions.** [SceneBaker](https://github.com/hslyu/sionna-scene-baker) builds the bounding rectangle plus a 60 m margin clipped to the extract. This retains potential reflectors outside the circle. The radius applies to vehicle fixes and stations. [geometry.py](dt_v2x/geometry.py) uses the same local Transverse Mercator projection and ground heights for both. Scene coordinates are east, north and up in meters.
2. **Off-road placement.** Manual and sampled locations pass the same checks. The exclusion mask combines road triangles and buffered OSM highways, using the largest of the class width, tagged width and 3.5 m times the lane count. It adds 1.5 m of road clearance and 1 m around building footprints. It rejects water, occupied points, missing ground, positions within 3 m of recorded fixes and sites less than 5 m apart. Manual sites are reserved first. Each unassigned site gets up to 2,000 draws. Incomplete maps can miss real obstacles.
3. **Motion.** The requested count caps a stable set of vehicles ranked by valid observations across the clip. At each 100 ms snapshot, a vehicle uses its latest observation at or before that time, up to 150 ms old. Out-of-area updates invalidate old positions. Stale, occupied or unavailable positions are skipped. Start and end snapshots are included. Heading and speed give the horizontal velocity for Doppler.
4. **Propagation.** [trace.py](dt_v2x/trace.py) solves each station separately with vertical isotropic antennas. By reciprocity the solver launches from the fixed site. Vertices are ordered from station to vehicle. Each ray must match the absolute delay times the speed of light within 0.2 m. The solver retains direct paths and specular reflections. Finite sampling can miss paths. Vehicle bodies are visual markers. Static scene geometry determines blockage and reflection.
5. **Packets.** [packets.py](dt_v2x/packets.py) maps bytes with Sionna PHY and uses the traced complex gains, absolute delays and per-path Doppler shifts to evaluate each tone at each OFDM symbol. Total nominal power is divided across the allocated tones. The simulator sums simultaneous received symbols on common tones at each station, adds receiver noise, equalizes with known channel coefficients and makes hard QAM decisions.

The packet model assumes synchronized SISO transmitters, a common OFDM grid and ideal channel knowledge. Only overlapping time and frequency cells interfere. The model omits intercarrier leakage, oscillator errors, intersymbol interference and medium access control. A delay spread exceeding the cyclic prefix is flagged. Gains are traced at one carrier, so keep allocations close to it. Retrace to change bands. The radio model has no channel code, retransmission, handover or automatic serving-station choice.

## Set traffic and frequency resources

[Radio](dt_v2x/radio.py) sets the carrier, antenna heights, maximum reflection depth, tone count, subcarrier spacing, cyclic prefix in seconds, receiver noise figure and seed. [Traffic](dt_v2x/radio.py) sets the vehicle's QAM order in bits per symbol, power in dBm, period in frames, resource index and optional byte count. The JSON `vehicles` section overrides `traffic` by clip-local ID. The default payload packs the local ID, original fix time, latitude and longitude in ten-millionths of a degree, speed and heading into 28 bytes. It is an example telemetry format. Setting `payload_bytes` generates seeded random bytes. A custom payload function controls its own format.

A vehicle may send one packet per snapshot. Both `packet_fn` and `resource_fn` receive the current vehicle record and simulation time. The packet's `every_n_frames` is evaluated against the frame number starting at zero. Payloads must fit one snapshot. Short final symbols use zero fill. All active packets start at the same symbol boundary. Each receiver uses the same noise sample for every user sharing a particular cell. The radio seed makes a fixed configuration repeatable.

[examples/customize.py](examples/customize.py) demonstrates partial overlap and hopping. [examples/packets.py](examples/packets.py) shows custom bytes and a receive callback. When rerunning an exported channel with `simulate`, pass the custom functions again. The bundle stores their names and realized settings, and excludes executable user code.

## Read the output

Every completed trace writes to its own `outputs/runs/<UTC time>-<run ID>/` directory on the server. The output root is configurable with `--out`. `latest.txt` points to the newest complete run. The directory includes the following files, plus `bundle.zip` for transfer. Rebuilding or tracing again keeps earlier completed runs intact.

| File | Contents |
|---|---|
| `scene.xml` and `meshes/` | Portable Mitsuba scene and PLY assets. Restore devices and carrier from the replay metadata. |
| `replay.json` | Center, radius, projection origin, sites, placement seed, radio settings, active vehicle fixes, timestamps, ray vertices, complex path gains and reception summary. |
| `channel.py` | Standalone reader and Sionna RT snapshot loader. |\n| `links.csv` | One row per active vehicle, station and frame. Includes antenna distance, direct-path indicator, coherent gain at the carrier in dB, first arrival time, RMS delay spread and maximum absolute Doppler. |\n| `paths.csv` | One row per resolved path, with delay in ns, Doppler in Hz and complex gain components. |
| `packets.csv` | One row per transmitted packet per receiving station, including no-signal cases. Contains ordered tone indices, minimum and maximum tone centers, modulation, power, equivalent received and interference powers, SINR, bit errors and status. |
| `SOURCES.txt` | SceneBaker citation, map attribution and propagation tools. Keep with the exported assets. |

Join tables on `frame_ms`, `vehicle` and `bs`. The first station appears as **BS 1** on the map and `bs=0` in code and exports. Vehicle IDs are also zero-based. Frame times are offsets from `start_ms`. `tone_indices` is a JSON array in mapping order. The `resource` field is empty for a custom allocation. Power values are averaged over occupied symbols and scaled to the allocated width. Blank interference power means zero modeled interference. `ok` means every payload bit matched, `corrupt` indicates at least one wrong bit, and `no_signal` leaves the bit error count empty. A skipped transmission has no packet row.

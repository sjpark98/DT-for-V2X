# DT for V2X

Build a digital twin for vehicle-to-infrastructure uplinks from recorded Basic Safety Messages (BSMs). Select a road segment, place base stations, replay vehicles and inspect the paths and packets each station receives.

[SceneBaker](https://github.com/hslyu/sionna-scene-baker) generates the 3D environment from OpenStreetMap and optional elevation data. [Sionna RT](https://github.com/NVlabs/sionna-rt) traces the moving radio links. [Sionna PHY](https://github.com/NVlabs/sionna) maps application bytes to QAM symbols, evaluates the channel on the assigned subcarriers and demaps the received symbols.

[![Six vehicles and two base stations in Tysons, Virginia](dt_v2x/media/preview.gif)](dt_v2x/media/tysons.mp4)

**Tysons, Virginia** · Four seconds of measured [USDOT AMCD](https://data.transportation.gov/d/eezi-v4pm) motion with simulated propagation. Teal markers follow the recorded vehicles. Yellow lines show direct and reflected paths. [MP4](dt_v2x/media/tysons.mp4) · [Area selection](dt_v2x/media/overview.jpg) · [Station placement](dt_v2x/media/plan.jpg) · [3D replay](dt_v2x/media/tysons.jpg)

## Get started

Start with Python 3.11 on Linux and an LLVM runtime for Mitsuba. The simulator runs on CPU. A WebGL 2 browser displays the 3D replay.

```bash
git clone https://github.com/sjpark98/DT-for-V2X.git
cd DT-for-V2X
python run.py
```

The launcher prepares the pinned SceneBaker source. If the current Python lacks the required packages, it creates a project-local `.dt-runtime` environment and installs them. Allow several minutes and several GB of disk space on the first run. The launcher downloads a two-minute [USDOT AMCD](https://data.transportation.gov/d/eezi-v4pm) recording, unpacks the included [Tysons road map](examples/maps/README.md), and opens [the local app](http://127.0.0.1:8891). SceneBaker fetches SRTM elevation data on the first build. Later runs reuse cached files.

| Task | Command |
|---|---|
| Load the full AMCD CSV | `python run.py --full-amcd` |
| Use your own recording and OSM map | `python run.py --bsm data/trips.csv --osm data/map.osm --terrain` |
| Run on a remote server | `python run.py --no-browser --out /path/to/results` |
| Try a synthetic example offline after setup | `python run.py --demo` |
| Build a real example without a browser | `python run.py --export --seed 47` |

If you use the launcher-created environment, activate it with `source .dt-runtime/bin/activate` before running the Python examples. See [manual installation and remote access](GUIDE.md#installation-and-remote-access) for an existing environment or a headless server.

1. Choose a suggested location, click the map or enter the center coordinates. Set the **radius in meters**, **number of base stations** and **concurrent vehicle limit**.
2. Select **Build with SceneBaker**. Every station starts at an automatically selected off-road location. Select a station to click a new position or enter its latitude and longitude. **Shuffle auto** keeps manual positions fixed.
3. Select **Trace & transmit**. The app selects a busy recording window by default. Expand **Recording time & duration** to change it. Scrub the 3D replay and inspect the 2D plan. The server saves the scene, paths and packet results automatically. Use **Copy Python code** to open that run or download a portable ZIP.

[![Recorded BSM track and region controls](dt_v2x/media/overview.jpg)](dt_v2x/media/overview.jpg)

| Set station locations | Inspect paths and receptions |
|---|---|
| [![Station placement on the road map](dt_v2x/media/plan.jpg)](dt_v2x/media/plan.jpg) | [![Uplinks to two base stations](dt_v2x/media/tysons.jpg)](dt_v2x/media/tysons.jpg) |

The app accepts a radius of 25–1,000 m and 1–32 stations. The recording determines how many vehicles are available. If observations run out, the replay reports the actual range of active counts. The simulator never duplicates a vehicle to reach the limit.

## Measure a channel in Python

Open the [channel analysis notebook](examples/measure.ipynb) in Jupyter to plot a saved impulse response, frequency response and link history, then rerun the solver.

Each run has a permanent folder under `outputs/runs/` on the computer running Python. Use the path shown under **Saved on the server**, a downloaded ZIP, or `latest_run()`. Station labels start at 1 in the UI and IDs start at 0 in the data.

```python
import numpy as np
from dt_v2x.channel import latest_run, get_channel, load_snapshot

folder = latest_run()
link = dict(vehicle=0, bs=0, frame_ms=0)
ch = get_channel(folder, **link)
print(ch.a, ch.delay_s, ch.doppler_hz)
print(ch.gain_db(), ch.rms_delay_ns)
H = ch.cfr(np.arange(-32, 32) * 15_000)
scene = load_snapshot(folder, **link)
```

`get_channel` reads a saved impulse response. `load_snapshot` returns a native Sionna RT scene with the selected vehicle and station at their recorded positions. Omit the vehicle and station filters to restore all radios in the snapshot. See [channel analysis](GUIDE.md#measure-and-retrace-links) for measurements, ray tracing and reproducibility. If your recording has a different active set, choose a row in `links.csv`.

## Customize packets and frequency allocation

Edit [examples/customize.py](examples/customize.py) and start the app with your module. The same functions run in the browser workflow and in headless exports.

```bash
python run.py --stations 2 --vehicles 4 --policy examples.customize
```

`packet_fn` constructs one vehicle's packet at a given time. `resource_fn` selects its subcarriers. Either function can return `None` to skip a transmission. Each scheduled packet is generated once and evaluated at every station. The following policy sends position updates from vehicle 0 and speed updates from the others. Vehicle 1 alternates between sharing half of vehicle 0's tones and using a separate band.

```python
import struct
from dataclasses import replace
from dt_v2x.packets import build_packet
from dt_v2x.resources import frequency_band, resource_block

def packet_fn(car, time_ms, profile):
    if car["id"] == 0:
        data = struct.pack(">Qdd", time_ms, car["lat"], car["lon"])
        profile = replace(profile, bits_per_symbol=4, power_dbm=18)
    else:
        data = struct.pack(">IQff", car["id"], time_ms, car["speed"], car["heading"])
        profile = replace(profile, bits_per_symbol=2, power_dbm=14)
    return build_packet(car["id"], data, profile)

def resource_fn(car, time_ms, radio):
    if car["id"] == 0:
        return frequency_band(radio, radio.frequency_hz, 24 * radio.spacing_hz)
    if car["id"] == 1:
        offset = 12 if (time_ms // 500) % 2 == 0 else 32
        return range(offset - 12, offset + 12)
    return resource_block(radio, car["id"] + 2)
```

- `car` includes the clip-local `id`, `lat`, `lon`, `xyz`, `speed`, `heading` and `age_ms`. Times are Unix milliseconds. The same ID follows a vehicle throughout one clip.
- `build_packet` accepts arbitrary bytes. Set `every_n_frames` on the profile for periodic traffic. To change only the bytes, define `payload_fn(car, time_ms)` instead of `packet_fn`. For received bytes, implement `on_receive(row, packet, received)`. See [examples/packets.py](examples/packets.py).
- Tone `k` is at `frequency_hz + k * spacing_hz`. Return an ordered iterable of distinct integer indices for arbitrary allocations, including sparse sets. `frequency_band` accepts a center and bandwidth in Hz and rounds the center to the nearest feasible grid position. Its bandwidth must span a whole number of tones. `resource_block` returns a block of `radio.tones` adjacent subcarriers.
- By default, each vehicle gets its own block. Signals add only where occupied OFDM symbols and tones coincide. Use [examples/radio.json](examples/radio.json) with `--radio examples/radio.json` for fixed vehicle settings. An explicit `resource_fn` overrides the block selection.

## Reuse a traced scene

```bash
python -m dt_v2x --demo --export --stations 2 --vehicles 4 --seed 17 --seconds 2
# Use the bundle path printed by the command above.
python -m examples.customize path/to/bundle.zip > packets.csv
python -m examples.packets path/to/bundle.zip
```

Both examples reuse the exported channel paths. Change packet contents, transmission schedules and nearby subcarriers without rebuilding the map. Changes to the carrier, antenna heights, reflection depth, station locations or trajectories require another trace.

For the full input schema, a real-data command, the Python scene API, output fields and physical assumptions, see the [simulation guide](GUIDE.md). To run the offline tests, install `pytest` and run `python -m pytest -q tests`.

## Credits and citation

**Scene generation** uses [SceneBaker](https://github.com/hslyu/sionna-scene-baker/tree/ed26f04f463ceb5d2bee4357147da3ce30248f0c) as a pinned upstream submodule. SceneBaker supplies the map conversion, projection, geometry and ground queries. Please cite the original authors when using this workflow.

Hyeonsu Lyu, Minwoo Kim, Sojeong Park and Hyun Jong Yang. [SceneBaker: Radio-Ready Scene Generation for Sionna Ray-Tracing](https://arxiv.org/abs/2608.04546), 2026. [Author-provided BibTeX](dt_v2x/SceneBaker.bib)

**Vehicle motion** comes from the Advanced Messaging Concept Development Team (2016), [Advanced Messaging Concept Development Basic Safety Message](https://doi.org/10.21949/1504488), provided by [USDOT ITS DataHub](https://data.transportation.gov/d/eezi-v4pm) under [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/). The example selects a short recording, filters observations and replaces source IDs with clip-local IDs.

**Map and rendering** use © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) under ODbL, [SRTM via AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/), [NVIDIA Sionna RT](https://github.com/NVlabs/sionna-rt), [Sionna PHY](https://github.com/NVlabs/sionna) and [Three.js r170](https://github.com/mrdoob/three.js/tree/r170) with [its MIT license](dt_v2x/vendor/LICENSE).

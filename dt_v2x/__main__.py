"""CLI and single-user web entry point."""

import argparse
import webbrowser
from importlib import import_module
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import urlsplit

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from werkzeug.serving import make_server

from .project import Project
from .radio import Radio
from .records import envelope

HERE = Path(__file__).resolve().parent


def load_policy(module_name):
    """Only import code explicitly selected by the local CLI operator."""
    if not module_name:
        return {}
    module = import_module(module_name)
    names = ("packet_fn", "resource_fn", "payload_fn", "on_receive")
    hooks = {k: getattr(module, k) for k in names if hasattr(module, k)}
    if not hooks or not all(callable(fn) for fn in hooks.values()):
        raise ValueError("A policy must define callable hooks. See examples/customize.py.")
    if "packet_fn" in hooks and "payload_fn" in hooks:
        raise ValueError("Choose either packet_fn or payload_fn.")
    return hooks


def application(project, hooks=None):
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 16384
    busy = Lock()

    @app.get("/")
    def home():
        return app.send_static_file("index.html")

    @app.get("/<any(media,vendor):directory>/<name>")
    def assets(directory, name):
        return send_from_directory(HERE / directory, name)

    @app.get("/api/catalog")
    def catalog():
        return jsonify(project.info)

    @app.get("/api/file/<key>/<name>")
    def result(key, name):
        if key != project.current or name not in ("geometry.bin", "bundle.zip"):
            abort(404)
        folder = project.root / key
        if name == "geometry.bin":
            path = folder / "scene/geometry.bin"
        elif project.last_run is not None:
            path = project.last_run / name
        else:
            abort(404)
        if not path.is_file():
            abort(404)
        return send_file(
            path,
            as_attachment=name == "bundle.zip",
            download_name="dt-for-v2x.zip" if name == "bundle.zip" else name,
        )

    @app.post("/api/<any(prepare,site,trace):action>")
    def run(action):
        if (
            request.headers.get("Origin")
            and urlsplit(request.headers["Origin"]).netloc != request.host
        ):
            abort(403)
        if not request.is_json:
            abort(415)
        cfg = request.get_json()
        if not isinstance(cfg, dict):
            abort(400)
        if not busy.acquire(blocking=False):
            return jsonify(error="Scene engine in use. Try again shortly."), 409
        try:
            if action == "prepare":
                return jsonify(project.prepare(cfg["center"], cfg["radius"], cfg.get("terrain")))
            key = cfg["key"]
            manual = cfg.get("manual")
            seed = cfg.get("seed")
            if action == "site":
                return jsonify(project.stations(key, cfg["count"], manual, seed))
            return jsonify(
                project.run(
                    key,
                    cfg["start"],
                    cfg["seconds"],
                    cfg["count"],
                    manual,
                    seed,
                    cfg["vehicles"],
                    **(hooks or {}),
                )
            )
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            return jsonify(error=str(exc)), 400
        except Exception:
            app.logger.exception("Scene processing failed")
            return jsonify(
                error="Scene processing failed. Check the server log, map source and terrain files."
            ), 500
        finally:
            busy.release()

    return app


def serve(app, host, port, browser):
    # Bind before opening the browser. Mitsuba stays on the main thread.
    server = make_server(host, port, app, threaded=False)
    name = "127.0.0.1" if host in ("0.0.0.0", "::") else host
    if ":" in name:
        name = f"[{name}]"
    url = f"http://{name}:{server.server_port}/"
    print(f"DT for V2X is ready at {url}", flush=True)
    if browser:
        Thread(target=webbrowser.open, args=(url,), daemon=True).start()
    with server:
        server.serve_forever()


def main(launcher=False):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--full-amcd",
        action="store_true",
        help="Fetch the full USDOT CSV instead of the two-minute starter clip.",
    )
    source.add_argument("--bsm", type=Path, help="AMCD CSV or normalized CSV/Parquet.")
    source.add_argument("--demo", action="store_true", help="Generate a synthetic offline fixture.")
    parser.add_argument(
        "--osm", type=Path, help="Local OSM XML. Otherwise request selected area from Overpass."
    )
    parser.add_argument(
        "--terrain",
        action=argparse.BooleanOptionalAction,
        help="Use SRTM terrain. Enabled for Tysons by default.",
    )
    parser.add_argument(
        "--browser",
        action=argparse.BooleanOptionalAction,
        default=launcher,
        help="Open the local app in your browser.",
    )
    parser.add_argument(
        "--layout",
        type=Path,
        help="Reuse coordinates, area and timing from a previous bundle or replay.json.",
    )
    parser.add_argument("--tiles", type=Path, help="Cached terrain directory.")
    parser.add_argument("--out", type=Path, default=Path("outputs"))
    parser.add_argument("--samples", type=int, default=100000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8891)
    parser.add_argument("--center", type=float, nargs=2, metavar=("LAT", "LON"))
    parser.add_argument("--radius", type=float, help="Radius in meters.")
    parser.add_argument("--start-ms", type=int)
    parser.add_argument(
        "--export", action="store_true", help="Write a bundle without starting the UI."
    )
    parser.add_argument("--stations", type=int, help="Number of base stations.")
    parser.add_argument(
        "--bs",
        type=float,
        nargs=2,
        action="append",
        metavar=("LAT", "LON"),
        help="Repeat for manual sites. Remaining sites use auto placement.",
    )
    parser.add_argument("--vehicles", type=int, help="Maximum concurrent recorded vehicles.")
    parser.add_argument("--seed", type=int, help="Placement seed.")
    parser.add_argument("--seconds", type=int)
    parser.add_argument("--radio", type=Path, help="Optional JSON radio and traffic profile.")
    parser.add_argument(
        "--policy",
        help="Trusted Python module with per-vehicle functions, e.g. examples.customize.",
    )
    args = parser.parse_args()
    starter = not args.bsm and not args.demo
    try:
        if args.layout:
            from .channel import read_replay

            saved = read_replay(args.layout)
            if args.bs or args.stations is not None or args.center or args.radius is not None:
                parser.error("Use --layout alone for the area and station coordinates.")
            args.center = saved["center"]
            args.radius = saved["radius_m"]
            args.bs = [[site["lat"], site["lon"]] for site in saved["sites"]]
            args.stations = len(args.bs)
            if args.terrain is None:
                args.terrain = saved["terrain"]
            if args.start_ms is None:
                args.start_ms = saved["start_ms"]
            if args.vehicles is None:
                args.vehicles = saved["vehicles"]
            if args.seconds is None:
                args.seconds = saved["frames"][-1]["ms"] // 1000
        if starter:
            from .starter import setup

            setup(args)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.error(str(exc))
    if args.terrain is None:
        args.terrain = False
    if args.seconds is None:
        args.seconds = 5
    if not 1 <= args.samples <= 2000000:
        parser.error("Choose 1 to 2000000 samples per source.")
    if not 1 <= args.seconds <= 60:
        parser.error("Choose 1 to 60 seconds.")
    count = args.stations if args.stations is not None else len(args.bs or []) or 1
    if not 1 <= count <= 32 or len(args.bs or []) > count:
        parser.error("Check the number of stations and manual coordinates.")
    try:
        hooks = load_policy(args.policy)
        radio = Radio.read(args.radio) if args.radio else Radio()
        project = Project(
            args.out, args.bsm, args.osm, args.tiles, args.terrain, args.samples, radio
        )
        if starter:
            project.recording = "USDOT AMCD" if args.full_amcd else "USDOT AMCD · 120 s"
            project.info["recording"] = project.recording
        vehicles = args.vehicles if args.vehicles is not None else min(project.info["senders"], 5)
        if not 1 <= vehicles <= project.info["senders"]:
            parser.error("Vehicle count exceeds the available recording or is below 1.")
        first = project.info["regions"][0]
        center = args.center or first["center"]
        radius = args.radius if args.radius is not None else first["radius"]
        envelope(center, radius, project.coverage)
        if args.center or args.radius:
            project.info["regions"].insert(0, dict(center=center, radius=radius, custom=True))
        if args.export:
            area = project.prepare(center, radius)
            t = area["windows"][0] if args.start_ms is None else args.start_ms
            result = project.run(
                area["key"], t, args.seconds, count, args.bs, args.seed, vehicles, **hooks
            )
            print("Sites", result["sites"])
            print("Paths", sum(len(x["rays"]) for x in result["frames"]))
            print("Packets", result["summary"])
            print("Bundle", project.last_run / "bundle.zip")
            return
    except (ValueError, TypeError, FileNotFoundError, ImportError) as error:
        parser.error(str(error))
    project.info.update(
        start=args.start_ms,
        seconds=args.seconds,
        stations=count,
        vehicles=vehicles,
        manual=args.bs,
        seed=args.seed,
        policy=args.policy,
    )
    app = application(project, hooks)
    serve(app, args.host, args.port, args.browser)


if __name__ == "__main__":
    main()

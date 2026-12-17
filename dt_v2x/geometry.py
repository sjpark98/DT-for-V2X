"""SceneBaker bridge and one exclusion policy for clicked and random stations."""

import math
import random
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
import shapely as geo
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Polygon

from .records import distance, scale

BAKER = Path(__file__).resolve().parents[1] / "third_party/scene-baker"
if not (BAKER / "scenebaker/__init__.py").exists():
    raise RuntimeError("SceneBaker is missing. Run git submodule update --init at the repo root.")
sys.path.insert(0, str(BAKER))
# SceneBaker, Lyu, Kim, Park & Yang (2026), https://arxiv.org/abs/2608.04546
# Use its projection, mesh reader and ground queries at the pinned revision.
import scenebaker
from src import scene_utils
from src.geometry import ROAD_WIDTHS
from src.osm_reader import parse_meters, read_osm
from src.overpass import download_osm
from src.projection import projection_from_bounds

CREDIT = dict(
    name="SceneBaker",
    title="SceneBaker: Radio-Ready Scene Generation for Sionna Ray-Tracing",
    source="https://github.com/hslyu/sionna-scene-baker",
    revision="ed26f04f463ceb5d2bee4357147da3ce30248f0c",
    paper="https://arxiv.org/abs/2608.04546",
    authors=["Hyeonsu Lyu", "Minwoo Kim", "Sojeong Park", "Hyun Jong Yang"],
)
KEYS = ("minlat", "minlon", "maxlat", "maxlon")


def osm_bounds(src):
    for _, el in ET.iterparse(src, events=("start",)):
        if el.tag == "bounds":
            return tuple(float(el.get(k)) for k in KEYS)
        if el.tag == "node":
            break
    raise ValueError("The local OSM XML needs a bounds element.")


def padded(b, coverage, margin=60):
    s, w, n, e = b
    my, mx = scale((s + n) / 2)
    S, W, N, E = coverage or [-85, -180, 85, 180]
    return (
        max(S, s - margin / my),
        max(W, w - margin / mx),
        min(N, n + margin / my),
        min(E, e + margin / mx),
    )


def extract(src, dst, bounds):
    """Keep entire intersecting ways including segments crossing the box with no vertex in it."""
    if not src:
        s, w, n, e = bounds
        download_osm(dst, south=s, west=w, north=n, east=e, timeout=55)
        if ET.parse(dst).find("remark") is not None:
            raise ValueError("OSM returned an incomplete map. Retry or pass --osm.")
        return
    osm = read_osm(src)
    s, w, n, e = bounds
    ids = {i for i, node in osm.nodes.items() if s <= node.lat <= n and w <= node.lon <= e}
    ways = set()
    for i, way in osm.ways.items():
        pts = [osm.nodes[j] for j in way.node_refs if j in osm.nodes]
        if not pts:
            continue
        if (
            min(p.lat for p in pts) <= n
            and max(p.lat for p in pts) >= s
            and min(p.lon for p in pts) <= e
            and max(p.lon for p in pts) >= w
        ):
            ways.add(i)
    rels = set()
    for rel in osm.relations:
        members = {m.ref for m in rel.members if m.member_type == "way"}
        if members & ways and rel.tags.get("type") == "multipolygon":
            rels.add(rel.relation_id)
            ways.update(members & osm.ways.keys())
    for key in ways:
        ids.update(osm.ways[key].node_refs)
    root = ET.Element("osm", version="0.6", generator="DT for V2X")
    ET.SubElement(root, "bounds", dict(zip(KEYS, map(str, bounds))))
    keep = {"node": ids, "way": ways, "relation": rels}
    for el in ET.parse(src).getroot():
        if el.get("id") in keep.get(el.tag, ()):
            root.append(el)
    ET.ElementTree(root).write(dst, encoding="utf-8")


def road_width(tags):
    h = tags.get("highway")
    base = ROAD_WIDTHS.get(h, 14 if h == "motorway" else 7)
    width = parse_meters(tags.get("width"), base)
    if "ft" in tags.get("width", "").lower():
        width *= 0.3048
    lanes = parse_meters(tags.get("lanes"), 0)
    return max(width, lanes * 3.5, base)


def road_polygons(data, project):
    for way in data.ways.values():
        if not ("highway" in way.tags or "area:highway" in way.tags):
            continue
        if not all(j in data.nodes for j in way.node_refs):
            raise ValueError("Local OSM is missing nodes of a road. Use a complete extract.")
        pts = [project(data.nodes[j].lat, data.nodes[j].lon) for j in way.node_refs]
        if len(pts) < 2:
            continue
        if way.is_closed and (way.tags.get("area") == "yes" or "area:highway" in way.tags):
            yield geo.make_valid(Polygon(pts))
        yield LineString(pts).buffer(road_width(way.tags) / 2, quad_segs=5)


def surfaces(meshes, kind):
    out = []
    for mesh in meshes:
        if mesh.material_id == "mat-" + kind:
            tri = geo.polygons(mesh.vertices[mesh.faces, :2])
            out.append(tri[geo.area(tri) > 0])
    return geo.union_all(np.concatenate(out), grid_size=0.001) if out else Polygon()


def rings(shape, proj):
    """Drawing preview in degrees. All eligibility checks use unrounded metric geometry."""
    for p in geo.get_parts(shape):
        if p.geom_type != "Polygon":
            continue
        yield [
            [[round(v, 8) for v in proj.unproject(x, y)] for x, y in line.coords]
            for line in [p.exterior, *p.interiors]
        ]


class SiteMap:
    def __init__(self, scene, folder, bounds, locations, center, radius, height):
        self.center = center
        self.radius = radius
        self.height = height
        self.scene = scene
        self.bounds = bounds
        osm = read_osm(folder / "map.osm")
        self.proj = projection_from_bounds(*osm.bounds)
        meshes = scene_utils._read_scene_meshes(folder / "scene.xml")
        p = self.proj.project
        s, w, n, e = bounds
        area = Polygon([p(s, w), p(n, w), p(n, e), p(s, e)])
        roads = list(road_polygons(osm, p))
        if not any(shape.intersects(area) for shape in roads):
            raise ValueError(
                "No mapped roads inside the selection. Expand it or supply a complete OSM map."
            )
        # The mesh alone can miss junctions, bridges and highway classes omitted by the baker.
        self.roads = geo.union_all([surfaces(meshes, "road"), *roads]).buffer(1.5, quad_segs=4)
        self.buildings = surfaces(meshes, "building_roof").buffer(1)
        self.water = surfaces(meshes, "water")
        self.tracks = cKDTree([p(lat, lon) for lat, lon in locations])
        self.overlay = {}
        for name, shape in [
            ("roads", self.roads),
            ("buildings", self.buildings),
            ("water", self.water),
        ]:
            geo.prepare(shape)
            self.overlay[name] = list(rings(shape.intersection(area).simplify(0.18), self.proj))
        self.meshes = []
        with (folder / "geometry.bin").open("wb") as out:
            for mesh in meshes:
                kind = mesh.material_id.removeprefix("mat-")
                mesh.vertices.astype("<f4").tofile(out)
                mesh.faces.astype("<u4").tofile(out)
                self.meshes.append(
                    dict(kind=kind, vertices=len(mesh.vertices), indices=mesh.faces.size)
                )

    def site(self, lat, lon):
        s, w, n, e = self.bounds
        if not (s <= lat <= n and w <= lon <= e and distance(self.center, lat, lon) <= self.radius):
            raise ValueError("Choose a BS inside the selected boundary.")
        x, y = self.proj.project(lat, lon)
        for category, mask in [
            ("road", self.roads),
            ("building", self.buildings),
            ("water", self.water),
        ]:
            if geo.intersects_xy(mask, x, y):
                raise ValueError(f"BS overlaps a {category} exclusion zone. Choose open land.")
        if self.tracks.query([x, y])[0] <= 3:
            raise ValueError("BS too close to a recorded vehicle position. Leave at least 3 m.")
        ground = scenebaker.height(self.scene, x, y)
        if ground is None or not math.isfinite(ground) or scenebaker.occupied(self.scene, x, y):
            raise ValueError("No open ground at this position.")
        return dict(lat=lat, lon=lon, xyz=[x, y, ground + self.height])

    def choose(self, count, manual, seed):
        """Reserve explicit locations first, then sample unassigned sites."""
        if type(count) is not int or not 1 <= count <= 32:
            raise ValueError("Choose 1 to 32 base stations.")
        if manual is None:
            manual = []
        if not isinstance(manual, (list, tuple)) or len(manual) > count:
            raise ValueError("Check station count and coordinate list.")
        assigned = {}

        def reserve(index, lat, lon, mode):
            pos = self.site(float(lat), float(lon))
            if any(
                math.dist(pos["xyz"][:2], existing["xyz"][:2]) < 5 for existing in assigned.values()
            ):
                raise ValueError("Base stations must be at least 5 m apart.")
            assigned[index] = dict(id=index, mode=mode, **pos)

        for i, pair in enumerate(manual):
            if pair is None:
                continue
            if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                raise ValueError("Set both latitude and longitude or leave the site on auto.")
            reserve(i, *pair, "manual")
        rng = random.Random(seed)
        s, w, n, e = self.bounds
        for i in range(count):
            if i in assigned:
                continue
            for _ in range(2000):
                try:
                    reserve(i, rng.uniform(s, n), rng.uniform(w, e), "auto")
                    break
                except ValueError:
                    continue
            else:
                raise ValueError("Could not place every station off-road. Expand the area.")
        return [assigned[i] for i in range(count)]


def bake(folder, bounds, src, coverage, terrain, terrain_dir, locations, center, radius, radio):
    import mitsuba as mi

    mi.set_variant("llvm_ad_mono_polarized")
    from sionna.rt import load_scene

    xml = folder / "scene.xml"
    osm = folder / "map.osm"
    extract(src, osm, padded(bounds, coverage))
    scenebaker.build_scene(
        osm_path=osm,
        out_xml=xml,
        mesh_dir=folder / "meshes",
        terrain_enabled=terrain,
        terrain_dir=terrain_dir,
    )
    scene = load_scene(str(xml), merge_shapes=False)
    scene_utils.register(scene, xml)
    scene.frequency = radio.frequency_hz
    return SiteMap(scene, folder, bounds, locations, center, radius, radio.site_height_m)


def overview(src):
    """Lightweight, local-only plan to orient the boundary selector."""
    osm = read_osm(src)
    out = {"streets": [], "blocks": []}
    for way in osm.ways.values():
        building = "building" in way.tags and way.is_closed
        if not building and "highway" not in way.tags:
            continue
        pts = [[osm.nodes[k].lat, osm.nodes[k].lon] for k in way.node_refs if k in osm.nodes]
        if len(pts) < 2:
            continue
        if building:
            out["blocks"].append(pts)
        else:
            out["streets"].append([road_width(way.tags), pts, way.tags.get("name", "")])
    return out

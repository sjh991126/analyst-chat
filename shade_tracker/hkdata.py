"""Load the bundled Hong Kong dataset into an engine-ready model.

The JSON on disk is written to be *edited by a human*: block footprints are
declared as "a 45 m wide ribbon following these four corners", not as rings
of projected coordinates. Everything is expanded to metres here.

Cover status on the walking network is derived rather than declared twice --
a path segment counts as covered when its midpoint falls inside one of the
cover polygons. Declare the Central Elevated Walkway once as a cover, and any
path that runs along it inherits that, including street segments that happen
to pass underneath a footbridge deck.
"""
import json
import math
import os

import geo
from shade import Cover, DEFAULT_CANOPY_OPACITY, Obstacle, Peak, ShadeModel

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
DEFAULT_DATASET = os.path.join(DATA_DIR, "hongkong.json")

# Two network nodes closer than this are treated as the same junction. Wide
# enough to knit hand-drawn polylines together at crossings, tight enough not
# to tunnel through a city block.
SNAP_METRES = 28.0

# How far a dangling path end may be pulled onto another path to form a
# junction. Bigger than SNAP_METRES because hand-drawn ends stop short more
# often than they stop long.
ENDPOINT_SNAP_METRES = 45.0

# Cost multipliers per path type, before any sun weighting. These are travel
# *effort*, not shade: a mall detour is slower per metre than open pavement
# because of doors, escalators and crowds.
KIND_EFFORT = {
    "street": 1.0,
    "promenade": 1.0,
    "footbridge": 1.08,
    "arcade": 1.02,
    "mall": 1.20,
    "subway": 1.15,
    "escalator": 0.95,
}

# Extra seconds-equivalent for changing level (stairs up to a footbridge,
# down into a subway). Charged in metres of equivalent walking.
LEVEL_CHANGE_PENALTY_M = 45.0


def _expand_shape(shape, paths_by_id=None):
    """Any shape declaration -> a polygon of (x, y) metres.

    A corridor may name a path with `along` and a lateral `offset` instead of
    repeating coordinates. That is how street blocks are declared: "the 40 m
    strip 32 m to the left of Des Voeux Road Central". Declaring them
    relative to the carriageway is what keeps the walking network out of the
    buildings that line it.
    """
    kind = shape["type"]
    if kind == "rect":
        cx, cy = geo.to_xy(shape["lat"], shape["lon"])
        return geo.rect(cx, cy, shape["width"], shape["depth"],
                        shape.get("rotation", 0.0))
    if kind == "poly":
        return [geo.to_xy(lat, lon) for lat, lon in shape["coords"]]
    if kind == "corridor":
        if shape.get("along"):
            path = (paths_by_id or {}).get(shape["along"])
            if path is None:
                raise ValueError("shape references unknown path: %r"
                                 % shape["along"])
            pts = [geo.to_xy(lat, lon) for lat, lon in path["points"]]
            # `vertices` clips the block to part of the street. The east end
            # of Central, for instance, is modelled building by building, so
            # a generic ribbon there would double-count -- and would swallow
            # open plazas like Statue Square that sit within a block's width
            # of the kerb.
            if shape.get("vertices"):
                lo, hi = shape["vertices"]
                pts = pts[lo:hi + 1]
                if len(pts) < 2:
                    raise ValueError("vertex slice too short for %r"
                                     % shape["along"])
            pts = geo.offset_polyline(pts, float(shape.get("offset", 0.0)))
        else:
            pts = [geo.to_xy(lat, lon) for lat, lon in shape["points"]]
        return geo.corridor(pts, shape["width"], shape.get("cap"))
    raise ValueError("unknown shape type: %r" % kind)


def _block_centreline(shape, paths_by_id):
    """The offset centreline a block ribbon is built around, in metres."""
    path = paths_by_id.get(shape["along"])
    pts = [geo.to_xy(lat, lon) for lat, lon in path["points"]]
    if shape.get("vertices"):
        lo, hi = shape["vertices"]
        pts = pts[lo:hi + 1]
    return geo.offset_polyline(pts, float(shape.get("offset", 0.0)))


def _expand_block(block, paths_by_id):
    """Expand a street block into ribbon pieces, broken at cross-streets.

    A city block is not a continuous wall: every cross-street is a gap that
    lets the sun straight through, and at the right hour that gap is the only
    lit strip on an otherwise shaded pavement. Modelling blocks as unbroken
    ribbons would erase those, and would also bury the cross-streets
    themselves inside a footprint.

    Returns [(id_suffix, polygon)].
    """
    shape = block["shape"]
    if shape["type"] != "corridor" or not shape.get("along"):
        return [("", _expand_shape(shape, paths_by_id))]

    centre = _block_centreline(shape, paths_by_id)
    width = shape["width"]
    gap = float(shape.get("gap", 14.0))
    own = shape["along"]

    cuts = []
    for pid, path in paths_by_id.items():
        if pid == own or path.get("kind", "street") not in ("street",
                                                            "promenade"):
            continue
        other = [geo.to_xy(lat, lon) for lat, lon in path["points"]]
        for a, b in zip(centre, centre[1:]):
            for c, d in zip(other, other[1:]):
                hit = geo.segment_intersection_point(a, b, c, d)
                if hit is not None:
                    cuts.append(geo.project_on_polyline(centre, hit))

    total = geo.polyline_length(centre)
    cuts = sorted(set(round(c, 1) for c in cuts))
    spans, prev = [], 0.0
    for c in cuts:
        spans.append((prev, c - gap / 2.0))
        prev = c + gap / 2.0
    spans.append((prev, total))

    out = []
    for i, (s0, s1) in enumerate(spans):
        if s1 - s0 < 10.0:          # slivers are not buildings
            continue
        piece = geo.slice_polyline(centre, s0, s1)
        if len(piece) >= 2:
            out.append(("#%d" % i, geo.corridor(piece, width, cap=0.0)))
    if not out:     # every span was a sliver -- keep the block unbroken
        out = [("", geo.corridor(centre, width, cap=0.0))]
    return out


class Dataset:
    """Everything the app knows about a city, plus the derived graph."""

    def __init__(self, raw):
        self.raw = raw
        self.meta = raw.get("meta", {})
        self.districts = raw.get("districts", [])
        self.places = raw.get("places", [])
        self.heat_shelters = raw.get("heat_shelters", [])

        paths_by_id = {p["id"]: p for p in raw.get("paths", [])}

        obstacles = []
        for b in raw.get("buildings", []):
            obstacles.append(Obstacle(
                b["id"], b["name"], "building",
                _expand_shape(b["shape"], paths_by_id),
                b["height"], b.get("base", 0.0), 1.0, b.get("district", "")))
        for b in raw.get("blocks", []):
            for suffix, poly in _expand_block(b, paths_by_id):
                obstacles.append(Obstacle(
                    b["id"] + suffix, b["name"], "block", poly,
                    b["height"], b.get("base", 0.0), 1.0,
                    b.get("district", "")))
        for c in raw.get("canopy", []):
            obstacles.append(Obstacle(
                c["id"], c["name"], "canopy",
                _expand_shape(c["shape"], paths_by_id),
                c["height"], c.get("base", 0.0),
                c.get("opacity", DEFAULT_CANOPY_OPACITY),
                c.get("district", "")))

        covers = [Cover(c["id"], c["name"], c["kind"],
                        _expand_shape(c["shape"], paths_by_id),
                        c.get("indoor", False), c.get("aircon", False),
                        c.get("hours"), c.get("note", ""), c.get("district", ""))
                  for c in raw.get("covers", [])]

        peaks = [Peak(p["id"], p["name"], geo.to_xy(p["lat"], p["lon"]),
                      p["elevation"], p["radius"])
                 for p in raw.get("peaks", [])]

        # Water bodies are display-only: they orient the map (the harbour is
        # how anyone tells Central from Tsim Sha Tsui at a glance) but cast
        # nothing and block nothing, so they never enter the shade model.
        self.water = [{
            "id": w["id"], "name": w["name"],
            "label_at": w.get("label_at"),
            "poly": _expand_shape(w["shape"], paths_by_id),
        } for w in raw.get("water", [])]

        self.model = ShadeModel(obstacles, covers, peaks)
        self.cover_by_id = {c.id: c for c in covers}
        self.nodes, self.edges, self.adjacency = self._build_graph(
            raw.get("paths", []))

    # -- graph ------------------------------------------------------------
    @staticmethod
    def _node_crossings(paths):
        """Split every path at the points where it crosses another path.

        Hand-drawn polylines only meet where a vertex happens to land on
        another vertex, which leaves the network in disconnected shards --
        Connaught Road never touching Des Voeux Road, and so on. Inserting a
        real vertex at each crossing is what turns a pile of lines into a
        graph.

        Crossings are noded across levels too, so a footbridge joins the
        street it flies over. That is an approximation, but a fair one for
        Hong Kong: the elevated walkways connect down to grade at nearly
        every building they pass. Routing then charges
        LEVEL_CHANGE_PENALTY_M for the stairs.
        """
        polys = [[geo.to_xy(lat, lon) for lat, lon in p["points"]]
                 for p in paths]
        extra = [dict() for _ in paths]     # path -> {segment_index: [(t, pt)]}

        for i in range(len(polys)):
            for j in range(i + 1, len(polys)):
                for si in range(len(polys[i]) - 1):
                    a, b = polys[i][si], polys[i][si + 1]
                    for sj in range(len(polys[j]) - 1):
                        c, d = polys[j][sj], polys[j][sj + 1]
                        hit = geo.segment_intersection_point(a, b, c, d)
                        if hit is None:
                            continue
                        for idx, seg, p0, p1 in ((i, si, a, b), (j, sj, c, d)):
                            seg_len = geo.dist(p0, p1) or 1.0
                            t = geo.dist(p0, hit) / seg_len
                            if 1e-3 < t < 1.0 - 1e-3:
                                extra[idx].setdefault(seg, []).append((t, hit))

        # Dangling ends: a polyline that stops just short of the road it meets
        # leaves the network in pieces. Pull each free end onto the nearest
        # segment of another path and node there, so a T-junction connects
        # even though no vertex was ever placed on it.
        moved = {}
        for i, poly in enumerate(polys):
            for end in (0, -1):
                p = poly[end]
                best = None
                for j, other in enumerate(polys):
                    if j == i:
                        continue
                    for sj in range(len(other) - 1):
                        dist, q = geo.point_to_segment(p, other[sj],
                                                       other[sj + 1])
                        if dist <= ENDPOINT_SNAP_METRES and (
                                best is None or dist < best[0]):
                            best = (dist, j, sj, q)
                if best is None:
                    continue
                _, j, sj, q = best
                moved[(i, end)] = q
                seg_len = geo.dist(polys[j][sj], polys[j][sj + 1]) or 1.0
                t = geo.dist(polys[j][sj], q) / seg_len
                if 1e-3 < t < 1.0 - 1e-3:
                    extra[j].setdefault(sj, []).append((t, q))

        out = []
        for idx, (poly, ex) in enumerate(zip(polys, extra)):
            poly = list(poly)
            for end in (0, -1):
                if (idx, end) in moved:
                    poly[end] = moved[(idx, end)]
            pts = []
            for si in range(len(poly) - 1):
                pts.append(poly[si])
                for _, hit in sorted(ex.get(si, ())):
                    if geo.dist(pts[-1], hit) > 1.0:
                        pts.append(hit)
            pts.append(poly[-1])
            out.append(pts)
        return out

    def _build_graph(self, paths):
        """Snap polyline vertices into shared nodes and emit undirected edges."""
        noded = self._node_crossings(paths)
        nodes = []
        index = {}      # snap-grid cell -> [node ids]

        def node_for(xy):
            cell = (int(xy[0] // SNAP_METRES), int(xy[1] // SNAP_METRES))
            best, best_d = None, SNAP_METRES
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for nid in index.get((cell[0] + dx, cell[1] + dy), ()):
                        d = geo.dist(nodes[nid]["xy"], xy)
                        if d < best_d:
                            best, best_d = nid, d
            if best is not None:
                return best
            nid = len(nodes)
            lat, lon = geo.to_latlon(*xy)
            nodes.append({"id": nid, "xy": xy, "lat": lat, "lon": lon,
                          "levels": set(), "names": set()})
            index.setdefault(cell, []).append(nid)
            return nid

        edges = []
        for p, pts in zip(paths, noded):
            level = p.get("level", 0)
            kind = p.get("kind", "street")
            ids = []
            for xy in pts:
                nid = node_for(xy)
                nodes[nid]["levels"].add(level)
                nodes[nid]["names"].add(p["name"])
                ids.append(nid)
            for a, b in zip(ids, ids[1:]):
                if a == b:
                    continue
                length = geo.dist(nodes[a]["xy"], nodes[b]["xy"])
                if length < 1.0:
                    continue
                mid = geo.interpolate(nodes[a]["xy"], nodes[b]["xy"], 0.5)
                cover = self._cover_at_point(mid) or (
                    self.cover_by_id.get(p["cover"]) if p.get("cover") else None)
                edges.append({
                    "id": len(edges), "a": a, "b": b, "length": length,
                    "kind": kind, "level": level,
                    "path_id": p["id"], "name": p["name"],
                    "district": p.get("district", ""),
                    "note": p.get("note", ""),
                    "cover_id": cover.id if cover else None,
                    "covered": cover is not None,
                    "indoor": bool(cover and cover.indoor),
                    "aircon": bool(cover and cover.aircon),
                    "hours": list(cover.hours) if cover else [0, 24],
                })

        adjacency = {}
        for e in edges:
            adjacency.setdefault(e["a"], []).append(e)
            adjacency.setdefault(e["b"], []).append(e)
        for n in nodes:
            n["levels"] = sorted(n["levels"])
            n["names"] = sorted(n["names"])
        return nodes, edges, adjacency

    def _cover_at_point(self, xy):
        for cv in self.model.covers_in_bbox((xy[0], xy[1], xy[0], xy[1])):
            if geo.point_in_poly(xy, cv.poly):
                return cv
        return None

    # -- lookups ----------------------------------------------------------
    def nearest_node(self, lat, lon, max_metres=400.0):
        xy = geo.to_xy(lat, lon)
        best, best_d = None, max_metres
        for n in self.nodes:
            d = geo.dist(n["xy"], xy)
            if d < best_d:
                best, best_d = n["id"], d
        return best

    def district(self, did):
        for d in self.districts:
            if d["id"] == did:
                return d
        return None

    def place(self, pid):
        for p in self.places:
            if p["id"] == pid:
                return p
        return None

    def search_places(self, q, limit=12):
        q = (q or "").strip().lower()
        if not q:
            return self.places[:limit]
        scored = []
        for p in self.places:
            name = p["name"].lower()
            if name.startswith(q):
                scored.append((0, p))
            elif q in name:
                scored.append((1, p))
        for d in self.districts:
            if q in d["name"].lower() or q in d.get("name_zh", ""):
                scored.append((2, {"id": "district:" + d["id"],
                                   "name": d["name"], "lat": d["lat"],
                                   "lon": d["lon"], "district": d["id"]}))
        scored.sort(key=lambda s: (s[0], s[1]["name"]))
        return [p for _, p in scored[:limit]]

    def bounds(self):
        b = None
        for ob in self.model.obstacles:
            b = ob.bbox if b is None else geo.bbox_union(b, ob.bbox)
        return b or (-1000.0, -1000.0, 1000.0, 1000.0)

    def stats(self):
        obs = self.model.obstacles
        return {
            "buildings": sum(1 for o in obs if o.kind == "building"),
            "blocks": sum(1 for o in obs if o.kind == "block"),
            "canopy": sum(1 for o in obs if o.kind == "canopy"),
            "covers": len(self.model.covers),
            "peaks": len(self.model.peaks),
            "nodes": len(self.nodes),
            "edges": len(self.edges),
            "covered_edges": sum(1 for e in self.edges if e["covered"]),
            "covered_metres": round(sum(e["length"] for e in self.edges
                                        if e["covered"])),
            "network_metres": round(sum(e["length"] for e in self.edges)),
            "places": len(self.places),
            "districts": len(self.districts),
            "tallest": max((o.height for o in obs), default=0),
        }


def load(path=DEFAULT_DATASET):
    with open(path, "r", encoding="utf-8") as f:
        return Dataset(json.load(f))


# --------------------------------------------------------------------------
# ingesting authoritative data
# --------------------------------------------------------------------------
def geojson_to_entries(gj, default_height=30.0, kind="building"):
    """Convert a GeoJSON FeatureCollection of building polygons to entries.

    Accepts what data.gov.hk / CSDI and OpenStreetMap actually hand out:
    `height` in metres, or `building:levels` / `levels` which is multiplied by
    a 3.2 m floor-to-floor typical of Hong Kong commercial stock.
    """
    out = []
    for i, feat in enumerate(gj.get("features", [])):
        props = feat.get("properties", {}) or {}
        geom = feat.get("geometry") or {}
        if geom.get("type") == "Polygon":
            rings = [geom["coordinates"][0]]
        elif geom.get("type") == "MultiPolygon":
            rings = [poly[0] for poly in geom["coordinates"]]
        else:
            continue

        height = None
        for key in ("height", "Height", "building:height", "roof_height"):
            if props.get(key) not in (None, ""):
                try:
                    height = float(str(props[key]).replace("m", "").strip())
                    break
                except ValueError:
                    pass
        if height is None:
            for key in ("building:levels", "levels", "NoOfStorey"):
                if props.get(key) not in (None, ""):
                    try:
                        height = float(props[key]) * 3.2
                        break
                    except ValueError:
                        pass
        if height is None:
            height = default_height

        name = (props.get("name") or props.get("NAME")
                or props.get("BuildingName") or "Unnamed building")
        for j, ring in enumerate(rings):
            # GeoJSON is [lon, lat].
            coords = [[pt[1], pt[0]] for pt in ring]
            if len(coords) >= 3 and coords[0] == coords[-1]:
                coords = coords[:-1]
            if len(coords) < 3:
                continue
            out.append({
                "id": "%s_%d_%d" % (props.get("id", "imp"), i, j),
                "name": name,
                "district": props.get("district", "imported"),
                "height": round(height, 1),
                "base": float(props.get("base_elevation", 0.0) or 0.0),
                "shape": {"type": "poly", "coords": coords},
            })
    return out


def merge_entries(dataset_path, entries, section="buildings"):
    """Append imported entries to a dataset file, replacing matching ids."""
    with open(dataset_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    existing = {e["id"]: i for i, e in enumerate(raw.setdefault(section, []))}
    added = replaced = 0
    for e in entries:
        if e["id"] in existing:
            raw[section][existing[e["id"]]] = e
            replaced += 1
        else:
            raw[section].append(e)
            added += 1
    tmp = dataset_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(raw, f, ensure_ascii=False, indent=1)
    os.replace(tmp, dataset_path)
    return {"added": added, "replaced": replaced,
            "total": len(raw[section])}

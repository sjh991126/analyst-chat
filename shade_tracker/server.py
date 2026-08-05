"""Shade Tracker HK -- HTTP server. Standard library only, no dependencies.

Mirrors the deployment style of the chat server alongside it: one file, no
build step, `python server.py` and it is up. PORT is read from the
environment so the free tiers on Render / Railway / Fly can inject it.

    python server.py                 # http://127.0.0.1:8778
    PORT=8080 python server.py

Endpoints are documented in README.md; /api/meta lists them at runtime too.
"""
import json
import math
import os
import posixpath
import traceback
import urllib.parse
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import geo
import heat
import hkdata
import routing
import shade as shade_mod
import solar
import weather

PORT = int(os.environ.get("PORT", "8778"))
DATASET_PATH = os.environ.get("SHADE_DATASET", hkdata.DEFAULT_DATASET)
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
LIVE_WEATHER = os.environ.get("SHADE_LIVE_WEATHER", "1") not in ("0", "false")
ALLOW_IMPORT = os.environ.get("SHADE_ALLOW_IMPORT", "0") in ("1", "true")

DATASET = hkdata.load(DATASET_PATH)
WEATHER = weather.WeatherService(enabled=LIVE_WEATHER)

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".webmanifest": "application/manifest+json",
}


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def parse_time(value, default=None):
    """Accept ISO-ish local times; fall back to now in Hong Kong."""
    if not value:
        return default or hk_now()
    value = value.strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M",
                "%Y-%m-%d", "%H:%M"):
        try:
            parsed = datetime.strptime(value, fmt)
        except ValueError:
            continue
        if fmt == "%H:%M":
            today = hk_now()
            return today.replace(hour=parsed.hour, minute=parsed.minute,
                                 second=0, microsecond=0)
        return parsed
    raise ValueError("unparseable time: %r" % value)


def hk_now():
    """Current Hong Kong wall-clock time, regardless of server locale.

    Hong Kong is a fixed UTC+8 with no daylight saving (abolished 1980), so
    this is just an offset -- no zone database needed.
    """
    return datetime.utcnow() + timedelta(hours=solar.HKT_OFFSET_HOURS)


def parse_float(qs, key, default=None):
    raw = qs.get(key, [None])[0]
    if raw in (None, ""):
        if default is None:
            raise ValueError("missing parameter: %s" % key)
        return default
    return float(raw)


def parse_point(qs, prefix=""):
    return (parse_float(qs, prefix + "lat"), parse_float(qs, prefix + "lon"))


def resolve_endpoint(qs, prefix):
    """A route endpoint given either as lat/lon or as a place id."""
    pid = qs.get(prefix, [None])[0]
    if pid:
        place = DATASET.place(pid)
        if place is None:
            raise ValueError("unknown place: %r" % pid)
        return place["lat"], place["lon"], place["name"]
    lat = parse_float(qs, prefix + "_lat")
    lon = parse_float(qs, prefix + "_lon")
    return lat, lon, "%.5f, %.5f" % (lat, lon)


def ambient(when):
    """Ambient conditions for the heat model: live if possible, else normal."""
    summary = WEATHER.summary(when)
    cur = summary["current"]
    temp = cur.get("temperature")
    rh = cur.get("humidity")
    if not isinstance(temp, (int, float)):
        temp = weather.NORMALS[when.month]["temp"]
    if not isinstance(rh, (int, float)):
        rh = weather.NORMALS[when.month]["rh"]
    return float(temp), float(rh), summary


# --------------------------------------------------------------------------
# endpoint implementations
# --------------------------------------------------------------------------
def api_meta():
    return {
        "app": "Shade Tracker HK",
        "dataset": DATASET.meta,
        "stats": DATASET.stats(),
        "districts": DATASET.districts,
        "places": DATASET.places,
        "heat_shelters": DATASET.heat_shelters,
        "now": hk_now().strftime("%Y-%m-%dT%H:%M:%S"),
        "timezone": "Asia/Hong_Kong (UTC+8, no DST)",
        # The client renders in the same local metre frame the engine uses, so
        # it needs the constants rather than a second projection of its own.
        "projection": {
            "origin_lat": geo.ORIGIN_LAT, "origin_lon": geo.ORIGIN_LON,
            "m_per_deg_lat": geo._M_PER_DEG_LAT,
            "m_per_deg_lon": geo._M_PER_DEG_LON,
        },
        "live_weather": LIVE_WEATHER,
        "import_enabled": ALLOW_IMPORT,
        "endpoints": [
            "/api/meta", "/api/sun", "/api/sunpath", "/api/shade",
            "/api/shadows", "/api/geometry", "/api/network", "/api/timeline",
            "/api/streetside", "/api/route", "/api/isochrone", "/api/lookahead",
            "/api/weather", "/api/search", "/api/heat", "/api/import",
        ],
    }


def api_sun(qs):
    lat, lon = parse_point(qs)
    when = parse_time(qs.get("t", [None])[0])
    day = when.date()
    pos = solar.solar_position(when, lat, lon)
    times = solar.sun_times(day, lat, lon)
    ratio = solar.shadow_length_ratio(pos["altitude"])
    north = solar.sun_is_north_at_noon(day, lat, lon)
    first, second = solar.zenith_passage_days(day.year, lat, lon)

    # Below roughly 0.15 the facades of even a tall tower throw a shadow
    # narrower than the pavement, so street-level shade has to come from
    # something overhead instead. In Hong Kong that happens every clear day
    # from late May to early August.
    facade_useless = 0.0 < ratio < 0.15
    return {
        "at": when.strftime("%Y-%m-%dT%H:%M"),
        "position": {k: round(v, 3) for k, v in pos.items()},
        "shadow": {
            "bearing": round(solar.shadow_bearing(pos["azimuth"]), 1),
            "length_per_metre_height": (None if math.isinf(ratio)
                                        else round(ratio, 3)),
            "facades_ineffective": facade_useless,
            "note": ("The sun is too high for building facades to shade the "
                     "street — only awnings, arcades, footbridges and tree "
                     "crowns work right now." if facade_useless else None),
        },
        "times": {k: (v.strftime("%H:%M") if hasattr(v, "strftime") else v)
                  for k, v in times.items()},
        "hong_kong": {
            "sun_north_of_zenith_at_noon": north,
            "zenith_passage_days": [str(first) if first else None,
                                    str(second) if second else None],
            "shaded_side_of_east_west_street": (
                "north" if north else "south (while the sun is in the "
                                       "southern sky)"),
            "solar_noon_never_at_12": times["solar_noon"].strftime("%H:%M"),
        },
    }


def api_sunpath(qs):
    """Sun angles across a whole day, so the client can scrub time offline.

    One request replaces one-per-frame polling while the user drags the time
    slider: the client interpolates between samples and reprojects shadows
    itself, which is what makes scrubbing feel instant.
    """
    lat, lon = parse_point(qs)
    raw = qs.get("date", [None])[0]
    day = parse_time(raw).date() if raw else hk_now().date()
    step = int(parse_float(qs, "step", 5))
    step = max(1, min(60, step))

    samples = []
    start = datetime(day.year, day.month, day.day)
    t = start
    end = start + timedelta(days=1)
    while t <= end:
        pos = solar.solar_position(t, lat, lon)
        # Minutes since the day started, so the final sample reads 1440
        # rather than wrapping to 0 and breaking monotonic interpolation.
        samples.append([int((t - start).total_seconds() // 60),
                        round(pos["altitude"], 3), round(pos["azimuth"], 3)])
        t += timedelta(minutes=step)
    times = solar.sun_times(day, lat, lon)
    return {
        "date": str(day), "step": step, "samples": samples,
        "times": {k: (v.strftime("%H:%M") if hasattr(v, "strftime") else v)
                  for k, v in times.items()},
        "sun_north_of_zenith_at_noon": solar.sun_is_north_at_noon(day, lat, lon),
    }


def api_shade(qs):
    lat, lon = parse_point(qs)
    when = parse_time(qs.get("t", [None])[0])
    ground = parse_float(qs, "ground", 0.0)
    result = DATASET.model.sample(lat, lon, when, ground, want_svf=True)

    temp, rh, wsummary = ambient(when)
    wind = parse_float(qs, "wind", 1.2)
    svf = result.get("sky_view_factor", 1.0)
    now_heat = heat.hkhi(temp, rh, wind, result["sun"]["altitude"],
                         result["load"]["beam"], result["load"]["diffuse"],
                         svf, result["shade_fraction"])
    now_heat.update(heat.hsww_band(now_heat["hkhi"]))

    ghi = shade_mod.clear_sky_ghi(result["sun"]["altitude"])
    diffuse = ghi * shade_mod.HK_DIFFUSE_FRACTION
    benefit = heat.shade_benefit(temp, rh, wind, result["sun"]["altitude"],
                                 ghi - diffuse, diffuse)

    result["at"] = when.strftime("%Y-%m-%dT%H:%M")
    result["point"] = {"lat": lat, "lon": lon}
    result["heat"] = now_heat
    result["heat_note"] = ("Modelled for this spot from geometry and ambient "
                           "conditions. Not HKO's measured Hong Kong Heat "
                           "Index, and not a Labour Department warning.")
    result["shade_benefit"] = benefit
    result["conditions"] = {"temperature": temp, "humidity": rh,
                            "source": wsummary["current"]["source"],
                            "uv": wsummary.get("uv")}
    return result


def _bbox_from_qs(qs):
    raw = qs.get("bbox", [None])[0]
    if not raw:
        d = DATASET.district(qs.get("district", ["central"])[0]) \
            or DATASET.districts[0]
        cx, cy = geo.to_xy(d["lat"], d["lon"])
        half = d.get("span", 800) / 2.0
        return (cx - half, cy - half, cx + half, cy + half)
    s, w, n, e = [float(v) for v in raw.split(",")]
    x0, y0 = geo.to_xy(s, w)
    x1, y1 = geo.to_xy(n, e)
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def _poly_latlon(poly):
    return [[round(v, 6) for v in geo.to_latlon(x, y)] for x, y in poly]


def api_shadows(qs):
    when = parse_time(qs.get("t", [None])[0])
    box = _bbox_from_qs(qs)
    centre = geo.to_latlon((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
    result = DATASET.model.shadow_geometry(when, box, centre[0], centre[1])
    return {
        "at": when.strftime("%Y-%m-%dT%H:%M"),
        "sun": {k: round(v, 3) for k, v in result["sun"].items()},
        "reason": result["reason"],
        "shapes": [{
            "id": s["id"], "name": s["name"], "kind": s["kind"],
            "height": s["height"], "length": s["length"],
            "opacity": s["opacity"],
            "pieces": [_poly_latlon(p) for p in s["pieces"]],
        } for s in result["shapes"]],
    }


def api_geometry(qs):
    # ?all=1 returns the whole city in one payload (~150 polygons, well under
    # 1 MB). The client uses this so panning anywhere on the map always has
    # content — per-district fetching left blank voids beyond the district
    # edge, which read as "the app is broken" rather than "keep dragging".
    if qs.get("all", ["0"])[0] in ("1", "true"):
        obstacles = DATASET.model.obstacles
        covers = DATASET.model.covers
    else:
        box = _bbox_from_qs(qs)
        obstacles = DATASET.model.obstacles_in_bbox(box)
        covers = DATASET.model.covers_in_bbox(box)
    return {
        "water": [{
            "id": w["id"], "name": w["name"],
            "label_at": w.get("label_at"),
            "poly": _poly_latlon(w["poly"]),
            "poly_m": [[round(x, 1), round(y, 1)] for x, y in w["poly"]],
        } for w in DATASET.water],
        "obstacles": [{
            "id": o.id, "name": o.name, "kind": o.kind, "height": o.height,
            "base": o.base, "opacity": o.opacity, "district": o.district,
            "poly": _poly_latlon(o.poly),
            "poly_m": [[round(x, 1), round(y, 1)] for x, y in o.poly],
        } for o in obstacles],
        "covers": [{
            "id": c.id, "name": c.name, "kind": c.kind, "indoor": c.indoor,
            "aircon": c.aircon, "hours": c.hours, "note": c.note,
            "poly": _poly_latlon(c.poly),
            "poly_m": [[round(x, 1), round(y, 1)] for x, y in c.poly],
        } for c in covers],
        "peaks": [{"id": p.id, "name": p.name, "elevation": p.elevation,
                   "lat": geo.to_latlon(*p.xy)[0],
                   "lon": geo.to_latlon(*p.xy)[1]}
                  for p in DATASET.model.peaks],
    }


def api_network(qs):
    when = parse_time(qs.get("t", [None])[0])
    want_shade = qs.get("shade", ["0"])[0] in ("1", "true")
    cache = routing._ShadeCache(DATASET.model, DATASET) if want_shade else None
    edges = []
    for e in DATASET.edges:
        a, b = DATASET.nodes[e["a"]], DATASET.nodes[e["b"]]
        item = {
            "id": e["id"], "name": e["name"], "kind": e["kind"],
            "covered": e["covered"], "indoor": e["indoor"],
            "aircon": e["aircon"], "level": e["level"],
            "length": round(e["length"], 1),
            "a": [round(a["lat"], 6), round(a["lon"], 6)],
            "b": [round(b["lat"], 6), round(b["lon"], 6)],
        }
        if cache is not None:
            item["lit"] = round(cache.exposure(e, when), 3)
        edges.append(item)
    return {"edges": edges, "node_count": len(DATASET.nodes),
            "at": when.strftime("%Y-%m-%dT%H:%M")}


def api_timeline(qs):
    lat, lon = parse_point(qs)
    raw = qs.get("date", [None])[0]
    day = parse_time(raw).date() if raw else hk_now().date()
    step = int(parse_float(qs, "step", 10))
    result = DATASET.model.timeline(lat, lon, day, max(2, min(60, step)))
    result["point"] = {"lat": lat, "lon": lon}
    result["date"] = str(day)
    return result


def api_streetside(qs):
    a_lat, a_lon = parse_point(qs, "a_")
    b_lat, b_lon = parse_point(qs, "b_")
    when = parse_time(qs.get("t", [None])[0])
    width = parse_float(qs, "width", 14.0)
    out = DATASET.model.street_side(a_lat, a_lon, b_lat, b_lon, when, width)
    out["at"] = when.strftime("%Y-%m-%dT%H:%M")
    return out


def api_route(qs):
    a_lat, a_lon, a_name = resolve_endpoint(qs, "from")
    b_lat, b_lon, b_name = resolve_endpoint(qs, "to")
    when = parse_time(qs.get("t", [None])[0])
    start = DATASET.nearest_node(a_lat, a_lon)
    goal = DATASET.nearest_node(b_lat, b_lon)
    if start is None or goal is None:
        raise routing.RouteError(
            "one of those points is outside the mapped walking network")

    prefs = qs.get("pref", [None])[0]
    if prefs:
        options = routing.compare(DATASET, start, goal, when,
                                  (float(prefs),))
    else:
        options = routing.compare(DATASET, start, goal, when)
    if not options:
        raise routing.RouteError("no route found")

    temp, rh, wsummary = ambient(when)
    for opt in options:
        opt["heat_note"] = None
    return {
        "at": when.strftime("%Y-%m-%dT%H:%M"),
        "from": {"lat": a_lat, "lon": a_lon, "name": a_name},
        "to": {"lat": b_lat, "lon": b_lon, "name": b_name},
        "routes": options,
        "conditions": {"temperature": temp, "humidity": rh,
                       "source": wsummary["current"]["source"],
                       "uv": wsummary.get("uv"),
                       "advice": wsummary.get("advice")},
    }


def api_isochrone(qs):
    lat, lon, _ = resolve_endpoint(qs, "from")
    when = parse_time(qs.get("t", [None])[0])
    origin = DATASET.nearest_node(lat, lon)
    if origin is None:
        raise routing.RouteError("that point is outside the walking network")
    max_s = int(parse_float(qs, "max_seconds", 600))
    pref = parse_float(qs, "pref", 1.0)
    return routing.isochrone(DATASET, origin, when, pref,
                             max(60, min(2400, max_s)))


def api_lookahead(qs):
    """Live shade radar for a moving user.

    Given a position and (optionally) a heading, reports the shade state
    here, samples the next 200 m along the heading, and turns transitions
    into alert-ready events — "sun for 120 m starting in 30 m" — plus the
    nearest covered walkway and which way it is. This is the endpoint the
    follow-me mode polls as the user walks; it must stay cheap, so it uses
    the scalar shade test rather than the full spot report.
    """
    lat, lon = parse_point(qs)
    when = parse_time(qs.get("t", [None])[0])
    heading = qs.get("heading", [None])[0]
    heading = float(heading) if heading not in (None, "") else None

    xy = geo.to_xy(lat, lon)
    sun = solar.solar_position(when, lat, lon)

    def state_at(pt):
        cover = DATASET.model.cover_at(pt, when)
        if cover is not None:
            return "cover", 1.0, cover
        if sun["altitude"] <= 0:
            return "night", 1.0, None
        frac = DATASET.model.shade_fraction_at(pt, when, sun)
        if frac >= 0.999:
            return "shade", frac, None
        if frac > 0.0:
            return "canopy", frac, None
        return "sun", 0.0, None

    here_state, here_frac, here_cover = state_at(xy)

    STEP, REACH = 25.0, 200.0
    ahead, events = [], []
    if heading is not None and sun["altitude"] > 0:
        hx = math.sin(math.radians(heading))
        hy = math.cos(math.radians(heading))
        samples = []
        d = STEP
        while d <= REACH:
            pt = (xy[0] + hx * d, xy[1] + hy * d)
            st, frac, _ = state_at(pt)
            samples.append({"d": round(d), "state": st,
                            "shade_fraction": round(frac, 2)})
            d += STEP
        ahead = samples

        # First transition into sun (the alert people want) and into shade
        # (the relief worth telling them about).
        exposed = here_state in ("sun", "canopy") and here_frac < 0.5
        run_start = None
        for s in samples:
            s_exposed = s["state"] in ("sun", "canopy") and s["shade_fraction"] < 0.5
            if s_exposed and not exposed and run_start is None:
                run_start = s["d"]
            if run_start is not None and not s_exposed:
                events.append({"type": "sun_ahead", "at_m": run_start,
                               "length_m": s["d"] - run_start})
                run_start = None
                break
        if run_start is not None:
            events.append({"type": "sun_ahead", "at_m": run_start,
                           "length_m": round(REACH - run_start) or int(STEP),
                           "open_ended": True})
        if exposed:
            for s in samples:
                if s["state"] in ("shade", "cover") or s["shade_fraction"] >= 0.5:
                    events.append({"type": "shade_ahead", "at_m": s["d"],
                                   "state": s["state"]})
                    break

    # Nearest covered stretch of the walking network, as a walkable target.
    best = None
    for e in DATASET.edges:
        if not e["covered"]:
            continue
        a = DATASET.nodes[e["a"]]["xy"]
        b = DATASET.nodes[e["b"]]["xy"]
        dist, q = geo.point_to_segment(xy, a, b)
        if best is None or dist < best[0]:
            best = (dist, q, e)
    nearest_cover = None
    if best is not None:
        dist, q, e = best
        cover = DATASET.cover_by_id.get(e["cover_id"])
        bearing_to = geo.bearing_xy(xy, q)
        nearest_cover = {
            "name": e["name"],
            "kind": e["kind"],
            "aircon": e["aircon"],
            "distance_m": round(dist),
            "bearing": round(bearing_to, 1),
            "open_now": cover.open_at(when) if cover else True,
            "at": list(geo.to_latlon(*q)),
        }

    return {
        "at": when.strftime("%Y-%m-%dT%H:%M"),
        "here": {"state": here_state, "shade_fraction": round(here_frac, 2),
                 "cover": here_cover.name if here_cover else None},
        "sun": {"altitude": round(sun["altitude"], 1),
                "azimuth": round(sun["azimuth"], 1)},
        "heading": heading,
        "ahead": ahead,
        "events": events,
        "nearest_cover": nearest_cover,
    }


def api_weather(qs):
    when = parse_time(qs.get("t", [None])[0])
    return WEATHER.summary(when)


def api_heat(qs):
    when = parse_time(qs.get("t", [None])[0])
    lat, lon = parse_point(qs)
    temp, rh, wsummary = ambient(when)
    temp = parse_float(qs, "temp", temp)
    rh = parse_float(qs, "rh", rh)
    wind = parse_float(qs, "wind", 1.2)
    pos = solar.solar_position(when, lat, lon)
    ghi = shade_mod.clear_sky_ghi(pos["altitude"])
    diffuse = ghi * shade_mod.HK_DIFFUSE_FRACTION
    out = heat.shade_benefit(temp, rh, wind, pos["altitude"], ghi - diffuse,
                             diffuse)
    out["inputs"] = {"temperature": temp, "humidity": rh, "wind": wind,
                     "altitude": round(pos["altitude"], 2),
                     "source": wsummary["current"]["source"]}
    out["disclaimer"] = (
        "Modelled from geometry and ambient conditions. Official Hong Kong "
        "Heat Index readings come from HKO stations, and Heat Stress at Work "
        "Warnings are issued by the Labour Department.")
    return out


def api_search(qs):
    return {"results": DATASET.search_places(qs.get("q", [""])[0])}


def api_import(body):
    """Ingest authoritative building polygons and rebuild the model."""
    global DATASET
    if not ALLOW_IMPORT:
        raise PermissionError(
            "import is disabled; start with SHADE_ALLOW_IMPORT=1 to enable")
    gj = body.get("geojson") or body
    entries = hkdata.geojson_to_entries(
        gj, default_height=float(body.get("default_height", 30.0)))
    if not entries:
        return {"ok": False, "why": "no polygon features found"}
    if body.get("dry_run"):
        return {"ok": True, "dry_run": True, "would_add": len(entries),
                "sample": entries[:3]}
    stats = hkdata.merge_entries(DATASET_PATH, entries)
    DATASET = hkdata.load(DATASET_PATH)
    return {"ok": True, "imported": stats, "stats": DATASET.stats()}


# --------------------------------------------------------------------------
# HTTP plumbing
# --------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "ShadeTrackerHK/1.0"

    def log_message(self, *args):
        pass

    def _send(self, code, body, content_type):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False, default=str),
                   "application/json; charset=utf-8")

    def _static(self, path):
        rel = posixpath.normpath(path.lstrip("/")) or "index.html"
        if rel.startswith(".."):
            return self._json(403, {"error": "forbidden"})
        full = os.path.join(STATIC_DIR, rel)
        if os.path.isdir(full):
            full = os.path.join(full, "index.html")
        if not os.path.isfile(full):
            return self._json(404, {"error": "not_found", "path": path})
        ext = os.path.splitext(full)[1].lower()
        with open(full, "rb") as f:
            self._send(200, f.read(),
                       CONTENT_TYPES.get(ext, "application/octet-stream"))

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        route_path = parsed.path

        try:
            if route_path == "/ping":
                return self._json(200, {"ok": True, "service": "shade-tracker-hk"})
            if route_path == "/api/meta":
                return self._json(200, api_meta())
            if route_path == "/api/sun":
                return self._json(200, api_sun(qs))
            if route_path == "/api/sunpath":
                return self._json(200, api_sunpath(qs))
            if route_path == "/api/shade":
                return self._json(200, api_shade(qs))
            if route_path == "/api/shadows":
                return self._json(200, api_shadows(qs))
            if route_path == "/api/geometry":
                return self._json(200, api_geometry(qs))
            if route_path == "/api/network":
                return self._json(200, api_network(qs))
            if route_path == "/api/timeline":
                return self._json(200, api_timeline(qs))
            if route_path == "/api/streetside":
                return self._json(200, api_streetside(qs))
            if route_path == "/api/route":
                return self._json(200, api_route(qs))
            if route_path == "/api/isochrone":
                return self._json(200, api_isochrone(qs))
            if route_path == "/api/lookahead":
                return self._json(200, api_lookahead(qs))
            if route_path == "/api/weather":
                return self._json(200, api_weather(qs))
            if route_path == "/api/heat":
                return self._json(200, api_heat(qs))
            if route_path == "/api/search":
                return self._json(200, api_search(qs))
            if route_path.startswith("/api/"):
                return self._json(404, {"error": "unknown_endpoint"})
            return self._static(route_path)
        except routing.RouteError as exc:
            return self._json(422, {"error": "no_route", "detail": str(exc)})
        except (ValueError, KeyError) as exc:
            return self._json(400, {"error": "bad_request", "detail": str(exc)})
        except Exception as exc:                       # noqa: BLE001
            traceback.print_exc()
            return self._json(500, {"error": "server_error", "detail": str(exc)})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) \
                if length else {}
        except (ValueError, UnicodeDecodeError):
            return self._json(400, {"error": "bad_json"})
        try:
            if parsed.path == "/api/import":
                return self._json(200, api_import(body))
            return self._json(404, {"error": "unknown_endpoint"})
        except PermissionError as exc:
            return self._json(403, {"error": "forbidden", "detail": str(exc)})
        except Exception as exc:                       # noqa: BLE001
            traceback.print_exc()
            return self._json(500, {"error": "server_error", "detail": str(exc)})


def main():
    stats = DATASET.stats()
    print("Shade Tracker HK on 0.0.0.0:%d" % PORT)
    print("  dataset: %s" % DATASET_PATH)
    print("  %d buildings, %d block pieces, %d canopy, %d covers, "
          "%d peaks" % (stats["buildings"], stats["blocks"], stats["canopy"],
                        stats["covers"], stats["peaks"]))
    print("  network: %d nodes / %d edges, %.1f km of which %.1f km covered"
          % (stats["nodes"], stats["edges"], stats["network_metres"] / 1000.0,
             stats["covered_metres"] / 1000.0))
    print("  live weather: %s" % ("on" if LIVE_WEATHER else "off"))
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

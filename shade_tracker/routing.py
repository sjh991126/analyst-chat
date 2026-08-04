"""Shade-aware pedestrian routing.

Ordinary walking directions minimise distance. This minimises a blend of
distance and accumulated sun, so the router will happily add two minutes to
put you under the Central Elevated Walkway instead of across an open plaza.

Routing is *time-dependent*: the cost of an edge is evaluated at the moment
you would actually reach it, not at departure. On a twenty-minute walk in
late afternoon that matters -- the far end of the route is meaningfully
later, and in Hong Kong's summer the shadow pattern near solar noon rotates
fast enough that a leg shaded at 12:20 is lit at 12:40.

The blend is one knob, `preference`:
    0.0  fastest -- ignore sun entirely
    0.5  balanced
    1.0  coolest -- accept a long detour to stay out of the sun
"""
import heapq
import math
from datetime import timedelta

import geo
import shade as shade_mod
import solar
from hkdata import KIND_EFFORT, LEVEL_CHANGE_PENALTY_M

WALK_SPEED_MPS = 1.25            # ~4.5 km/h, typical Hong Kong pavement pace
SUN_PENALTY = 2.2                # metres of detour worth avoiding one sunlit metre
TIME_BUCKET_MINUTES = 10         # shade cache granularity
EDGE_SAMPLES_PER_100M = 4


class RouteError(Exception):
    pass


class _ShadeCache:
    """Memoises edge sun exposure per (edge, ten-minute bucket)."""

    def __init__(self, model, dataset):
        self.model = model
        self.dataset = dataset
        self._cache = {}

    def exposure(self, edge, dt):
        """Mean lit fraction along an edge, 0 (fully shaded) to 1 (open sun)."""
        bucket = (dt.toordinal(),
                  (dt.hour * 60 + dt.minute) // TIME_BUCKET_MINUTES)
        key = (edge["id"], bucket)
        hit = self._cache.get(key)
        if hit is not None:
            return hit

        if edge["covered"]:
            val = 0.0
        else:
            a = self.dataset.nodes[edge["a"]]["xy"]
            b = self.dataset.nodes[edge["b"]]["xy"]
            lat, lon = self.dataset.nodes[edge["a"]]["lat"], \
                self.dataset.nodes[edge["a"]]["lon"]
            sun = solar.solar_position(dt, lat, lon)
            if sun["altitude"] <= 0.0:
                val = 0.0
            else:
                n = max(2, min(12, int(edge["length"] / 100.0
                                       * EDGE_SAMPLES_PER_100M) + 2))
                total = 0.0
                for i in range(n + 1):
                    p = geo.interpolate(a, b, i / n)
                    total += self.model.shade_fraction_at(p, dt, sun)
                val = 1.0 - total / (n + 1)
        self._cache[key] = val
        return val


def _edge_open(edge, dt):
    lo, hi = edge["hours"]
    h = dt.hour + dt.minute / 60.0
    if lo <= 0 and hi >= 24:
        return True
    if lo <= hi:
        return lo <= h < hi
    return h >= lo or h < hi


def _effort(edge):
    return KIND_EFFORT.get(edge["kind"], 1.0)


def route(dataset, start_node, goal_node, depart, preference=0.5,
          avoid_closed=True):
    """A* from start to goal, blending distance against sun exposure."""
    if start_node is None or goal_node is None:
        raise RouteError("no walkable node near one of the endpoints")
    if start_node == goal_node:
        raise RouteError("start and destination are the same place")

    cache = _ShadeCache(dataset.model, dataset)
    goal_xy = dataset.nodes[goal_node]["xy"]
    min_effort = min(KIND_EFFORT.values())

    def heuristic(nid):
        # Admissible: no edge can ever cost less than its length times the
        # cheapest effort multiplier, and the sun term is non-negative.
        return geo.dist(dataset.nodes[nid]["xy"], goal_xy) * min_effort

    start_state = (start_node, None)
    g = {start_state: 0.0}
    elapsed = {start_state: 0.0}
    came = {}
    open_heap = [(heuristic(start_node), 0.0, start_state)]
    seen = set()

    while open_heap:
        _, gcost, state = heapq.heappop(open_heap)
        if state in seen:
            continue
        seen.add(state)
        nid, prev_level = state
        if nid == goal_node:
            return _build(dataset, came, state, depart, cache, preference)

        now = depart + timedelta(seconds=elapsed[state])
        for edge in dataset.adjacency.get(nid, ()):
            other = edge["b"] if edge["a"] == nid else edge["a"]
            nxt = (other, edge["level"])
            if nxt in seen:
                continue
            if avoid_closed and not _edge_open(edge, now):
                continue

            lit = cache.exposure(edge, now)
            cost = edge["length"] * _effort(edge) * (
                1.0 + preference * SUN_PENALTY * lit)
            if prev_level is not None and edge["level"] != prev_level:
                cost += LEVEL_CHANGE_PENALTY_M
            new_g = gcost + cost
            if new_g < g.get(nxt, float("inf")):
                g[nxt] = new_g
                elapsed[nxt] = elapsed[state] + edge["length"] / WALK_SPEED_MPS
                came[nxt] = (state, edge)
                heapq.heappush(open_heap,
                               (new_g + heuristic(other), new_g, nxt))

    raise RouteError("no route found between those points")


def _build(dataset, came, end_state, depart, cache, preference):
    """Walk the predecessor chain back and describe the result."""
    chain = []
    state = end_state
    while state in came:
        prev, edge = came[state]
        chain.append((prev, edge, state))
        state = prev
    chain.reverse()
    if not chain:
        raise RouteError("empty route")

    legs = []
    t = 0.0
    total_len = 0.0
    sun_metres = 0.0
    dose = 0.0
    for prev, edge, nxt in chain:
        now = depart + timedelta(seconds=t)
        lit = cache.exposure(edge, now)
        a = dataset.nodes[prev[0]]
        b = dataset.nodes[nxt[0]]
        seconds = edge["length"] / WALK_SPEED_MPS
        sun = solar.solar_position(now, a["lat"], a["lon"])
        svf = 0.02 if edge["indoor"] else (0.18 if edge["covered"] else 0.7)
        load = shade_mod.solar_load(sun["altitude"], 1.0 - lit, svf)
        leg_dose = (load["beam"] + load["diffuse"]) * seconds

        legs.append({
            "from": [a["lat"], a["lon"]],
            "to": [b["lat"], b["lon"]],
            "name": edge["name"],
            "kind": edge["kind"],
            "length": round(edge["length"], 1),
            "seconds": round(seconds),
            "at": now.strftime("%H:%M"),
            "lit_fraction": round(lit, 3),
            "shade_fraction": round(1.0 - lit, 3),
            "covered": edge["covered"],
            "indoor": edge["indoor"],
            "aircon": edge["aircon"],
            "cover_id": edge["cover_id"],
            "level": edge["level"],
            "note": edge["note"],
            "dose": round(leg_dose / 1000.0, 1),      # kJ/m^2
        })
        t += seconds
        total_len += edge["length"]
        sun_metres += edge["length"] * lit
        dose += leg_dose

    coords = [legs[0]["from"]] + [leg["to"] for leg in legs]
    covered_m = sum(leg["length"] for leg in legs if leg["covered"])
    return {
        "preference": preference,
        "coords": coords,
        "legs": _merge_legs(legs),
        "distance": round(total_len),
        "seconds": round(t),
        "minutes": round(t / 60.0, 1),
        "arrive": (depart + timedelta(seconds=t)).strftime("%H:%M"),
        "shade_share": round(1.0 - sun_metres / total_len, 3) if total_len else 1.0,
        "sunlit_metres": round(sun_metres),
        "covered_metres": round(covered_m),
        "covered_share": round(covered_m / total_len, 3) if total_len else 0.0,
        "dose_kj": round(dose / 1000.0, 1),
        "aircon_metres": round(sum(leg["length"] for leg in legs
                                   if leg["aircon"])),
    }


def _merge_legs(legs):
    """Collapse consecutive legs that share a name and shade character."""
    out = []
    for leg in legs:
        prev = out[-1] if out else None
        same = (prev and prev["name"] == leg["name"]
                and prev["covered"] == leg["covered"]
                and abs(prev["lit_fraction"] - leg["lit_fraction"]) < 0.2)
        if same:
            prev["length"] = round(prev["length"] + leg["length"], 1)
            prev["seconds"] += leg["seconds"]
            prev["dose"] = round(prev["dose"] + leg["dose"], 1)
            prev["to"] = leg["to"]
            prev["lit_fraction"] = round(
                (prev["lit_fraction"] + leg["lit_fraction"]) / 2.0, 3)
            prev["shade_fraction"] = round(1.0 - prev["lit_fraction"], 3)
        else:
            out.append(dict(leg))
    for leg in out:
        leg["instruction"] = _instruct(leg)
    return out


def _instruct(leg):
    minutes = max(1, round(leg["seconds"] / 60.0))
    where = leg["name"]
    if leg["indoor"]:
        how = "through %s%s" % (where, " (air-conditioned)" if leg["aircon"] else "")
    elif leg["covered"]:
        how = "under cover along %s" % where
    elif leg["lit_fraction"] < 0.25:
        how = "along %s, in building shadow" % where
    elif leg["lit_fraction"] > 0.75:
        how = "along %s — exposed, no cover here" % where
    else:
        how = "along %s, patchy shade" % where
    return "%d min %s (%d m)" % (minutes, how, round(leg["length"]))


def compare(dataset, start_node, goal_node, depart,
            preferences=(0.0, 0.5, 1.0)):
    """Fastest / balanced / coolest side by side, with the trade-off priced."""
    labels = {0.0: "fastest", 0.5: "balanced", 1.0: "coolest"}
    out = []
    seen_paths = {}
    for pref in preferences:
        try:
            r = route(dataset, start_node, goal_node, depart, pref)
        except RouteError:
            continue
        r["label"] = labels.get(pref, "pref %.1f" % pref)
        key = tuple(tuple(c) for c in r["coords"])
        r["same_as"] = seen_paths.get(key)
        seen_paths.setdefault(key, r["label"])
        out.append(r)

    if out:
        base = next((r for r in out if r["label"] == "fastest"), out[0])
        for r in out:
            r["extra_seconds"] = r["seconds"] - base["seconds"]
            r["extra_minutes"] = round((r["seconds"] - base["seconds"]) / 60.0, 1)
            r["extra_metres"] = r["distance"] - base["distance"]
            r["shade_gain"] = round(r["shade_share"] - base["shade_share"], 3)
            r["dose_saved_kj"] = round(base["dose_kj"] - r["dose_kj"], 1)
            r["dose_cut"] = (round(1.0 - r["dose_kj"] / base["dose_kj"], 3)
                             if base["dose_kj"] > 0 else 0.0)
    return out


def isochrone(dataset, origin_node, depart, preference=1.0, max_seconds=600,
              step=120):
    """How far you can get staying in shade, in bands of walking time.

    Answers the planning question rather than the navigation one: standing
    here at 14:00 in August, what is actually within reach without frying?
    """
    cache = _ShadeCache(dataset.model, dataset)
    best = {origin_node: (0.0, 0.0)}     # node -> (cost, seconds)
    heap = [(0.0, 0.0, origin_node, None)]
    reached = {}
    while heap:
        cost, secs, nid, level = heapq.heappop(heap)
        if secs > max_seconds:
            continue
        if nid in reached and reached[nid] <= secs:
            continue
        reached[nid] = secs
        now = depart + timedelta(seconds=secs)
        for edge in dataset.adjacency.get(nid, ()):
            if not _edge_open(edge, now):
                continue
            other = edge["b"] if edge["a"] == nid else edge["a"]
            lit = cache.exposure(edge, now)
            c = edge["length"] * _effort(edge) * (
                1.0 + preference * SUN_PENALTY * lit)
            if level is not None and edge["level"] != level:
                c += LEVEL_CHANGE_PENALTY_M
            ns = secs + edge["length"] / WALK_SPEED_MPS
            if ns > max_seconds:
                continue
            nc = cost + c
            if nc < best.get(other, (float("inf"),))[0]:
                best[other] = (nc, ns)
                heapq.heappush(heap, (nc, ns, other, edge["level"]))

    bands = []
    for upper in range(step, max_seconds + 1, step):
        pts = [[dataset.nodes[n]["lat"], dataset.nodes[n]["lon"]]
               for n, s in reached.items() if s <= upper]
        bands.append({"seconds": upper, "minutes": upper // 60,
                      "nodes": len(pts), "points": pts})
    return {"origin": origin_node, "bands": bands,
            "reachable": len(reached)}

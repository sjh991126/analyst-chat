"""Push hand-placed footprints off the street centrelines they overlap.

The bundled dataset is authored by hand, so a tower's centre is sometimes a
few tens of metres out and its footprint swallows the pavement beside it.
That is not a cosmetic problem: a street inside a footprint is reported as
permanently shaded, which is the app confidently giving the wrong answer to
the exact question it exists to answer.

This walks every street/promenade segment, finds the named buildings that
contain it, and shifts each offender perpendicular to that street by the
smallest amount that clears it plus a kerb margin. Blocks are skipped -- they
are meant to line streets and are handled by the cross-street gapping in
hkdata._expand_block.

    python tools/declash.py --check      # report only
    python tools/declash.py --apply      # rewrite data/hongkong.json
"""
import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import geo          # noqa: E402
import hkdata       # noqa: E402

KERB_MARGIN = 8.0        # metres of pavement to leave between wall and kerb
MAX_SHIFT = 60.0         # refuse to relocate a building further than this
SAMPLES = 9


def _conflicts(ds):
    """[(building_id, path_id, sample_xy)] for streets inside footprints."""
    out = []
    for e in ds.edges:
        if e["kind"] not in ("street", "promenade"):
            continue
        a, b = ds.nodes[e["a"]]["xy"], ds.nodes[e["b"]]["xy"]
        for i in range(1, SAMPLES):
            m = geo.interpolate(a, b, i / SAMPLES)
            box = (m[0], m[1], m[0], m[1])
            for ob in ds.model.obstacles_in_bbox(box):
                if ob.kind != "building":
                    continue
                if geo.point_in_poly(m, ob.poly):
                    out.append((ob.id, e["path_id"], m))
    return out


def _required_shift(poly, street_pts, kerb=KERB_MARGIN):
    """Vector that moves *poly* clear of a street centreline."""
    c = geo.centroid(poly)
    # Closest point on the street, and the outward direction from it.
    best_d, best_q = float("inf"), None
    for p, q in zip(street_pts, street_pts[1:]):
        d, pt = geo.point_to_segment(c, p, q)
        if d < best_d:
            best_d, best_q = d, pt
    if best_q is None:
        return (0.0, 0.0)
    dx, dy = c[0] - best_q[0], c[1] - best_q[1]
    norm = (dx * dx + dy * dy) ** 0.5
    if norm < 1e-6:
        # Centroid sits on the centreline; push along the street's normal.
        p, q = street_pts[0], street_pts[1]
        sx, sy = q[0] - p[0], q[1] - p[1]
        sn = (sx * sx + sy * sy) ** 0.5 or 1.0
        dx, dy, norm = -sy / sn, sx / sn, 1.0
    ux, uy = dx / norm, dy / norm

    # How far the footprint reaches back towards the street along -u.
    reach = max((c[0] - v[0]) * ux + (c[1] - v[1]) * uy for v in poly)
    need = reach + kerb - best_d
    if need <= 0.0:
        return (0.0, 0.0)
    return (ux * need, uy * need)


def run(path, apply_changes):
    ds = hkdata.load(path)
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f, object_pairs_hook=collections.OrderedDict)
    paths_by_id = {p["id"]: p for p in raw.get("paths", [])}
    by_id = {b["id"]: b for b in raw.get("buildings", [])}
    obstacles = {o.id: o for o in ds.model.obstacles}

    conflicts = _conflicts(ds)
    if not conflicts:
        print("no street/footprint conflicts")
        return 0

    grouped = collections.OrderedDict()
    for bid, pid, _ in conflicts:
        grouped.setdefault(bid, set()).add(pid)

    moved, refused = [], []
    for bid, pids in grouped.items():
        entry, ob = by_id.get(bid), obstacles.get(bid)
        if entry is None or ob is None:
            continue
        shift = (0.0, 0.0)
        for pid in sorted(pids):
            street = [geo.to_xy(la, lo)
                      for la, lo in paths_by_id[pid]["points"]]
            poly = [(x + shift[0], y + shift[1]) for x, y in ob.poly]
            s = _required_shift(poly, street)
            shift = (shift[0] + s[0], shift[1] + s[1])
        mag = (shift[0] ** 2 + shift[1] ** 2) ** 0.5
        if mag < 0.05:
            continue
        if mag > MAX_SHIFT:
            refused.append((bid, mag, sorted(pids)))
            continue

        shape = entry["shape"]
        if shape["type"] == "rect":
            x, y = geo.to_xy(shape["lat"], shape["lon"])
            lat, lon = geo.to_latlon(x + shift[0], y + shift[1])
            shape["lat"], shape["lon"] = round(lat, 5), round(lon, 5)
        elif shape["type"] == "poly":
            shape["coords"] = [list(geo.to_latlon(*(lambda p: (p[0] + shift[0],
                                                               p[1] + shift[1]))
                                                  (geo.to_xy(la, lo))))
                               for la, lo in shape["coords"]]
        else:
            refused.append((bid, mag, sorted(pids)))
            continue
        moved.append((bid, entry["name"], mag, sorted(pids)))

    for bid, name, mag, pids in moved:
        print("  move %-22s %5.1f m  (clear of %s)" % (bid, mag,
                                                       ", ".join(pids)))
    for bid, mag, pids in refused:
        print("  REFUSED %-19s would need %.0f m — check the source data (%s)"
              % (bid, mag, ", ".join(pids)))

    if apply_changes and moved:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(raw, f, ensure_ascii=False, indent=1)
            f.write("\n")
        os.replace(tmp, path)
        print("applied %d moves" % len(moved))
    elif not apply_changes:
        print("%d moves proposed (dry run)" % len(moved))
    return len(refused)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dataset", default=hkdata.DEFAULT_DATASET)
    ap.add_argument("--apply", action="store_true",
                    help="rewrite the dataset; without it this is a dry run")
    ap.add_argument("--check", action="store_true",
                    help="report only (the default; accepted for clarity)")
    ap.add_argument("--passes", type=int, default=6)
    args = ap.parse_args()

    for i in range(args.passes):
        print("pass %d" % (i + 1))
        before = len(_conflicts(hkdata.load(args.dataset)))
        run(args.dataset, args.apply)
        if not args.apply:
            break
        after = len(_conflicts(hkdata.load(args.dataset)))
        print("  conflict samples: %d -> %d" % (before, after))
        if after == 0:
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())

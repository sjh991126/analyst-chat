"""Local planar projection and polygon math. Standard library only.

Shade work happens at walking scale -- a few hundred metres -- so the whole
territory is flattened onto one local tangent plane in metres rather than
carrying a full map projection around. The frame is anchored at
(ORIGIN_LAT, ORIGIN_LON) with east/north axes in metres.

Scale error: the east-west scale is fixed at cos(ORIGIN_LAT). Across Hong
Kong's populated span (22.15 N Stanley to 22.56 N Sheung Shui) that costs at
most ~0.25%, i.e. under 3 m per kilometre. Building footprints in the bundled
dataset are nowhere near that accurate, so the projection is never the
limiting factor.
"""
import math

ORIGIN_LAT = 22.3500          # centroid of the covered districts
ORIGIN_LON = 114.1700

# WGS84 metres per degree at the origin latitude.
_M_PER_DEG_LAT = 111132.92 - 559.82 * math.cos(2 * math.radians(ORIGIN_LAT)) \
    + 1.175 * math.cos(4 * math.radians(ORIGIN_LAT))
_M_PER_DEG_LON = (111412.84 * math.cos(math.radians(ORIGIN_LAT))
                  - 93.5 * math.cos(3 * math.radians(ORIGIN_LAT)))


def to_xy(lat, lon):
    """(lat, lon) degrees -> (east, north) metres in the local frame."""
    return ((lon - ORIGIN_LON) * _M_PER_DEG_LON,
            (lat - ORIGIN_LAT) * _M_PER_DEG_LAT)


def to_latlon(x, y):
    """(east, north) metres -> (lat, lon) degrees."""
    return (y / _M_PER_DEG_LAT + ORIGIN_LAT,
            x / _M_PER_DEG_LON + ORIGIN_LON)


def haversine(lat1, lon1, lat2, lon2):
    """Great-circle distance in metres. Used for user-facing distances."""
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = (math.sin(dp / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def dist(a, b):
    """Planar distance between two (x, y) metre points."""
    return math.hypot(b[0] - a[0], b[1] - a[1])


def bearing_xy(a, b):
    """Compass bearing (deg clockwise from north) from point a to point b."""
    return math.degrees(math.atan2(b[0] - a[0], b[1] - a[1])) % 360.0


# --------------------------------------------------------------------------
# polygons -- all take a list of (x, y) tuples, implicitly closed
# --------------------------------------------------------------------------
def bbox(poly):
    xs = [p[0] for p in poly]
    ys = [p[1] for p in poly]
    return (min(xs), min(ys), max(xs), max(ys))


def bbox_union(a, b):
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def bbox_intersects(a, b):
    return not (a[2] < b[0] or b[2] < a[0] or a[3] < b[1] or b[3] < a[1])


def bbox_expand(b, m):
    return (b[0] - m, b[1] - m, b[2] + m, b[3] + m)


def centroid(poly):
    """Area centroid; falls back to the vertex mean for degenerate rings."""
    a = cx = cy = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        cross = x0 * y1 - x1 * y0
        a += cross
        cx += (x0 + x1) * cross
        cy += (y0 + y1) * cross
    if abs(a) < 1e-9:
        return (sum(p[0] for p in poly) / n, sum(p[1] for p in poly) / n)
    a *= 0.5
    return (cx / (6.0 * a), cy / (6.0 * a))


def area(poly):
    """Absolute polygon area in square metres."""
    a = 0.0
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        a += x0 * y1 - x1 * y0
    return abs(a) * 0.5


def point_in_poly(pt, poly):
    """Ray-casting test. Points exactly on an edge may fall either way."""
    x, y = pt
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y):
            xint = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < xint:
                inside = not inside
        j = i
    return inside


def _orient(a, b, c):
    v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    if v > 1e-12:
        return 1
    if v < -1e-12:
        return -1
    return 0


def _on_segment(a, b, c):
    """True when collinear point c lies within segment ab."""
    return (min(a[0], b[0]) - 1e-9 <= c[0] <= max(a[0], b[0]) + 1e-9
            and min(a[1], b[1]) - 1e-9 <= c[1] <= max(a[1], b[1]) + 1e-9)


def segments_intersect(p1, p2, p3, p4):
    """Proper or improper intersection of segments p1p2 and p3p4."""
    o1 = _orient(p1, p2, p3)
    o2 = _orient(p1, p2, p4)
    o3 = _orient(p3, p4, p1)
    o4 = _orient(p3, p4, p2)
    if o1 != o2 and o3 != o4:
        return True
    if o1 == 0 and _on_segment(p1, p2, p3):
        return True
    if o2 == 0 and _on_segment(p1, p2, p4):
        return True
    if o3 == 0 and _on_segment(p3, p4, p1):
        return True
    if o4 == 0 and _on_segment(p3, p4, p2):
        return True
    return False


def segment_hits_poly(a, b, poly):
    """True when segment ab touches or enters polygon *poly*.

    This is the primitive the shade test is built on: a ground point is
    shaded by a prism exactly when the segment of the sun-ward ray that sits
    below the prism's roofline crosses the prism's footprint.
    """
    if point_in_poly(a, poly) or point_in_poly(b, poly):
        return True
    n = len(poly)
    for i in range(n):
        if segments_intersect(a, b, poly[i], poly[(i + 1) % n]):
            return True
    return False


def translate(poly, dx, dy):
    return [(x + dx, y + dy) for x, y in poly]


def sweep_polygon(poly, dx, dy):
    """Polygons covering *poly* swept along the vector (dx, dy).

    Returns the footprint, its translate, and one quad per edge. Their union
    is the exact swept region for any simple polygon, convex or not. Kept as
    separate pieces because the renderer just overdraws them and the union
    of the fills is what the user sees -- no boolean geometry needed.
    """
    out = [list(poly), translate(poly, dx, dy)]
    n = len(poly)
    for i in range(n):
        x0, y0 = poly[i]
        x1, y1 = poly[(i + 1) % n]
        out.append([(x0, y0), (x1, y1),
                    (x1 + dx, y1 + dy), (x0 + dx, y0 + dy)])
    return out


def rect(cx, cy, width, depth, rotation_deg=0.0):
    """Axis-aligned-then-rotated rectangle, for describing block footprints.

    *rotation_deg* is the compass bearing of the rectangle's *width* axis,
    which is how Hong Kong street blocks are naturally described ("the long
    side runs 25 degrees off north, parallel to Des Voeux Road").
    """
    th = math.radians(rotation_deg)
    ux, uy = math.sin(th), math.cos(th)          # width axis
    vx, vy = math.cos(th), -math.sin(th)         # depth axis
    hw, hd = width / 2.0, depth / 2.0
    return [
        (cx - hw * ux - hd * vx, cy - hw * uy - hd * vy),
        (cx + hw * ux - hd * vx, cy + hw * uy - hd * vy),
        (cx + hw * ux + hd * vx, cy + hw * uy + hd * vy),
        (cx - hw * ux + hd * vx, cy - hw * uy + hd * vy),
    ]


def _vertex_normals(points):
    """Unit left-hand normals at each vertex of a polyline.

    "Left" is left of the direction of travel: heading north, that is west.
    Interior vertices use the chord through their neighbours so the offset
    stays smooth around a bend.
    """
    n = len(points)
    out = []
    for i in range(n):
        if i == 0:
            (ax, ay), (bx, by) = points[0], points[1]
        elif i == n - 1:
            (ax, ay), (bx, by) = points[-2], points[-1]
        else:
            (ax, ay), (bx, by) = points[i - 1], points[i + 1]
        dx, dy = bx - ax, by - ay
        ln = math.hypot(dx, dy) or 1.0
        out.append((-dy / ln, dx / ln))
    return out


def extend_polyline(points, cap):
    """Push the two end vertices outward along the polyline's own direction."""
    if cap <= 0.0 or len(points) < 2:
        return list(points)
    pts = list(points)
    for idx, (a, b) in ((0, (pts[1], pts[0])), (-1, (pts[-2], pts[-1]))):
        dx, dy = b[0] - a[0], b[1] - a[1]
        ln = math.hypot(dx, dy) or 1.0
        pts[idx] = (b[0] + dx / ln * cap, b[1] + dy / ln * cap)
    return pts


def offset_polyline(points, distance):
    """Shift a polyline sideways; positive distance moves it to the left.

    This is how block footprints are declared -- "the strip 32 m north of Des
    Voeux Road" -- so a street's own centreline can never end up inside the
    buildings that line it.
    """
    if abs(distance) < 1e-9:
        return list(points)
    normals = _vertex_normals(points)
    return [(p[0] + nx * distance, p[1] + ny * distance)
            for p, (nx, ny) in zip(points, normals)]


def corridor(points, width, cap=None):
    """A rectangle-ish ribbon around a polyline, as one simple polygon.

    Used for linear cover -- footbridge decks, arcades, tram shelters. The
    result is a simple polygon as long as the polyline does not double back
    sharply, which the bundled network data does not.

    *cap* extends the ribbon past its end vertices, defaulting to half the
    width. Without it the declared endpoints sit exactly on the polygon
    boundary, where containment tests are a coin flip -- and those endpoints
    are precisely the network nodes we ask "am I under cover here?" about.
    """
    if len(points) < 2:
        raise ValueError("corridor needs at least two points")
    h = width / 2.0
    points = extend_polyline(points, h if cap is None else cap)
    left, right = [], []
    n = len(points)
    for i in range(n):
        if i == 0:
            ax, ay = points[0]
            bx, by = points[1]
        elif i == n - 1:
            ax, ay = points[-2]
            bx, by = points[-1]
        else:
            ax, ay = points[i - 1]
            bx, by = points[i + 1]
        dx, dy = bx - ax, by - ay
        ln = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / ln * h, dx / ln * h
        px, py = points[i]
        left.append((px + nx, py + ny))
        right.append((px - nx, py - ny))
    return left + list(reversed(right))


def segment_intersection_point(p1, p2, p3, p4):
    """Where segments p1p2 and p3p4 cross, or None if they do not."""
    r = (p2[0] - p1[0], p2[1] - p1[1])
    s = (p4[0] - p3[0], p4[1] - p3[1])
    denom = r[0] * s[1] - r[1] * s[0]
    if abs(denom) < 1e-12:
        return None
    qp = (p3[0] - p1[0], p3[1] - p1[1])
    t = (qp[0] * s[1] - qp[1] * s[0]) / denom
    u = (qp[0] * r[1] - qp[1] * r[0]) / denom
    if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
        return (p1[0] + t * r[0], p1[1] + t * r[1])
    return None


def polyline_length(points):
    return sum(dist(a, b) for a, b in zip(points, points[1:]))


def project_on_polyline(points, p):
    """Arc-length position of the closest point on a polyline to p."""
    best_s, best_d, s = 0.0, float("inf"), 0.0
    for a, b in zip(points, points[1:]):
        d, q = point_to_segment(p, a, b)
        if d < best_d:
            best_d, best_s = d, s + dist(a, q)
        s += dist(a, b)
    return best_s


def slice_polyline(points, s0, s1):
    """The sub-polyline between two arc-length positions."""
    total = polyline_length(points)
    s0 = max(0.0, min(total, s0))
    s1 = max(0.0, min(total, s1))
    if s1 - s0 < 1e-6:
        return []
    out, s = [], 0.0
    for a, b in zip(points, points[1:]):
        seg = dist(a, b)
        if seg < 1e-9:
            continue
        a_s, b_s = s, s + seg
        if b_s >= s0 and a_s <= s1:
            lo = max(s0, a_s)
            hi = min(s1, b_s)
            p_lo = interpolate(a, b, (lo - a_s) / seg)
            p_hi = interpolate(a, b, (hi - a_s) / seg)
            if not out or dist(out[-1], p_lo) > 1e-6:
                out.append(p_lo)
            out.append(p_hi)
        s = b_s
    return out if len(out) >= 2 else []


def point_to_segment(p, a, b):
    """Distance from p to segment ab, and the closest point on it."""
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    if L2 < 1e-12:
        return dist(p, a), a
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    q = (ax + t * dx, ay + t * dy)
    return dist(p, q), q


def interpolate(a, b, t):
    return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)

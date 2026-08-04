"""The shade engine: who is blocking the sun, and how much does it matter.

Three things cast shade in this model, and Hong Kong needs all three:

  buildings  opaque prisms (footprint + roof height + base elevation).
             Cast a hard directional shadow.
  canopy     tree groups. Cast a directional shadow that leaks -- a broadleaf
             banyan blocks ~85% of the beam, a young roadside tree ~50%.
  cover      overhead structure you walk *under*: footbridge decks, podium
             arcades, mall interiors, MTR subways, the Mid-Levels Escalator.
             Blocks the beam from every direction, so it is a containment
             test rather than a projection.

A ground point is shaded by a prism exactly when the sun-ward ray, over the
stretch where it is still below the prism's roofline, crosses that prism's
footprint. That is a segment-versus-polygon test -- exact for non-convex
footprints, and it handles Hong Kong's sloping ground because the ray's
height is measured against each prism's own base elevation.

Shade is not binary. Standing in a tower's shadow on a clear Hong Kong
afternoon you still take a few hundred watts per square metre of diffuse
skylight, and how much depends on how much sky the street canyon leaves you.
`spot_report` measures that sky view factor by scanning the horizon.
"""
import math
from datetime import datetime, timedelta

import geo
import solar

# Direct-beam blocking fraction for the two shade classes that are not
# strictly opaque. Buildings are 1.0 by definition.
DEFAULT_CANOPY_OPACITY = 0.80

# Fraction of clear-sky global horizontal irradiance arriving as diffuse
# skylight rather than direct beam. Textbook clear-sky values sit near 0.15;
# Hong Kong's humidity and aerosol load push it higher, and the practical
# consequence is that "in the shade" here is less of a relief than the same
# shadow in a dry climate. 0.25 matches HKO's observed clear-day split.
HK_DIFFUSE_FRACTION = 0.25

# Sun altitude below which we stop projecting shadows: they run to hundreds
# of times the building height and the flat-earth assumption falls apart.
MIN_SHADOW_ALTITUDE = 3.0

CIVIL_TWILIGHT = -6.0


# --------------------------------------------------------------------------
# irradiance
# --------------------------------------------------------------------------
def clear_sky_ghi(altitude_deg):
    """Haurwitz clear-sky global horizontal irradiance, W/m^2."""
    if altitude_deg <= 0.0:
        return 0.0
    s = math.sin(math.radians(altitude_deg))
    return max(0.0, 1098.0 * s * math.exp(-0.059 / s))


def solar_load(altitude_deg, shade_fraction, sky_view_factor=1.0):
    """Irradiance actually landing on you, W/m^2, split beam vs diffuse.

    *shade_fraction* is how much of the direct beam is blocked (0 = full sun,
    1 = fully shadowed). *sky_view_factor* is the share of the sky dome still
    visible, which is what governs the diffuse term -- this is why a narrow
    Sheung Wan lane feels cooler than an open Tamar lawn even when both are
    technically "in shadow".
    """
    ghi = clear_sky_ghi(altitude_deg)
    diffuse = ghi * HK_DIFFUSE_FRACTION
    beam = ghi - diffuse
    return {
        "beam": beam * (1.0 - shade_fraction),
        "diffuse": diffuse * max(0.0, min(1.0, sky_view_factor)),
        "clear_sky_ghi": ghi,
    }


def exposure_index(load):
    """0-100 comfort-ish scale from an irradiance split.

    Anchored so that standing in open sun under a high Hong Kong summer sun
    (~950 W/m^2) reads near 100, and full shade in an open plaza reads in the
    twenties rather than at zero -- because it is not zero.
    """
    total = load["beam"] + load["diffuse"]
    return max(0.0, min(100.0, 100.0 * total / 950.0))


# --------------------------------------------------------------------------
# model
# --------------------------------------------------------------------------
class Obstacle:
    """A prism that blocks the beam: building or tree group."""

    __slots__ = ("id", "name", "kind", "poly", "height", "base",
                 "opacity", "bbox", "district")

    def __init__(self, oid, name, kind, poly, height, base=0.0,
                 opacity=1.0, district=""):
        self.id = oid
        self.name = name
        self.kind = kind                  # "building" | "canopy"
        self.poly = poly                  # [(x, y)] metres
        self.height = float(height)
        self.base = float(base)           # ground elevation of the footprint
        self.opacity = float(opacity)
        self.district = district
        self.bbox = geo.bbox(poly)

    @property
    def top(self):
        return self.base + self.height


class Cover:
    """Overhead structure you stand under. Shade from every direction."""

    __slots__ = ("id", "name", "kind", "poly", "bbox", "indoor", "aircon",
                 "hours", "note", "district")

    def __init__(self, cid, name, kind, poly, indoor=False, aircon=False,
                 hours=None, note="", district=""):
        self.id = cid
        self.name = name
        self.kind = kind        # footbridge|arcade|mall|subway|escalator|shelter
        self.poly = poly
        self.bbox = geo.bbox(poly)
        self.indoor = indoor
        self.aircon = aircon
        self.hours = hours or [0, 24]
        self.note = note
        self.district = district

    def open_at(self, dt):
        h = dt.hour + dt.minute / 60.0
        lo, hi = self.hours
        return lo <= h < hi if lo <= hi else (h >= lo or h < hi)


class Peak:
    """A hill that takes the sun away early. Very much a Hong Kong problem."""

    __slots__ = ("id", "name", "xy", "elevation", "radius")

    def __init__(self, pid, name, xy, elevation, radius):
        self.id = pid
        self.name = name
        self.xy = xy
        self.elevation = float(elevation)
        self.radius = float(radius)      # half-width of the massif, metres


class ShadeModel:
    """Spatially indexed obstacles, covers and terrain for the territory."""

    CELL = 120.0        # metres; a touch wider than a typical HK street block

    def __init__(self, obstacles=(), covers=(), peaks=()):
        self.obstacles = list(obstacles)
        self.covers = list(covers)
        self.peaks = list(peaks)
        self._grid = {}
        self._cover_grid = {}
        self._index()

    # -- spatial index ----------------------------------------------------
    def _cells_for_bbox(self, b):
        x0 = int(math.floor(b[0] / self.CELL))
        y0 = int(math.floor(b[1] / self.CELL))
        x1 = int(math.floor(b[2] / self.CELL))
        y1 = int(math.floor(b[3] / self.CELL))
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                yield (cx, cy)

    def _index(self):
        self._grid = {}
        for ob in self.obstacles:
            for c in self._cells_for_bbox(ob.bbox):
                self._grid.setdefault(c, []).append(ob)
        self._cover_grid = {}
        for cv in self.covers:
            for c in self._cells_for_bbox(cv.bbox):
                self._cover_grid.setdefault(c, []).append(cv)

    def _cells_along(self, a, b):
        """Cells a segment passes through, walked rather than bbox-filled."""
        cells = set()
        n = max(1, int(geo.dist(a, b) / (self.CELL * 0.5)) + 1)
        for i in range(n + 1):
            p = geo.interpolate(a, b, i / n)
            cells.add((int(math.floor(p[0] / self.CELL)),
                       int(math.floor(p[1] / self.CELL))))
        # Include the 8-neighbourhood: a footprint can poke into the corridor
        # from a cell whose centre-line the segment never enters.
        out = set()
        for cx, cy in cells:
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    out.add((cx + dx, cy + dy))
        return out

    def obstacles_near_segment(self, a, b):
        seen = set()
        out = []
        for c in self._cells_along(a, b):
            for ob in self._grid.get(c, ()):
                if id(ob) not in seen:
                    seen.add(id(ob))
                    out.append(ob)
        return out

    def obstacles_in_bbox(self, b):
        seen = set()
        out = []
        for c in self._cells_for_bbox(b):
            for ob in self._grid.get(c, ()):
                if id(ob) not in seen and geo.bbox_intersects(ob.bbox, b):
                    seen.add(id(ob))
                    out.append(ob)
        return out

    def covers_in_bbox(self, b):
        seen = set()
        out = []
        for c in self._cells_for_bbox(b):
            for cv in self._cover_grid.get(c, ()):
                if id(cv) not in seen and geo.bbox_intersects(cv.bbox, b):
                    seen.add(id(cv))
                    out.append(cv)
        return out

    # -- terrain ----------------------------------------------------------
    def terrain_horizon(self, xy, ground=0.0):
        """Apparent altitude of the skyline, per azimuth, from a point.

        Returns a list of (azimuth_from, azimuth_to, altitude_deg, name).
        Victoria Peak is 552 m and sits barely 2 km southwest of Central, so
        it can be 15 degrees up -- Central loses the sun well before the
        almanac's sunset on a winter afternoon.
        """
        out = []
        for pk in self.peaks:
            d = geo.dist(xy, pk.xy)
            if d < 1.0:
                continue
            alt = math.degrees(math.atan2(pk.elevation - ground, d))
            if alt <= 0.5:
                continue
            az = geo.bearing_xy(xy, pk.xy)
            half = math.degrees(math.atan2(pk.radius, d))
            out.append((az - half, az + half, alt, pk.name))
        return out

    def terrain_blocks(self, xy, azimuth, altitude, ground=0.0):
        """(blocked, peak_name) for a sun direction, against the skyline."""
        for a0, a1, alt, name in self.terrain_horizon(xy, ground):
            lo = (a0 + 360.0) % 360.0
            hi = (a1 + 360.0) % 360.0
            inside = (lo <= azimuth <= hi) if lo <= hi else \
                (azimuth >= lo or azimuth <= hi)
            if inside and altitude < alt:
                return True, name
        return False, None

    # -- the core test ----------------------------------------------------
    def beam_blockers(self, xy, azimuth, altitude, ground=0.0):
        """Obstacles blocking the direct beam at a ground point.

        Marches the sun-ward ray only as far as it stays below the tallest
        roofline in the model, then asks which footprints that segment cuts.
        """
        if altitude <= MIN_SHADOW_ALTITUDE:
            return []
        tan_a = math.tan(math.radians(altitude))
        ux = math.sin(math.radians(azimuth))      # unit vector towards the sun
        uy = math.cos(math.radians(azimuth))

        tallest = max((ob.top for ob in self.obstacles), default=0.0)
        reach = max(0.0, (tallest - ground)) / tan_a
        if reach <= 0.0:
            return []
        far = (xy[0] + ux * reach, xy[1] + uy * reach)

        hits = []
        for ob in self.obstacles_near_segment(xy, far):
            if ob.top <= ground + 0.5:
                continue
            # Horizontal span over which the ray sits between this prism's
            # base and its roof.
            d_hi = (ob.top - ground) / tan_a
            if d_hi <= 0.0:
                continue
            d_lo = max(0.0, (ob.base - ground) / tan_a)
            if d_lo >= d_hi:
                continue
            a = (xy[0] + ux * d_lo, xy[1] + uy * d_lo)
            b = (xy[0] + ux * d_hi, xy[1] + uy * d_hi)
            if not geo.bbox_intersects(geo.bbox([a, b]),
                                       geo.bbox_expand(ob.bbox, 1.0)):
                continue
            if geo.segment_hits_poly(a, b, ob.poly):
                hits.append(ob)
        return hits

    def cover_at(self, xy, dt=None):
        """The covered structure containing a point, if any."""
        b = (xy[0], xy[1], xy[0], xy[1])
        for cv in self.covers_in_bbox(b):
            if geo.point_in_poly(xy, cv.poly):
                if dt is None or cv.open_at(dt):
                    return cv
        return None

    def sky_view_factor(self, xy, ground=0.0, rays=24):
        """Share of sky-diffuse irradiance still reaching a point, 0-1.

        Scans the horizon in *rays* directions and takes the highest
        obstruction in each. For an isotropic sky the cosine-weighted share
        arriving on a horizontal surface below an obstruction of altitude h
        is cos^2(h), which is what is averaged here -- so this is the
        irradiance-weighted sky view factor, not the bare solid-angle one.

        It is the number that explains why Des Voeux Road feels different
        from the Tamar waterfront in otherwise identical shadow.
        """
        if not self.obstacles and not self.peaks:
            return 1.0
        total = 0.0
        for i in range(rays):
            az = 360.0 * i / rays
            total += math.cos(math.radians(self._horizon_altitude(
                xy, az, ground))) ** 2
        svf = max(0.0, min(1.0, total / rays))

        # Standing under a crown does not obstruct the horizon, but it does
        # intercept skylight. Foliage scatters rather than blocks, so it cuts
        # diffuse by appreciably less than it cuts the beam.
        for ob in self.obstacles_in_bbox((xy[0], xy[1], xy[0], xy[1])):
            if ob.kind == "canopy" and geo.point_in_poly(xy, ob.poly):
                svf *= (1.0 - 0.6 * ob.opacity)
        return svf

    def _horizon_altitude(self, xy, azimuth, ground=0.0, max_dist=400.0):
        """Highest obstruction angle along one compass bearing, degrees."""
        ux = math.sin(math.radians(azimuth))
        uy = math.cos(math.radians(azimuth))
        far = (xy[0] + ux * max_dist, xy[1] + uy * max_dist)
        best = 0.0
        for ob in self.obstacles_near_segment(xy, far):
            # Tree crowns are handled as a separate transmission term; letting
            # them into the horizon scan would report a park as a walled pit.
            if ob.top <= ground or ob.kind == "canopy":
                continue
            # Nearest approach of the ray to this footprint decides the angle.
            d = self._ray_entry_distance(xy, ux, uy, ob.poly, max_dist)
            if d is None or d < 1.0:
                if d is not None:
                    return 89.0
                continue
            alt = math.degrees(math.atan2(ob.top - ground, d))
            if alt > best:
                best = alt
        for a0, a1, alt, _ in self.terrain_horizon(xy, ground):
            lo, hi = (a0 + 360.0) % 360.0, (a1 + 360.0) % 360.0
            inside = (lo <= azimuth <= hi) if lo <= hi else \
                (azimuth >= lo or azimuth <= hi)
            if inside and alt > best:
                best = alt
        return best

    @staticmethod
    def _ray_entry_distance(xy, ux, uy, poly, max_dist):
        """Distance to where a ray first meets a polygon, or None."""
        if geo.point_in_poly(xy, poly):
            return 0.0
        best = None
        n = len(poly)
        for i in range(n):
            p3, p4 = poly[i], poly[(i + 1) % n]
            # Ray/segment intersection, parameterised on the ray.
            r = (ux, uy)
            s = (p4[0] - p3[0], p4[1] - p3[1])
            denom = r[0] * s[1] - r[1] * s[0]
            if abs(denom) < 1e-12:
                continue
            qp = (p3[0] - xy[0], p3[1] - xy[1])
            t = (qp[0] * s[1] - qp[1] * s[0]) / denom
            u = (qp[0] * r[1] - qp[1] * r[0]) / denom
            if 0.0 <= t <= max_dist and 0.0 <= u <= 1.0:
                if best is None or t < best:
                    best = t
        return best

    # -- public queries ---------------------------------------------------
    def sample(self, lat, lon, dt, ground=0.0, want_svf=False):
        """Shade state at one point and time. The workhorse query."""
        xy = geo.to_xy(lat, lon)
        sun = solar.solar_position(dt, lat, lon)
        alt, az = sun["altitude"], sun["azimuth"]

        cv = self.cover_at(xy, dt)
        svf = self.sky_view_factor(xy, ground) if want_svf else 1.0
        if cv is not None:
            # A roof overhead is not something a horizon scan can see, so
            # override: an enclosed mall lets in almost nothing, an open-sided
            # footbridge deck or arcade still catches skylight from the side.
            svf = min(svf, 0.02 if cv.indoor else 0.18)

        if cv is not None:
            state, frac, blockers = "cover", 1.0, []
        elif alt <= CIVIL_TWILIGHT:
            state, frac, blockers = "night", 1.0, []
        elif alt <= 0.0:
            state, frac, blockers = "twilight", 1.0, []
        else:
            blocked, peak = self.terrain_blocks(xy, az, alt, ground)
            if blocked:
                state, frac, blockers = "terrain", 1.0, []
                cv = None
            else:
                blockers = self.beam_blockers(xy, az, alt, ground)
                opaque = [b for b in blockers if b.kind != "canopy"]
                leafy = [b for b in blockers if b.kind == "canopy"]
                if opaque:
                    state, frac = "building", 1.0
                elif leafy:
                    state = "canopy"
                    # Overlapping crowns compound rather than add.
                    pass_through = 1.0
                    for b in leafy:
                        pass_through *= (1.0 - b.opacity)
                    frac = 1.0 - pass_through
                else:
                    state, frac = "sun", 0.0
                peak = None

        if want_svf:
            svf_used = svf
        elif cv is not None:
            svf_used = 0.02 if cv.indoor else 0.18
        else:
            # Without a horizon scan, assume an unobstructed sky rather than
            # guessing a canyon -- an overestimate of exposure, never an
            # underestimate.
            svf_used = 1.0
        load = solar_load(alt, frac, svf_used)
        out = {
            "state": state,
            "shaded": state != "sun",
            "shade_fraction": round(frac, 3),
            "sun": {"altitude": round(alt, 2), "azimuth": round(az, 2),
                    "shadow_bearing": round(solar.shadow_bearing(az), 1)},
            "load": {k: round(v, 1) for k, v in load.items()},
            "exposure_index": round(exposure_index(load), 1),
            "blocked_by": [{"id": b.id, "name": b.name, "kind": b.kind,
                            "height": b.height} for b in blockers[:5]],
            "cover": None if cv is None else {
                "id": cv.id, "name": cv.name, "kind": cv.kind,
                "indoor": cv.indoor, "aircon": cv.aircon},
        }
        if want_svf:
            out["sky_view_factor"] = round(svf, 3)
        return out

    def shade_fraction_at(self, xy, dt, sun=None, ground=0.0):
        """Cheap scalar version of `sample` for routing and rasters."""
        if self.cover_at(xy, dt) is not None:
            return 1.0
        if sun is None:
            lat, lon = geo.to_latlon(*xy)
            sun = solar.solar_position(dt, lat, lon)
        alt, az = sun["altitude"], sun["azimuth"]
        if alt <= 0.0:
            return 1.0
        if self.terrain_blocks(xy, az, alt, ground)[0]:
            return 1.0
        blockers = self.beam_blockers(xy, az, alt, ground)
        if any(b.kind != "canopy" for b in blockers):
            return 1.0
        pt = 1.0
        for b in blockers:
            pt *= (1.0 - b.opacity)
        return 1.0 - pt

    def shadow_geometry(self, dt, view_bbox, lat=solar.HK_LAT,
                        lon=solar.HK_LON, max_shapes=4000):
        """Projected shadow polygons for rendering, in the local metre frame.

        Returns one entry per obstacle whose shadow reaches the view. The
        renderer overdraws the pieces with a single fill, so their union is
        what appears -- no polygon boolean operations required.
        """
        sun = solar.solar_position(dt, lat, lon)
        alt, az = sun["altitude"], sun["azimuth"]
        if alt <= MIN_SHADOW_ALTITUDE:
            return {"sun": sun, "shapes": [], "reason":
                    "night" if alt <= CIVIL_TWILIGHT else "sun_too_low"}

        ratio = solar.shadow_length_ratio(alt)
        bearing = math.radians(solar.shadow_bearing(az))
        ux, uy = math.sin(bearing), math.cos(bearing)

        # Widen the query so towers outside the view still throw shade in.
        tallest = max((ob.height for ob in self.obstacles), default=0.0)
        pad = min(3000.0, tallest * ratio + 50.0)
        search = geo.bbox_expand(view_bbox, pad)

        shapes = []
        for ob in self.obstacles_in_bbox(search):
            L = ob.height * ratio
            if L <= 0.5:
                continue
            dx, dy = ux * L, uy * L
            pieces = geo.sweep_polygon(ob.poly, dx, dy)
            sb = geo.bbox(pieces[0])
            for p in pieces[1:]:
                sb = geo.bbox_union(sb, geo.bbox(p))
            if not geo.bbox_intersects(sb, view_bbox):
                continue
            shapes.append({
                "id": ob.id, "name": ob.name, "kind": ob.kind,
                "height": ob.height, "opacity": ob.opacity,
                "length": round(L, 1),
                "pieces": [[(round(x, 1), round(y, 1)) for x, y in p]
                           for p in pieces],
            })
            if len(shapes) >= max_shapes:
                break
        shapes.sort(key=lambda s: -s["height"])
        return {"sun": sun, "shapes": shapes, "reason": None}

    # -- time series ------------------------------------------------------
    def timeline(self, lat, lon, day, step_minutes=10, ground=0.0):
        """When this exact spot is in sun and in shade, all day.

        Returns the sampled series plus merged sun/shade intervals -- the
        answer to "is my bus stop shaded when I actually leave at 17:40".
        """
        xy = geo.to_xy(lat, lon)
        times = solar.sun_times(day, lat, lon)
        series = []
        t = datetime(day.year, day.month, day.day, 0, 0)
        end = t + timedelta(days=1)
        while t < end:
            sun = solar.solar_position(t, lat, lon)
            if sun["altitude"] <= 0.0:
                frac, state = 1.0, "night"
            else:
                frac = self.shade_fraction_at(xy, t, sun, ground)
                if self.cover_at(xy, t) is not None:
                    state = "cover"
                elif self.terrain_blocks(xy, sun["azimuth"],
                                         sun["altitude"], ground)[0]:
                    state = "terrain"
                elif frac >= 0.999:
                    state = "building"
                elif frac > 0.0:
                    state = "canopy"
                else:
                    state = "sun"
            load = solar_load(sun["altitude"], frac)
            series.append({
                "t": t.strftime("%H:%M"),
                "minutes": t.hour * 60 + t.minute,
                "altitude": round(sun["altitude"], 2),
                "azimuth": round(sun["azimuth"], 1),
                "shade_fraction": round(frac, 3),
                "state": state,
                "exposure_index": round(exposure_index(load), 1),
            })
            t += timedelta(minutes=step_minutes)

        intervals = []
        for s in series:
            lit = s["state"] == "sun"
            if intervals and intervals[-1]["sun"] == lit:
                intervals[-1]["to"] = s["t"]
                intervals[-1]["to_minutes"] = s["minutes"]
            else:
                intervals.append({"sun": lit, "from": s["t"],
                                  "from_minutes": s["minutes"],
                                  "to": s["t"], "to_minutes": s["minutes"],
                                  "state": s["state"]})

        daylight = [s for s in series if s["altitude"] > 0.0]
        shaded = [s for s in daylight if s["state"] != "sun"]
        return {
            "series": series,
            "intervals": intervals,
            "sun_times": {k: (v.strftime("%H:%M") if hasattr(v, "strftime")
                              else v) for k, v in times.items()},
            "shade_share": round(len(shaded) / len(daylight), 3) if daylight else 1.0,
            "sun_is_north_at_noon": solar.sun_is_north_at_noon(day, lat, lon),
        }

    def street_side(self, lat_a, lon_a, lat_b, lon_b, dt, width=14.0,
                    ground=0.0):
        """Which side of a street to walk on, right now.

        Samples both kerbs of the segment and reports the shadier one, rather
        than applying a rule of thumb -- which is the point, because in Hong
        Kong the rule of thumb inverts. From roughly 3 June to 9 July the sun
        is north of the zenith all day, shadows fall south, and the shaded
        pavement of an east-west street is the NORTH one. From late September
        to March it is always the south one. In the shoulder seasons it swaps
        twice a day, at the moments the sun crosses due east and due west.
        """
        a, b = geo.to_xy(lat_a, lon_a), geo.to_xy(lat_b, lon_b)
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy) or 1.0
        nx, ny = -dy / L * (width / 2.0), dx / L * (width / 2.0)
        sun = solar.solar_position(dt, lat_a, lon_a)

        def side_score(sign):
            total = 0.0
            n = max(2, int(L / 15.0))
            for i in range(n + 1):
                p = geo.interpolate(a, b, i / n)
                q = (p[0] + nx * sign, p[1] + ny * sign)
                total += self.shade_fraction_at(q, dt, sun, ground)
            return total / (n + 1)

        left, right = side_score(1.0), side_score(-1.0)
        bearing = geo.bearing_xy(a, b)
        # "Left" is left-hand side facing along the segment's bearing.
        left_bearing = (bearing - 90.0) % 360.0
        right_bearing = (bearing + 90.0) % 360.0
        better = "left" if left > right else ("right" if right > left else "either")
        return {
            "bearing": round(bearing, 1),
            "left": {"shade": round(left, 3),
                     "compass": _compass(left_bearing)},
            "right": {"shade": round(right, 3),
                      "compass": _compass(right_bearing)},
            "recommend": better,
            "recommend_compass": _compass(left_bearing if better == "left"
                                          else right_bearing),
            "advantage": round(abs(left - right), 3),
            "sun": {"altitude": round(sun["altitude"], 2),
                    "azimuth": round(sun["azimuth"], 2)},
        }


_COMPASS = ["north", "north-east", "east", "south-east",
            "south", "south-west", "west", "north-west"]


def _compass(bearing):
    return _COMPASS[int((bearing % 360.0) / 45.0 + 0.5) % 8]

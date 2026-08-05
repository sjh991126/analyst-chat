"""Tests for the shade engine. Standard library unittest, no dependencies.

    python test_shade.py            # or: python -m unittest -v

The interesting assertions are the ones that would catch a sign error or a
convention flip -- shadows pointing the wrong way is the failure mode that
would make this app confidently wrong rather than merely imprecise.
"""
import math
import unittest
from datetime import date, datetime

import geo
import heat
import hkdata
import routing
import shade as shade_mod
import solar
import weather


class TestSolar(unittest.TestCase):
    """Checked against Hong Kong Observatory's published times and angles."""

    def test_solstice_noon_altitudes(self):
        # 90 - |lat - declination|, plus a little refraction.
        summer = solar.solar_position(
            solar.solar_noon(date(2026, 6, 21)))
        winter = solar.solar_position(
            solar.solar_noon(date(2026, 12, 21)))
        self.assertAlmostEqual(summer["altitude"], 88.9, delta=0.2)
        self.assertAlmostEqual(winter["altitude"], 44.3, delta=0.2)

    def test_sunrise_sunset_match_hko(self):
        cases = [
            (date(2026, 6, 21), "05:40", "19:10"),
            (date(2026, 12, 21), "06:58", "17:44"),
            (date(2026, 3, 20), "06:27", "18:34"),
        ]
        for day, rise, setting in cases:
            t = solar.sun_times(day)
            self.assertEqual(t["sunrise"].strftime("%H:%M"), rise, str(day))
            self.assertEqual(t["sunset"].strftime("%H:%M"), setting, str(day))

    def test_solar_noon_is_never_at_twelve(self):
        # Hong Kong runs on the UTC+8 meridian at 120 E while sitting at
        # 114.17 E, so solar noon is always well after 12:00.
        for month in range(1, 13):
            noon = solar.solar_noon(date(2026, month, 15))
            self.assertGreater(noon.hour * 60 + noon.minute, 12 * 60,
                               "solar noon before 12:00 in month %d" % month)
            self.assertLess(noon.hour * 60 + noon.minute, 12 * 60 + 45)

    def test_zenith_passage_window(self):
        first, second = solar.zenith_passage_days(2026)
        self.assertEqual(first.month, 6)
        self.assertEqual(second.month, 7)
        self.assertTrue(1 <= first.day <= 6, first)
        self.assertTrue(6 <= second.day <= 12, second)

    def test_sun_stays_north_all_day_inside_the_window(self):
        """The claim the whole 'which side of the street' feature rests on.

        When declination exceeds latitude the sun never reaches the prime
        vertical, so its azimuth never enters 90-270 at any point in the day.
        """
        day = date(2026, 6, 21)
        self.assertTrue(solar.sun_is_north_at_noon(day))
        southern = 0
        for minutes in range(0, 1440, 5):
            when = datetime(day.year, day.month, day.day,
                            minutes // 60, minutes % 60)
            pos = solar.solar_position(when)
            if pos["altitude"] <= 0:
                continue
            if 90.0 < pos["azimuth"] < 270.0:
                southern += 1
        self.assertEqual(southern, 0,
                         "sun entered the southern sky during the window")

    def test_sun_is_south_in_winter(self):
        day = date(2026, 12, 21)
        self.assertFalse(solar.sun_is_north_at_noon(day))
        noon = solar.solar_position(solar.solar_noon(day))
        self.assertAlmostEqual(noon["azimuth"], 180.0, delta=1.0)

    def test_shadow_bearing_is_opposite_the_sun(self):
        for az in (0.0, 47.5, 180.0, 275.0, 359.9):
            back = solar.shadow_bearing(solar.shadow_bearing(az))
            self.assertAlmostEqual(back, az, places=6)
        self.assertAlmostEqual(solar.shadow_bearing(90.0), 270.0)

    def test_shadow_length_ratio(self):
        self.assertAlmostEqual(solar.shadow_length_ratio(45.0), 1.0, places=6)
        # A June noon shadow is a rounding error next to the building.
        self.assertLess(solar.shadow_length_ratio(88.86), 0.03)
        self.assertTrue(math.isinf(solar.shadow_length_ratio(0.0)))


class TestGeometry(unittest.TestCase):

    def test_projection_round_trip(self):
        for lat, lon in [(22.2855, 114.1588), (22.3183, 114.1685),
                         (22.15, 114.0), (22.56, 114.3)]:
            x, y = geo.to_xy(lat, lon)
            back = geo.to_latlon(x, y)
            self.assertAlmostEqual(back[0], lat, places=9)
            self.assertAlmostEqual(back[1], lon, places=9)

    def test_projection_agrees_with_haversine(self):
        a, b = (22.28, 114.15), (22.30, 114.18)
        planar = geo.dist(geo.to_xy(*a), geo.to_xy(*b))
        great = geo.haversine(a[0], a[1], b[0], b[1])
        self.assertLess(abs(planar - great) / great, 0.005)

    def test_rect_dimensions(self):
        r = geo.rect(0, 0, 40, 20, 0.0)
        self.assertAlmostEqual(geo.area(r), 800.0, places=6)
        r2 = geo.rect(0, 0, 40, 20, 37.0)
        self.assertAlmostEqual(geo.area(r2), 800.0, places=6)

    def test_offset_polyline_left_is_west_when_heading_north(self):
        pts = [(0.0, 0.0), (0.0, 100.0)]
        left = geo.offset_polyline(pts, 10.0)
        self.assertAlmostEqual(left[0][0], -10.0, places=6)

    def test_corridor_endpoints_are_inside(self):
        pts = [(0.0, 0.0), (100.0, 0.0)]
        poly = geo.corridor(pts, 8.0)
        self.assertTrue(geo.point_in_poly((0.0, 0.0), poly))
        self.assertTrue(geo.point_in_poly((100.0, 0.0), poly))

    def test_segment_polygon_intersection(self):
        sq = geo.rect(0, 0, 10, 10, 0.0)
        self.assertTrue(geo.segment_hits_poly((-20, 0), (20, 0), sq))
        self.assertFalse(geo.segment_hits_poly((-20, 30), (20, 30), sq))
        self.assertTrue(geo.segment_hits_poly((0, 0), (0, 40), sq))

    def test_slice_polyline(self):
        pts = [(0.0, 0.0), (100.0, 0.0), (100.0, 100.0)]
        self.assertAlmostEqual(geo.polyline_length(pts), 200.0, places=6)
        piece = geo.slice_polyline(pts, 50.0, 150.0)
        self.assertAlmostEqual(geo.polyline_length(piece), 100.0, places=6)


class TestShadeModel(unittest.TestCase):
    """A synthetic 100 m tower on flat ground, so answers are hand-checkable."""

    def setUp(self):
        tower = shade_mod.Obstacle("t", "Tower", "building",
                                   geo.rect(0, 0, 20, 20, 0.0), 100.0)
        self.model = shade_mod.ShadeModel([tower])

    def test_shadow_falls_opposite_the_sun(self):
        # Sun due east at 45 degrees: shadow reaches 100 m due west.
        west = self.model.beam_blockers((-50.0, 0.0), 90.0, 45.0)
        east = self.model.beam_blockers((50.0, 0.0), 90.0, 45.0)
        self.assertEqual(len(west), 1, "point west of the tower must be shaded")
        self.assertEqual(east, [], "point east of the tower must be lit")

    def test_shadow_length_boundary(self):
        # At 45 degrees a 100 m tower shades exactly 100 m past its wall,
        # and the wall is 10 m from the centre.
        self.assertTrue(self.model.beam_blockers((-105.0, 0.0), 90.0, 45.0))
        self.assertFalse(self.model.beam_blockers((-115.0, 0.0), 90.0, 45.0))

    def test_sun_north_shadows_south(self):
        """The Hong Kong summer case, checked geometrically."""
        # Sun due north, high: the shaded ground is on the south side.
        south = self.model.beam_blockers((0.0, -40.0), 0.0, 60.0)
        north = self.model.beam_blockers((0.0, 40.0), 0.0, 60.0)
        self.assertTrue(south, "sun in the north must shade the south side")
        self.assertFalse(north)

    def test_elevated_base_shifts_the_shadow(self):
        """A podium-mounted tower throws its shadow further out, not nearer."""
        raised = shade_mod.Obstacle("r", "Raised", "building",
                                    geo.rect(0, 0, 20, 20, 0.0), 100.0,
                                    base=50.0)
        model = shade_mod.ShadeModel([raised])
        # Directly beside the podium the beam passes underneath it.
        self.assertFalse(model.beam_blockers((-20.0, 0.0), 90.0, 45.0))
        # Further out, the raised mass is overhead.
        self.assertTrue(model.beam_blockers((-100.0, 0.0), 90.0, 45.0))

    def test_canopy_is_partial(self):
        trees = shade_mod.Obstacle("c", "Trees", "canopy",
                                   geo.rect(0, 0, 40, 40, 0.0), 12.0,
                                   opacity=0.8)
        model = shade_mod.ShadeModel([trees])
        frac = model.shade_fraction_at((-10.0, 0.0),
                                       datetime(2026, 7, 15, 9, 0),
                                       {"altitude": 45.0, "azimuth": 90.0})
        self.assertAlmostEqual(frac, 0.8, places=6)

    def test_cover_blocks_from_every_direction(self):
        cov = shade_mod.Cover("c", "Bridge", "footbridge",
                              geo.rect(0, 0, 20, 6, 0.0))
        model = shade_mod.ShadeModel([], [cov])
        when = datetime(2026, 7, 15, 12, 0)
        self.assertIsNotNone(model.cover_at((0.0, 0.0), when))
        self.assertAlmostEqual(model.shade_fraction_at((0.0, 0.0), when), 1.0)

    def test_sky_view_factor_bounds(self):
        open_ground = shade_mod.ShadeModel([])
        self.assertAlmostEqual(open_ground.sky_view_factor((0.0, 0.0)), 1.0)
        canyon = self.model.sky_view_factor((-15.0, 0.0))
        self.assertLess(canyon, 1.0)
        self.assertGreater(canyon, 0.0)

    def test_terrain_blocks_low_sun(self):
        peak = shade_mod.Peak("p", "Hill", (0.0, 1000.0), 500.0, 300.0)
        model = shade_mod.ShadeModel([], [], [peak])
        # The hill is due north and about 26 degrees up.
        blocked, name = model.terrain_blocks((0.0, 0.0), 0.0, 10.0)
        self.assertTrue(blocked)
        self.assertEqual(name, "Hill")
        self.assertFalse(model.terrain_blocks((0.0, 0.0), 0.0, 40.0)[0])
        self.assertFalse(model.terrain_blocks((0.0, 0.0), 180.0, 10.0)[0])


class TestIrradiance(unittest.TestCase):

    def test_clear_sky_ghi_peaks_near_overhead(self):
        self.assertEqual(shade_mod.clear_sky_ghi(-5.0), 0.0)
        high = shade_mod.clear_sky_ghi(88.0)
        self.assertTrue(900 < high < 1100, high)
        self.assertLess(shade_mod.clear_sky_ghi(20.0), high)

    def test_shade_removes_beam_but_not_diffuse(self):
        lit = shade_mod.solar_load(60.0, 0.0, 1.0)
        shaded = shade_mod.solar_load(60.0, 1.0, 1.0)
        self.assertEqual(shaded["beam"], 0.0)
        self.assertGreater(shaded["diffuse"], 0.0,
                           "shade is not darkness -- diffuse still arrives")
        self.assertAlmostEqual(lit["diffuse"], shaded["diffuse"])


class TestHeat(unittest.TestCase):

    def test_wet_bulb_against_published_values(self):
        # Stull (2011) worked examples.
        self.assertAlmostEqual(heat.wet_bulb(25, 50), 18.0, delta=0.3)
        self.assertAlmostEqual(heat.wet_bulb(20, 40), 12.5, delta=0.4)
        self.assertAlmostEqual(heat.wet_bulb(30, 80), 27.0, delta=0.4)

    def test_mrt_equals_air_temp_with_no_sun_and_no_sky(self):
        """The physical anchor: an enclosure at air temperature reads back."""
        for t in (12.0, 25.0, 33.0):
            self.assertAlmostEqual(
                heat.mean_radiant_temperature(t, 0.0, 0.0, 0.0, 0.0, 1.0),
                t, delta=0.05)

    def test_clear_night_sky_pulls_mrt_below_air(self):
        open_sky = heat.mean_radiant_temperature(28.0, 0, 0, 0, 1.0, 1.0)
        self.assertLess(open_sky, 28.0)

    def test_sun_raises_mrt_far_above_air(self):
        lit = heat.mean_radiant_temperature(33.0, 60.0, 700.0, 230.0, 0.9, 0.0)
        self.assertTrue(45 < lit < 75, lit)

    def test_shade_benefit_is_positive_and_banded(self):
        b = heat.shade_benefit(33.0, 78.0, 1.2, 60.0, 700.0, 230.0)
        self.assertGreater(b["delta"], 0.0)
        self.assertGreater(b["tmrt_delta"], 10.0)
        self.assertIn(b["sun"]["band"], ("none", "amber", "red", "black"))

    def test_hsww_bands(self):
        self.assertEqual(heat.hsww_band(29.9)["band"], "none")
        self.assertEqual(heat.hsww_band(30.0)["band"], "amber")
        self.assertEqual(heat.hsww_band(32.0)["band"], "red")
        self.assertEqual(heat.hsww_band(34.0)["band"], "black")


class TestWeatherFallback(unittest.TestCase):

    def test_offline_is_labelled_climatology(self):
        svc = weather.WeatherService(enabled=False)
        cur = svc.current(datetime(2026, 7, 15, 14, 0))
        self.assertEqual(cur["source"], "climatology")
        self.assertFalse(cur["uv_is_live"])
        self.assertIn("normal", cur["note"].lower())

    def test_uv_bands(self):
        self.assertEqual(weather.uv_band(1)["band"], "low")
        self.assertEqual(weather.uv_band(4)["band"], "moderate")
        self.assertEqual(weather.uv_band(7)["band"], "high")
        self.assertEqual(weather.uv_band(9)["band"], "very high")
        self.assertEqual(weather.uv_band(12)["band"], "extreme")

    def test_night_uvindex_string_does_not_crash(self):
        """HKO sends "" for uvindex at night; a naive parser dies here."""
        svc = weather.WeatherService(enabled=False)
        self.assertIsNone(svc._pick_uv({"uvindex": ""}))
        self.assertIsNone(svc._pick_uv({}))
        self.assertEqual(svc._pick_uv(
            {"uvindex": {"data": [{"place": "King's Park", "value": 8}]}}), 8)


class TestDataset(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.ds = hkdata.load()

    def test_loads_and_indexes(self):
        st = self.ds.stats()
        self.assertGreater(st["buildings"], 40)
        self.assertGreater(st["covers"], 15)
        self.assertGreater(st["nodes"], 100)
        self.assertGreater(st["covered_metres"], 3000)

    def test_no_street_runs_through_a_building(self):
        """Regression guard for tools/declash.py.

        A street inside a footprint reports as permanently shaded, which is
        the app being confidently wrong rather than merely imprecise.
        """
        bad = []
        for e in self.ds.edges:
            if e["kind"] not in ("street", "promenade"):
                continue
            a = self.ds.nodes[e["a"]]["xy"]
            b = self.ds.nodes[e["b"]]["xy"]
            for i in range(1, 8):
                m = geo.interpolate(a, b, i / 8.0)
                for ob in self.ds.model.obstacles_in_bbox(
                        (m[0], m[1], m[0], m[1])):
                    if ob.kind == "building" and geo.point_in_poly(m, ob.poly):
                        bad.append((e["name"], ob.name))
        self.assertEqual(bad, [], "streets inside building footprints")

    def test_network_is_connected_per_landmass(self):
        """Two components expected: Hong Kong Island and Kowloon."""
        seen, comps = set(), []
        for n in self.ds.nodes:
            if n["id"] in seen:
                continue
            stack, comp = [n["id"]], set()
            while stack:
                v = stack.pop()
                if v in comp:
                    continue
                comp.add(v)
                for e in self.ds.adjacency.get(v, ()):
                    stack.append(e["b"] if e["a"] == v else e["a"])
            seen |= comp
            comps.append(comp)
        comps.sort(key=len, reverse=True)
        self.assertLessEqual(len(comps), 2, [len(c) for c in comps])
        self.assertGreater(len(comps[0]), 100)

    def test_covered_paths_are_detected_as_covered(self):
        spine = [e for e in self.ds.edges
                 if e["path_id"] == "p_cew_main"]
        self.assertTrue(spine)
        self.assertTrue(all(e["covered"] for e in spine),
                        "the Central Elevated Walkway must read as covered")

    def test_geojson_import_reads_heights_and_levels(self):
        gj = {"type": "FeatureCollection", "features": [
            {"type": "Feature",
             "properties": {"name": "H", "height": "45"},
             "geometry": {"type": "Polygon", "coordinates": [
                 [[114.16, 22.28], [114.161, 22.28],
                  [114.161, 22.281], [114.16, 22.281], [114.16, 22.28]]]}},
            {"type": "Feature",
             "properties": {"name": "L", "building:levels": 20},
             "geometry": {"type": "Polygon", "coordinates": [
                 [[114.17, 22.29], [114.171, 22.29],
                  [114.171, 22.291], [114.17, 22.291], [114.17, 22.29]]]}},
        ]}
        entries = hkdata.geojson_to_entries(gj)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["height"], 45.0)
        self.assertAlmostEqual(entries[1]["height"], 64.0)
        # GeoJSON is lon/lat; the loader must not transpose it.
        self.assertAlmostEqual(entries[0]["shape"]["coords"][0][0], 22.28)


class TestRouting(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.ds = hkdata.load()
        cls.when = datetime(2026, 7, 15, 14, 30)

    def _nodes(self):
        a = self.ds.nearest_node(22.28770, 114.15020)   # Western Market
        b = self.ds.nearest_node(22.27740, 114.16555)   # Pacific Place
        return a, b

    def test_coolest_route_is_shadier_than_fastest(self):
        a, b = self._nodes()
        options = routing.compare(self.ds, a, b, self.when)
        by = {o["label"]: o for o in options}
        self.assertIn("fastest", by)
        self.assertIn("coolest", by)
        self.assertGreaterEqual(by["coolest"]["shade_share"],
                                by["fastest"]["shade_share"])
        self.assertLessEqual(by["coolest"]["dose_kj"], by["fastest"]["dose_kj"])

    def test_fastest_route_is_not_longer(self):
        a, b = self._nodes()
        by = {o["label"]: o for o in routing.compare(self.ds, a, b, self.when)}
        self.assertLessEqual(by["fastest"]["distance"],
                             by["coolest"]["distance"] + 1)

    def test_route_legs_cover_the_whole_distance(self):
        a, b = self._nodes()
        r = routing.route(self.ds, a, b, self.when, 1.0)
        self.assertAlmostEqual(sum(l["length"] for l in r["legs"]),
                               r["distance"], delta=2.0)
        self.assertTrue(all(l["instruction"] for l in r["legs"]))

    def test_night_route_has_no_sun(self):
        a, b = self._nodes()
        r = routing.route(self.ds, a, b, datetime(2026, 7, 15, 23, 0), 1.0)
        self.assertEqual(r["sunlit_metres"], 0)

    def test_closed_malls_are_avoided(self):
        """Mall legs must not appear at 04:00, when every mall is shut."""
        a, b = self._nodes()
        r = routing.route(self.ds, a, b, datetime(2026, 7, 15, 4, 0), 1.0)
        for leg in r["legs"]:
            if leg["cover_id"]:
                cover = self.ds.cover_by_id.get(leg["cover_id"])
                if cover:
                    self.assertTrue(cover.open_at(datetime(2026, 7, 15, 4, 0)),
                                    "routed through %s while shut" % cover.name)

    def test_unreachable_across_the_harbour(self):
        a = self.ds.nearest_node(22.28770, 114.15020)      # Hong Kong Island
        b = self.ds.nearest_node(22.29700, 114.17255)      # Kowloon
        with self.assertRaises(routing.RouteError):
            routing.route(self.ds, a, b, self.when, 0.5)


class TestStreetSide(unittest.TestCase):
    """The headline Hong Kong claim, on a synthetic east-west street.

    Two 25 m blocks flank a 60 m street running due east-west; the kerbs sit
    30 m either side of the centreline. Deterministic geometry, so the
    assertion is about the physics rather than about dataset accuracy.

    Note the times chosen. At summer-solstice *noon* the sun is 88.9 degrees
    up and a 25 m block throws a shadow half a metre long -- neither pavement
    is shaded and there is no answer to give. That is itself a real Hong Kong
    finding, and it is why the morning sun is the honest test case.
    """

    STREET_HALF_M = 200.0

    def setUp(self):
        north = shade_mod.Obstacle("n", "North block", "building",
                                   geo.rect(0, 50, 400, 30, 90.0), 25.0)
        south = shade_mod.Obstacle("s", "South block", "building",
                                   geo.rect(0, -50, 400, 30, 90.0), 25.0)
        self.model = shade_mod.ShadeModel([north, south])
        lat0, lon0 = geo.ORIGIN_LAT, geo.ORIGIN_LON
        dlon = self.STREET_HALF_M / geo._M_PER_DEG_LON
        self.a = (lat0, lon0 - dlon)
        self.b = (lat0, lon0 + dlon)

    def _sides(self, when):
        # Segment runs west to east, so "left" is the north kerb.
        return self.model.street_side(self.a[0], self.a[1],
                                      self.b[0], self.b[1], when, width=60.0)

    def test_summer_morning_shades_the_north_pavement(self):
        r = self._sides(datetime(2026, 6, 21, 7, 30))
        self.assertGreater(r["left"]["shade"], r["right"]["shade"],
                           "sun north of east must shade the north kerb")
        self.assertEqual(r["left"]["compass"], "north")
        self.assertEqual(r["recommend_compass"], "north")

    def test_winter_noon_shades_the_south_pavement(self):
        r = self._sides(datetime(2026, 12, 21, 12, 21))
        self.assertGreater(r["right"]["shade"], r["left"]["shade"],
                           "sun in the south must shade the south kerb")
        self.assertEqual(r["recommend_compass"], "south")

    def test_the_recommendation_actually_flips(self):
        june = self._sides(datetime(2026, 6, 21, 7, 30))
        december = self._sides(datetime(2026, 12, 21, 12, 21))
        self.assertNotEqual(june["recommend_compass"],
                            december["recommend_compass"])

    def test_facades_are_useless_at_summer_noon(self):
        """Why the covered network matters: at solstice noon nothing shades."""
        pos = solar.solar_position(solar.solar_noon(date(2026, 6, 21)))
        self.assertLess(solar.shadow_length_ratio(pos["altitude"]) * 25.0, 1.0,
                        "a 25 m block should cast under a metre at this hour")
        r = self._sides(solar.solar_noon(date(2026, 6, 21)))
        self.assertLess(max(r["left"]["shade"], r["right"]["shade"]), 0.2)


class TestTimeline(unittest.TestCase):

    def test_timeline_covers_the_day_and_merges_intervals(self):
        ds = hkdata.load()
        tl = ds.model.timeline(22.2838, 114.1562, date(2026, 7, 15), 30)
        self.assertEqual(len(tl["series"]), 48)
        self.assertTrue(0.0 <= tl["shade_share"] <= 1.0)
        for a, b in zip(tl["intervals"], tl["intervals"][1:]):
            self.assertNotEqual(a["sun"], b["sun"],
                                "adjacent intervals must alternate")


if __name__ == "__main__":
    unittest.main(verbosity=2)

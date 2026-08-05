# Shade Tracker HK 香港樹蔭地圖

Find the shade in Hong Kong, and walk in it.

A pedestrian shade map and shade-aware router built specifically for Hong
Kong: live building shadows, the covered walkway network, terrain shading
from the Peak and Lion Rock, and modelled heat stress in the index the city
actually uses.

Zero dependencies — Python standard library and vanilla JavaScript.

```bash
cd shade_tracker
python server.py            # http://127.0.0.1:8778
python test_shade.py        # 50 tests, ~0.6s
```

## Run it on your desktop

Three tiers, from zero-setup to fully packaged:

1. **Double-click** (Windows): `ShadeTracker.bat` — starts the app and opens
   your browser. Needs Python 3 installed, nothing else.
2. **One command** (any OS): `python desktop.py` — same thing from a
   terminal. Binds 127.0.0.1, picks a free port if 8778 is busy, opens the
   browser itself. Stop with Ctrl+C.
3. **Standalone executable** (no Python needed on the target machine):

   ```bash
   pip install pyinstaller
   python tools/build_exe.py
   ```

   Produces `dist/ShadeTrackerHK` (`.exe` on Windows) — one ~8 MB file with
   the dataset and UI bundled in; copy it anywhere and run it. Build on the
   platform you're shipping to: PyInstaller does not cross-compile, so a
   Windows `.exe` must be built on Windows.

On your own machine the live HKO weather feed works out of the box — the
"monthly normal" fallback only appears where the network blocks
`data.weather.gov.hk`.

---

## Why Hong Kong needs its own shade app

Existing tools are visualizers built for temperate cities. **ShadeMap** and
**Shadowmap** both render shadows well, but neither routes you anywhere,
neither models covered walkways, and both paywall arbitrary dates. Cool-route
projects in Barcelona and Boston do route on shade, but they model open-sky
shade only — street trees and building shadow.

That model breaks in Hong Kong for four reasons, and each one is a feature
here.

### 1. The sun goes north, and it does it all day

Hong Kong is at 22.32°N — **inside** the Tropic of Cancer. For roughly
3 June to 9 July the solar declination exceeds the latitude, so the sun never
reaches the prime vertical: its azimuth never enters the 90°–270° range at
any point in the day. Shadows fall south from sunrise to sunset, and the
shaded pavement of an east–west street is the **north** one.

From late September to March it is always the south one. In the shoulder
seasons it swaps **twice a day**, at the moments the sun crosses due east and
due west. A temperate-city heuristic gets this wrong for a third of the year.

The window shifts with latitude inside the territory (about 2 Jun–10 Jul on
Po Toi against 6 Jun–7 Jul at Sha Tau Kok), so the app computes it per query
point rather than hardcoding dates.

### 2. Near noon in summer, facades stop working

At the June solstice the midday sun is 88.9° up. Shadow length is
`height / tan(altitude)`, so a 30 m building casts a shadow about **0.6 m**
long. Between roughly 11:00 and 14:00 in June and July, building shadow is
simply not available at street level — only awnings, arcades, footbridges and
tree crowns are.

This is why the covered network is a first-class layer here rather than an
afterthought, and the app says so explicitly when the sun is that high.

### 3. The covered network is the real asset

Hong Kong's usable shade is not trees. It is roughly 1,600 Highways
Department footbridges and subways plus an unmeasured mass of privately owned
podium links — a system nobody designed, which accreted from Hongkong Land's
1965 air-conditioned bridge between Prince's Building and the Mandarin.

The engine models three kinds of shade, because the city has three:

| Kind | Behaviour |
|---|---|
| **buildings** | opaque prisms, hard directional shadow |
| **canopy** | tree groups, directional shadow that leaks by `1 − opacity` |
| **cover** | structures you walk *under* — blocks from every direction |

Cover carries `indoor` and `aircon` flags, so a route can report how much of
it is roofed and how much is actually cooled. Malls carry opening hours and
are dropped from the graph outside them.

### 4. Shade removes heat, not just light

At 80% relative humidity sweat barely evaporates, so the body's main cooling
channel is largely disabled and the radiant term is the one thing shade can
remove. The app models the **Hong Kong Heat Index** — the WBGT-family measure
behind the Labour Department's Amber/Red/Black Heat Stress at Work Warning
(30 / 32 / 34) — for both sun and shade at whatever point you tap. Sun-to-
shade mean radiant temperature differences come out around 20 K, which is
what actually moves the index across a band.

> **These numbers are modelled, not measured.** Official HKHI comes from
> instrumented HKO stations and the warning is issued by the Labour
> Department. Every heat figure the API returns is labelled `modelled` and
> should stay labelled that way in anything built on it.

### And terrain

Victoria Peak is 552 m and barely 2 km from Central, so on a winter afternoon
the hill takes the sun well before the almanac's sunset. Nine ridges are
modelled and terrain shade is reported as its own state.

---

## What it does

- **Shade map** — building, canopy and terrain shadows for any date and time,
  scrubbed with a slider. Arbitrary past/future dates, no paywall.
- **Spot report** — tap anywhere: sun/shade state, what is blocking the beam,
  sky view factor, beam and diffuse irradiance, modelled heat index, and how
  much stepping into shade would buy you.
- **Route comparison** — fastest vs balanced vs coolest, with the trade-off
  priced: extra minutes against percent of solar dose avoided. Legs are
  labelled covered / air-conditioned / exposed.
- **Day timeline** — when a specific spot goes in and out of sun today, and
  the shaded share of daylight.
- **Which side of the street** — samples both kerbs and reports the shadier
  one rather than applying a rule of thumb, because the rule inverts here.
- **Live follow mode** — the 📍 button tracks your real position (browser
  geolocation: phones over HTTPS, or localhost) and warns you *before* you
  walk into a long sunny stretch: "sun ahead in 30 m, exposed for 120 m",
  with the nearest covered walkway and its relative direction. Heading is
  taken from the GPS when available and derived from your movement when the
  phone reports none (common at walking pace). Transient GPS noise is
  tolerated; only a permission denial stops the watch.
- **Walk simulator** — every route card carries "Simulate this walk": a
  virtual pedestrian walks the route at 16× while the clock advances in
  real walking time, driving the exact same alert pipeline. It is both a
  demo and the regression test for the live mode.
- **Google/Apple Maps hand-off** — free deep links (no API key, no billing
  account) open the same origin→destination as walking directions in
  Google or Apple Maps. Their tile/JS APIs are deliberately not used: they
  require keyed billing accounts and would replace the one thing this app
  does that they do not — the shade layer.

The client fetches district geometry and the day's sun path once, then
projects shadows itself on every frame, so scrubbing time never touches the
network.

---

## HTTP API

All endpoints return JSON. Times are Hong Kong local (`UTC+8`, no DST);
`t` accepts `YYYY-MM-DDTHH:MM` and defaults to now.

| Endpoint | Purpose |
|---|---|
| `GET /ping` | liveness |
| `GET /api/meta` | dataset stats, districts, places, projection constants |
| `GET /api/sun?lat&lon&t` | solar position, sun times, the HK-specific flags |
| `GET /api/sunpath?lat&lon&date&step` | whole-day sun angles for client scrubbing |
| `GET /api/shade?lat&lon&t` | full spot report incl. sky view factor and heat |
| `GET /api/shadows?bbox&t` | projected shadow polygons |
| `GET /api/geometry?bbox` or `?district` | footprints, covers, peaks |
| `GET /api/network?shade=1&t` | walkable graph, optionally with per-edge sun |
| `GET /api/timeline?lat&lon&date&step` | sun/shade series and merged intervals |
| `GET /api/streetside?a_lat&a_lon&b_lat&b_lon&t` | which kerb to walk on |
| `GET /api/lookahead?lat&lon&heading&t` | live shade radar: state here, 200 m ahead, alert events, nearest covered walkway |
| `GET /api/route?from&to&t[&pref]` | route comparison (`from`/`to` are place ids, or `from_lat`/`from_lon`) |
| `GET /api/isochrone?from&t&max_seconds&pref` | how far you can get staying shaded |
| `GET /api/heat?lat&lon&t[&temp&rh&wind]` | modelled HKHI, sun vs shade |
| `GET /api/weather?t` | HKO conditions, UV, warnings — or labelled fallback |
| `GET /api/search?q` | place search |
| `POST /api/import` | ingest GeoJSON building polygons (off by default) |

```bash
curl 'localhost:8778/api/route?from=western_market_poi&to=pacific_place_poi&t=2026-07-15T14:30'
```

```
fastest   2206 m  29.4 min  shade 66%  covered  7%  dose 649 kJ/m²
balanced  2284 m  30.4 min  shade 94%  covered 34%  dose 283 kJ/m²   +1.0 min, 56% less sun
coolest   2284 m  30.4 min  shade 94%  covered 34%  dose 283 kJ/m²   +1.0 min, 56% less sun
```

One extra minute for 56% less solar dose is the whole argument for the app.

---

## Configuration

| Variable | Default | Effect |
|---|---|---|
| `PORT` | `8778` | listen port (cloud hosts inject this) |
| `SHADE_DATASET` | `data/hongkong.json` | dataset path |
| `SHADE_LIVE_WEATHER` | `1` | set `0` to skip HKO calls entirely |
| `SHADE_ALLOW_IMPORT` | `0` | set `1` to enable `POST /api/import` |

Live weather degrades gracefully: if HKO is unreachable the response carries
`source: "climatology"` and the published monthly normal, never a stale
reading dressed up as current.

---

## The data, honestly

The bundled dataset is **curated, not surveyed**.

- **Named towers** (56) carry real heights and hand-placed footprints.
- **Street blocks** (50 pieces) are generalised ribbons at typical district
  heights, declared relative to the street they line and automatically broken
  at every cross-street — because a cross-street is a gap the sun comes
  straight through, and at the right hour it is the only lit strip on an
  otherwise shaded pavement.
- **Covers** (26), **canopy** (12) and **peaks** (9) are hand-authored from
  documented sources.
- The walking network (195 nodes, 248 edges, 31 km of which 9 km covered) is
  built by noding the declared polylines at their crossings and snapping
  dangling ends.

It is good enough to answer "which side of the street". It is not a LiDAR
surface model, and the app should not be trusted for anything where being
wrong by 20 m matters.

Two known simplifications worth stating: footbridge/street crossings are
noded across levels (routing charges a stair penalty rather than requiring a
mapped staircase), and only seven districts are mapped — Tsuen Wan, which has
the territory's longest continuous covered footbridge network, is not among
them.

### Replacing it with real data

```bash
SHADE_ALLOW_IMPORT=1 python server.py
curl -X POST localhost:8778/api/import \
     -H 'Content-Type: application/json' \
     -d '{"geojson": <FeatureCollection>, "dry_run": true}'
```

The importer reads `height` in metres, or `building:levels` / `NoOfStorey`
multiplied by a 3.2 m floor-to-floor. Suitable sources:

- Lands Department 3D building models via the CSDI portal (`portal.csdi.gov.hk`)
- `data.gov.hk` building footprint datasets
- OpenStreetMap `building:levels` + `height` via Overpass (ODbL — attribute it)

`tools/declash.py --check` then reports any street left running through a
footprint; `--apply` shifts the offenders clear.

---

## Layout

```
solar.py       NOAA solar position, sun times, the zenith-passage window
geo.py         local metre frame, polygon and polyline maths
shade.py       obstacles, covers, terrain, sky view factor, timelines
heat.py        Tmrt, wet bulb, globe temperature, modelled HKHI
hkdata.py      dataset loader, graph builder, GeoJSON import
routing.py     time-dependent shade-aware A*, isochrones
weather.py     HKO adapter with labelled climatology fallback
server.py      stdlib HTTP server + static hosting
static/        canvas map client
tools/declash.py  data maintenance
test_shade.py  50 tests
```

## Verification

Solar output is checked against HKO's published values: solstice noon
altitudes 88.9° / 44.3°, sunrise and sunset to the minute on the solstices and
the March equinox. The heat chain is anchored on the physical identity that
an enclosure at air temperature must return a mean radiant temperature equal
to air temperature. Both are enforced by tests, along with a regression guard
that no street in the dataset runs through a building.

## Attribution

Solar position after the NOAA Solar Calculator. Wet bulb after Stull (2011);
globe temperature after ISO 7726; projected area factor after Fanger. Clear-
sky irradiance after Haurwitz. Weather, UV and warning data from the Hong
Kong Observatory open data API when reachable.

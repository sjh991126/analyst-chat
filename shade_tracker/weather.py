"""Hong Kong Observatory conditions, with an honest offline fallback.

The app is useful without a network -- geometry and solar position are pure
computation -- but shade advice is much better when it knows the UV index and
whether a Very Hot Weather Warning is up. HKO publishes both on its open data
API, so this fetches them when it can and falls back to published monthly
normals when it cannot.

The fallback is always labelled `source: "climatology"` in the response.
Presenting a monthly normal as if it were a live reading would be worse than
having no number at all, and this is exactly the sort of app where somebody
might make a real decision about going outside on it.
"""
import json
import threading
import time
import urllib.error
import urllib.request

HKO_BASE = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php"

# The Labour Department's Heat Stress at Work Warning has its own endpoint,
# and it returns an `hsww1` object ONLY while a warning is actually in force
# -- an empty response means "no warning", not "feed broken".
HSWW_URL = "https://data.weather.gov.hk/weatherAPI/opendata/hsww.php"
TIMEOUT = 6.0
CACHE_TTL = 600.0          # HKO refreshes these feeds roughly every 10 min

# HKO 1991-2020 climatological normals at the Hong Kong Observatory, plus the
# mean daily maximum UV index. Used only when the live feed is unreachable.
NORMALS = {
    1:  {"temp": 16.5, "rh": 70, "uv": 5},
    2:  {"temp": 17.1, "rh": 76, "uv": 5},
    3:  {"temp": 19.4, "rh": 80, "uv": 7},
    4:  {"temp": 23.0, "rh": 82, "uv": 9},
    5:  {"temp": 26.1, "rh": 82, "uv": 11},
    6:  {"temp": 28.1, "rh": 81, "uv": 11},
    7:  {"temp": 28.7, "rh": 79, "uv": 12},
    8:  {"temp": 28.5, "rh": 80, "uv": 11},
    9:  {"temp": 27.7, "rh": 77, "uv": 10},
    10: {"temp": 25.4, "rh": 72, "uv": 8},
    11: {"temp": 21.7, "rh": 68, "uv": 6},
    12: {"temp": 18.0, "rh": 66, "uv": 5},
}

# WHO / HKO UV Index exposure categories.
UV_BANDS = [
    (2.9, "low", "No real protection needed."),
    (5.9, "moderate", "Seek shade around midday; hat and sunscreen."),
    (7.9, "high", "Stay in shade 11:00-16:00. Hat, sunglasses, SPF30+."),
    (10.9, "very high", "Avoid the sun 11:00-16:00. Shade is not optional."),
    (float("inf"), "extreme", "Unprotected skin burns in minutes. Stay under cover."),
]


def uv_band(uv):
    for limit, label, advice in UV_BANDS:
        if uv <= limit:
            return {"index": round(uv, 1), "band": label, "advice": advice}
    return {"index": round(uv, 1), "band": "extreme",
            "advice": UV_BANDS[-1][2]}


class WeatherService:
    """Cached HKO reader. Never raises -- degrades to normals instead."""

    def __init__(self, enabled=True, base=HKO_BASE, timeout=TIMEOUT):
        self.enabled = enabled
        self.base = base
        self.timeout = timeout
        self._lock = threading.Lock()
        self._cache = {}
        self._last_error = None

    def _fetch(self, data_type):
        if data_type == "hsww":
            url = "%s?lang=en" % HSWW_URL
        else:
            url = "%s?dataType=%s&lang=en" % (self.base, data_type)
        req = urllib.request.Request(url, headers={
            "User-Agent": "hk-shade-tracker/1.0 (+open data client)"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _cached(self, data_type):
        now = time.time()
        with self._lock:
            hit = self._cache.get(data_type)
            if hit and now - hit[0] < CACHE_TTL:
                return hit[1]
        if not self.enabled:
            return None
        try:
            payload = self._fetch(data_type)
        except (urllib.error.URLError, urllib.error.HTTPError, OSError,
                ValueError) as exc:
            with self._lock:
                self._last_error = "%s: %s" % (type(exc).__name__, exc)
            return None
        with self._lock:
            self._cache[data_type] = (now, payload)
            self._last_error = None
        return payload

    # -- parsing ----------------------------------------------------------
    @staticmethod
    def _pick_temperature(payload, prefer=("Hong Kong Observatory",
                                           "Happy Valley", "Sha Tin")):
        data = ((payload or {}).get("temperature") or {}).get("data") or []
        by_place = {d.get("place"): d.get("value") for d in data}
        for place in prefer:
            if by_place.get(place) is not None:
                return by_place[place], place
        if data:
            return data[0].get("value"), data[0].get("place")
        return None, None

    @staticmethod
    def _pick_uv(payload):
        uv = (payload or {}).get("uvindex")
        if isinstance(uv, dict):
            data = uv.get("data") or []
            if data:
                return data[0].get("value")
        # HKO sends the string "" for uvindex outside daylight hours.
        return None

    def current(self, when=None):
        """Best available reading. Always returns a dict with `source`."""
        payload = self._cached("rhrread")
        month = (when.month if when else time.localtime().tm_mon)
        normal = NORMALS[month]

        if payload:
            temp, place = self._pick_temperature(payload)
            uv = self._pick_uv(payload)
            rh = (((payload.get("humidity") or {}).get("data") or [{}])[0]
                  .get("value"))
            out = {
                "source": "hko",
                "observed_at": payload.get("updateTime"),
                "station": place,
                "temperature": temp,
                "humidity": rh,
                "uv_index": uv,
                "uv_is_live": uv is not None,
            }
            if uv is None:
                # Night, or the feed omitted it. Do not invent a live value.
                out["uv_index"] = None
                out["uv_note"] = ("HKO publishes UV index only during "
                                  "daylight hours.")
            return out

        return {
            "source": "climatology",
            "observed_at": None,
            "station": "HKO 1991-2020 monthly normal",
            "temperature": normal["temp"],
            "humidity": normal["rh"],
            "uv_index": normal["uv"],
            "uv_is_live": False,
            "note": ("Live Hong Kong Observatory feed unreachable; showing the "
                     "monthly normal for orientation only."),
            "error": self._last_error,
        }

    def warnings(self):
        payload = self._cached("warnsum")
        if not payload:
            return {"source": "climatology", "active": [],
                    "very_hot": False,
                    "note": "Live warning feed unreachable."}
        active = []
        very_hot = False
        for code, item in payload.items():
            if not isinstance(item, dict):
                continue
            name = item.get("name") or code
            if item.get("actionCode") in ("CANCEL",):
                continue
            active.append({"code": code, "name": name,
                           "type": item.get("type"),
                           "issued": item.get("issueTime")})
            blob = "%s %s" % (name, item.get("type") or "")
            if "hot" in blob.lower():
                very_hot = True
        return {"source": "hko", "active": active, "very_hot": very_hot}

    def heat_stress_warning(self):
        """Labour Department Heat Stress at Work Warning, if one is in force.

        The feed carries an `hsww1` object only while a warning is up, so an
        empty payload is a meaningful "none in force" rather than a failure.
        """
        payload = self._cached("hsww")
        if payload is None:
            return {"source": "unavailable", "in_force": False, "band": None}
        item = payload.get("hsww1") if isinstance(payload, dict) else None
        if not item:
            return {"source": "hko", "in_force": False, "band": None}
        name = (item.get("name") or "").lower()
        band = next((b for b in ("black", "red", "amber") if b in name), None)
        return {"source": "hko", "in_force": True, "band": band,
                "name": item.get("name"), "issued": item.get("issueTime"),
                "action": item.get("actionCode")}

    def special_tips(self):
        """Special weather tips -- where the Extremely Hot announcement lands.

        The ~35 C Extremely Hot Weather announcement is not a formal warning
        signal, so it never appears in warnsum. Polling this separately is the
        only way to catch it.
        """
        payload = self._cached("swt")
        if payload is None:
            return {"source": "unavailable", "tips": [], "extremely_hot": False}
        tips = payload.get("swt") if isinstance(payload, dict) else None
        items = []
        if isinstance(tips, list):
            items = [t.get("desc") for t in tips if isinstance(t, dict)]
        elif isinstance(tips, str) and tips:
            items = [tips]
        blob = " ".join(i for i in items if i).lower()
        return {"source": "hko", "tips": items,
                "extremely_hot": "extremely hot" in blob}

    def summary(self, when=None):
        cur = self.current(when)
        warn = self.warnings()
        hsww = self.heat_stress_warning()
        tips = self.special_tips()
        uv = cur.get("uv_index")
        out = {"current": cur, "warnings": warn, "heat_stress": hsww,
               "special_tips": tips}
        if uv is not None:
            out["uv"] = uv_band(float(uv))
        else:
            out["uv"] = None
        out["advice"] = self._advice(cur, warn, uv, hsww, tips)
        return out

    @staticmethod
    def _advice(cur, warn, uv, hsww=None, tips=None):
        tips_out = []
        hsww = hsww or {}
        tips = tips or {}
        if hsww.get("in_force"):
            tips_out.append(
                "%s Heat Stress at Work Warning is in force — the Labour "
                "Department advises rest breaks in shade or air conditioning."
                % (hsww.get("band") or "A").capitalize())
        if tips.get("extremely_hot"):
            tips_out.append("HKO has issued an Extremely Hot Weather "
                            "announcement (around 35 C or above).")
        tips = tips_out
        if warn.get("very_hot"):
            tips.append("Very Hot Weather Warning in force — use the covered "
                        "network, and note that HAD opens temporary heat "
                        "shelters when this is up.")
        if uv is not None and float(uv) >= 8:
            tips.append("UV is very high: unshaded skin burns fast. The "
                        "walkway and subway links below cost only a minute or "
                        "two more.")
        temp = cur.get("temperature")
        if isinstance(temp, (int, float)) and temp >= 31:
            tips.append("Above 31 C with Hong Kong humidity, sweat evaporates "
                        "poorly — air-conditioned legs help more than shade "
                        "alone.")
        if not tips:
            tips.append("Conditions are unremarkable; shade routing still "
                        "trims direct exposure at little cost.")
        return tips

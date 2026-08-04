"""Solar position for Hong Kong, NOAA algorithm, standard library only.

Implements the NOAA Solar Calculator equations (the same ones behind
https://gml.noaa.gov/grad/solcalc/). Accuracy is well under 0.1 deg for
dates within a few centuries of J2000, which is far finer than the
building geometry the shadows are cast from.

Everything public takes/returns plain floats and degrees. Times are
Hong Kong Time (UTC+8, no daylight saving -- HK abolished DST in 1979).

Why the azimuth convention matters here: Hong Kong sits at 22.3 N, which
is *below* the Tropic of Cancer (23.44 N). For roughly seven weeks either
side of the summer solstice the subsolar point is north of Hong Kong, so
the midday sun stands slightly to the NORTH and shadows fall SOUTH -- the
opposite of the temperate-latitude intuition most shade apps are built
around. `solar_position` reports true 0-360 azimuth so callers never have
to encode that assumption; `sun_is_north_at_noon` reports it explicitly.
"""
import math
from datetime import date, datetime, timedelta

HKT_OFFSET_HOURS = 8.0          # Asia/Hong_Kong, fixed, no DST since 1979
HK_LAT = 22.3193
HK_LON = 114.1694

# Zenith angle of the solar disc centre at apparent sunrise/sunset:
# 90 deg + 34' refraction + 16' semi-diameter.
SUNRISE_ZENITH = 90.833

_DEG = math.degrees
_RAD = math.radians


# --------------------------------------------------------------------------
# time helpers
# --------------------------------------------------------------------------
def julian_day(dt_local, tz_offset_hours=HKT_OFFSET_HOURS):
    """Julian Day (including fraction) for a naive *local* datetime."""
    utc = dt_local - timedelta(hours=tz_offset_hours)
    y, m = utc.year, utc.month
    d = (utc.day
         + utc.hour / 24.0
         + utc.minute / 1440.0
         + utc.second / 86400.0
         + utc.microsecond / 86400e6)
    if m <= 2:
        y -= 1
        m += 12
    a = math.floor(y / 100.0)
    # Gregorian correction; every date this app handles is post-1582.
    b = 2 - a + math.floor(a / 4.0)
    return (math.floor(365.25 * (y + 4716))
            + math.floor(30.6001 * (m + 1))
            + d + b - 1524.5)


def julian_century(jd):
    return (jd - 2451545.0) / 36525.0


# --------------------------------------------------------------------------
# solar geometry (NOAA)
# --------------------------------------------------------------------------
def _geom_mean_long_sun(t):
    return (280.46646 + t * (36000.76983 + t * 0.0003032)) % 360.0


def _geom_mean_anomaly_sun(t):
    return 357.52911 + t * (35999.05029 - 0.0001537 * t)


def _eccentricity_earth_orbit(t):
    return 0.016708634 - t * (0.000042037 + 0.0000001267 * t)


def _sun_eq_of_centre(t):
    m = _RAD(_geom_mean_anomaly_sun(t))
    return (math.sin(m) * (1.914602 - t * (0.004817 + 0.000014 * t))
            + math.sin(2 * m) * (0.019993 - 0.000101 * t)
            + math.sin(3 * m) * 0.000289)


def _sun_apparent_long(t):
    true_long = _geom_mean_long_sun(t) + _sun_eq_of_centre(t)
    omega = 125.04 - 1934.136 * t
    return true_long - 0.00569 - 0.00478 * math.sin(_RAD(omega))


def _mean_obliquity_of_ecliptic(t):
    secs = 21.448 - t * (46.8150 + t * (0.00059 - t * 0.001813))
    return 23.0 + (26.0 + secs / 60.0) / 60.0


def _obliquity_correction(t):
    omega = 125.04 - 1934.136 * t
    return _mean_obliquity_of_ecliptic(t) + 0.00256 * math.cos(_RAD(omega))


def solar_declination(t):
    """Solar declination in degrees for Julian century *t*."""
    e = _RAD(_obliquity_correction(t))
    lam = _RAD(_sun_apparent_long(t))
    return _DEG(math.asin(math.sin(e) * math.sin(lam)))


def equation_of_time(t):
    """Equation of time in minutes for Julian century *t*."""
    epsilon = _obliquity_correction(t)
    l0 = _geom_mean_long_sun(t)
    e = _eccentricity_earth_orbit(t)
    m = _geom_mean_anomaly_sun(t)

    y = math.tan(_RAD(epsilon) / 2.0) ** 2
    l0r, mr = _RAD(l0), _RAD(m)

    etime = (y * math.sin(2.0 * l0r)
             - 2.0 * e * math.sin(mr)
             + 4.0 * e * y * math.sin(mr) * math.cos(2.0 * l0r)
             - 0.5 * y * y * math.sin(4.0 * l0r)
             - 1.25 * e * e * math.sin(2.0 * mr))
    return _DEG(etime) * 4.0


def _refraction_correction(elev_deg):
    """Atmospheric refraction, in degrees, to add to true elevation."""
    if elev_deg > 85.0:
        return 0.0
    te = math.tan(_RAD(elev_deg))
    if elev_deg > 5.0:
        corr = 58.1 / te - 0.07 / te ** 3 + 0.000086 / te ** 5
    elif elev_deg > -0.575:
        corr = (1735.0 + elev_deg * (-518.2 + elev_deg *
                (103.4 + elev_deg * (-12.79 + elev_deg * 0.711))))
    else:
        corr = -20.772 / te
    return corr / 3600.0


def solar_position(dt_local, lat=HK_LAT, lon=HK_LON,
                   tz_offset_hours=HKT_OFFSET_HOURS):
    """Sun altitude and azimuth for a naive local datetime.

    Returns a dict with:
      altitude   -- apparent elevation above horizon, degrees (refracted)
      altitude_true -- geometric elevation, degrees (no refraction)
      azimuth    -- degrees clockwise from true north (0=N, 90=E, 180=S, 270=W)
      declination, equation_of_time, hour_angle -- intermediates, for display
    """
    jd = julian_day(dt_local, tz_offset_hours)
    t = julian_century(jd)

    decl = solar_declination(t)
    eot = equation_of_time(t)

    minutes = (dt_local.hour * 60.0 + dt_local.minute
               + dt_local.second / 60.0 + dt_local.microsecond / 6e7)
    # True solar time in minutes, corrected for longitude and time-zone.
    true_solar_time = (minutes + eot + 4.0 * lon
                       - 60.0 * tz_offset_hours) % 1440.0

    hour_angle = true_solar_time / 4.0 - 180.0
    if hour_angle < -180.0:
        hour_angle += 360.0

    lat_r, decl_r, ha_r = _RAD(lat), _RAD(decl), _RAD(hour_angle)
    cos_zenith = (math.sin(lat_r) * math.sin(decl_r)
                  + math.cos(lat_r) * math.cos(decl_r) * math.cos(ha_r))
    cos_zenith = max(-1.0, min(1.0, cos_zenith))
    zenith = _DEG(math.acos(cos_zenith))
    elev_true = 90.0 - zenith

    # Azimuth, degrees clockwise from north (NOAA formulation).
    denom = math.cos(lat_r) * math.sin(_RAD(zenith))
    if abs(denom) > 1e-12:
        arg = ((math.sin(lat_r) * math.cos(_RAD(zenith)) - math.sin(decl_r))
               / denom)
        arg = max(-1.0, min(1.0, arg))
        az_core = _DEG(math.acos(arg))
        azimuth = (az_core + 180.0) % 360.0 if hour_angle > 0.0 \
            else (540.0 - az_core) % 360.0
    else:
        # Sun exactly overhead or at the pole: azimuth is undefined.
        azimuth = 180.0 if lat > decl else 0.0

    return {
        "altitude": elev_true + _refraction_correction(elev_true),
        "altitude_true": elev_true,
        "azimuth": azimuth,
        "declination": decl,
        "equation_of_time": eot,
        "hour_angle": hour_angle,
    }


# --------------------------------------------------------------------------
# sunrise / sunset / solar noon
# --------------------------------------------------------------------------
def _hour_angle_at_zenith(lat, decl, zenith=SUNRISE_ZENITH):
    """Hour angle (deg, positive) when the sun is at *zenith*, or None."""
    lat_r, decl_r = _RAD(lat), _RAD(decl)
    num = math.cos(_RAD(zenith)) - math.sin(lat_r) * math.sin(decl_r)
    den = math.cos(lat_r) * math.cos(decl_r)
    if abs(den) < 1e-12:
        return None
    c = num / den
    if c > 1.0:      # sun never reaches that altitude -- polar night
        return None
    if c < -1.0:     # sun never drops to it -- midnight sun
        return None
    return _DEG(math.acos(c))


def solar_noon(day, lat=HK_LAT, lon=HK_LON, tz_offset_hours=HKT_OFFSET_HOURS):
    """Local datetime of solar noon on *day* (a date)."""
    jd = julian_day(datetime(day.year, day.month, day.day, 12), tz_offset_hours)
    # Two refinement passes: EoT changes slowly, this converges immediately.
    t = julian_century(jd)
    minutes = 720.0 - 4.0 * lon - equation_of_time(t) + 60.0 * tz_offset_hours
    t = julian_century(jd + (minutes - 720.0) / 1440.0)
    minutes = 720.0 - 4.0 * lon - equation_of_time(t) + 60.0 * tz_offset_hours
    return datetime(day.year, day.month, day.day) + timedelta(minutes=minutes)


def sun_times(day, lat=HK_LAT, lon=HK_LON, tz_offset_hours=HKT_OFFSET_HOURS,
              zenith=SUNRISE_ZENITH):
    """Sunrise / solar noon / sunset for *day*.

    Returns a dict of naive local datetimes; sunrise/sunset are None if the
    sun does not cross *zenith* that day (never happens in Hong Kong, but
    the app also renders other latitudes on the world-clock panel).
    """
    noon = solar_noon(day, lat, lon, tz_offset_hours)
    t = julian_century(julian_day(noon, tz_offset_hours))
    decl = solar_declination(t)

    ha = _hour_angle_at_zenith(lat, decl, zenith)
    if ha is None:
        return {"sunrise": None, "solar_noon": noon, "sunset": None,
                "day_length_minutes": 0.0 if abs(lat) > 66 else 1440.0}

    delta = timedelta(minutes=ha * 4.0)
    rise, setting = noon - delta, noon + delta
    # One refinement pass at the crossing times themselves: declination
    # drifts by up to ~0.4 deg between sunrise and sunset near the equinoxes.
    for _ in range(2):
        d_rise = solar_declination(julian_century(julian_day(rise, tz_offset_hours)))
        d_set = solar_declination(julian_century(julian_day(setting, tz_offset_hours)))
        ha_r = _hour_angle_at_zenith(lat, d_rise, zenith)
        ha_s = _hour_angle_at_zenith(lat, d_set, zenith)
        if ha_r is None or ha_s is None:
            break
        rise = noon - timedelta(minutes=ha_r * 4.0)
        setting = noon + timedelta(minutes=ha_s * 4.0)

    return {
        "sunrise": rise,
        "solar_noon": noon,
        "sunset": setting,
        "day_length_minutes": (setting - rise).total_seconds() / 60.0,
    }


# --------------------------------------------------------------------------
# the Hong Kong quirk
# --------------------------------------------------------------------------
def sun_is_north_at_noon(day, lat=HK_LAT, lon=HK_LON,
                         tz_offset_hours=HKT_OFFSET_HOURS):
    """True when the midday sun stands north of the zenith.

    Hong Kong (22.32 N) is south of the Tropic of Cancer, so this holds for
    roughly 3 June - 9 July: solar declination exceeds the latitude and the
    subsolar point is north of the city.

    In that window the sun is north of the zenith not merely at noon but for
    the *whole day* -- when declination exceeds latitude the sun never
    reaches the prime vertical, so its azimuth never enters the 90-270 range
    at all. Shadows therefore point south all day, and the shaded pavement of
    an east-west street is the NORTH one: the north-side buildings cast
    across the pavement at their own feet. For the rest of the year the sun
    spends some or all of the day in the south and the south pavement is the
    shaded one, with the changeover in the shoulder seasons happening twice a
    day rather than once a year.

    The window is latitude-dependent within the territory: about 2 Jun-10 Jul
    on Po Toi (22.17 N) against 6 Jun-7 Jul at Sha Tau Kok (22.56 N), so this
    is evaluated per query point rather than for the city as a whole.
    """
    noon = solar_noon(day, lat, lon, tz_offset_hours)
    decl = solar_declination(julian_century(julian_day(noon, tz_offset_hours)))
    return decl > lat


def zenith_passage_days(year, lat=HK_LAT, lon=HK_LON,
                        tz_offset_hours=HKT_OFFSET_HOURS):
    """The two dates in *year* when the sun passes directly overhead.

    Returns (first, second) dates, or (None, None) outside the tropics.
    These bracket the window in which Hong Kong's noon shadows point south.
    """
    if abs(lat) > 23.44:
        return (None, None)
    crossings = []
    prev = None
    d = date(year, 1, 1)
    while d <= date(year, 12, 31):
        cur = sun_is_north_at_noon(d, lat, lon, tz_offset_hours)
        if prev is not None and cur != prev:
            crossings.append(d)
        prev = cur
        d += timedelta(days=1)
    if len(crossings) >= 2:
        return (crossings[0], crossings[-1])
    return (crossings[0] if crossings else None, None)


def shadow_length_ratio(altitude_deg):
    """Shadow length per unit height. Infinite-ish when the sun is down."""
    if altitude_deg <= 0.15:
        return float("inf")
    return 1.0 / math.tan(_RAD(altitude_deg))


def shadow_bearing(azimuth_deg):
    """Compass bearing shadows point towards, given a solar azimuth."""
    return (azimuth_deg + 180.0) % 360.0

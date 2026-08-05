"""Modelled heat stress, in the units Hong Kong actually uses.

Air temperature cannot tell you whether shade helps -- it reads the same on
both sides of the street. Hong Kong's own index can: the Hong Kong Heat Index
is a WBGT-family measure built from natural wet bulb, globe and dry bulb
temperature, so it carries the solar radiation term and moves when you step
under a footbridge. The Labour Department runs the Heat Stress at Work
Warning on it, with thresholds every worker in the city knows:

    Amber   HKHI 30 to under 32     high heat stress
    Red     HKHI 32 to under 34     very high
    Black   HKHI 34 and above       extremely high

Why this matters more here than in a dry city: at 80% relative humidity sweat
barely evaporates, so the body's main cooling channel is largely disabled and
the radiant term is the one thing left that shade can remove. The sun-to-
shade difference in mean radiant temperature is routinely over 20 K, and this
module prices that in.

IMPORTANT -- what this is not. The numbers here are *modelled* for a specific
spot from geometry plus whatever ambient conditions were supplied. They are
not HKO's measured HKHI, and they are not a Heat Stress at Work Warning.
Official HKHI comes from instrumented stations; the warning is issued by the
Labour Department. Everything returned by this module is labelled `modelled`
and should stay labelled that way in any interface built on it.

References for the chain: Stull (2011) for wet bulb from temperature and
humidity; ISO 7726 for the globe-temperature relation; Fanger's projected
area factor for a standing person.
"""
import math

SIGMA = 5.670374419e-8          # Stefan-Boltzmann, W m^-2 K^-4
BODY_ABSORPTIVITY = 0.70        # shortwave absorption of a clothed person
BODY_EMISSIVITY = 0.97
GROUND_ALBEDO = 0.15            # dark asphalt and granite paving

# Longwave emissivity of the built enclosure -- facades, paving, vehicles.
# Held at 1.0 deliberately: a street canyon behaves as a blackbody cavity
# because what a real surface fails to emit it reflects straight back. Using
# a material emissivity here without also carrying the reflected term makes
# Tmrt read several degrees below air temperature at night, which is wrong.
ENCLOSURE_EMISSIVITY = 1.0

# Natural-wet-bulb correction. Tnw exceeds the psychrometric wet bulb under
# radiant load and falls with wind; these two scalars stand in for that.
# They are the one empirically fitted step in the chain -- treat the output
# as indicative, and see the module docstring.
TNW_RADIANT_COEFF = 0.16
TNW_OFFSET = 0.80

HSWW_BANDS = [
    (30.0, "none", "No Heat Stress at Work Warning band reached."),
    (32.0, "amber", "Amber band: high heat stress. Take rest breaks in shade."),
    (34.0, "red", "Red band: very high heat stress. Shorten time outdoors."),
    (float("inf"), "black",
     "Black band: extremely high heat stress. Avoid non-essential outdoor exertion."),
]


def projected_area_factor(sun_altitude_deg):
    """Fraction of a standing body's area facing the direct beam (Fanger)."""
    a = max(0.0, sun_altitude_deg)
    return 0.308 * math.cos(math.radians(a * (0.998 - a * a / 50000.0)))


def wet_bulb(temp_c, rh_percent):
    """Psychrometric wet-bulb temperature, Stull (2011).

    Valid for roughly 5-50 C and 5-99% RH at sea level, which covers every
    condition this app will ever be asked about in Hong Kong.
    """
    t, rh = float(temp_c), max(1.0, min(100.0, float(rh_percent)))
    return (t * math.atan(0.151977 * math.sqrt(rh + 8.313659))
            + math.atan(t + rh)
            - math.atan(rh - 1.676331)
            + 0.00391838 * rh ** 1.5 * math.atan(0.023101 * rh)
            - 4.686035)


def mean_radiant_temperature(temp_c, sun_altitude_deg, beam_horizontal,
                             diffuse, sky_view_factor, shade_fraction,
                             cloudy=False):
    """Mean radiant temperature for a standing person, degrees C.

    *beam_horizontal* and *diffuse* are the two irradiance components from
    `shade.solar_load` -- beam already reduced by whatever is blocking it.
    """
    alt = max(0.0, sun_altitude_deg)
    svf = max(0.0, min(1.0, sky_view_factor))
    sin_a = math.sin(math.radians(alt))

    # Direct beam normal to the sun, recovered from its horizontal component.
    beam_normal = beam_horizontal / sin_a if sin_a > 0.02 else 0.0
    fp = projected_area_factor(alt)

    global_horizontal = beam_horizontal + diffuse

    # Incident shortwave on a standing body: the beam across its projected
    # area, plus sky diffuse and ground-reflected over the two hemispheres.
    # The 0.5 factors are the isotropic view factors for an upright cylinder.
    shortwave = (fp * beam_normal
                 + 0.5 * svf * diffuse
                 + 0.5 * GROUND_ALBEDO * global_horizontal)

    # Paving runs hotter than air in proportion to the sun it is taking. Bare
    # granite and asphalt in a Hong Kong summer sit well above air temp, and
    # that surplus is re-radiated straight back at knee height.
    surface_c = temp_c + 12.0 * (1.0 - shade_fraction) * global_horizontal / 900.0
    sky_emissivity = 0.95 if cloudy else 0.85

    # Incident longwave: the sky over the visible fraction of the dome,
    # facades and ground over the rest. A clear subtropical sky radiates as
    # if colder than the air, which is why an open plaza at night cools and a
    # narrow canyon does not.
    longwave = (svf * sky_emissivity * SIGMA * (temp_c + 273.15) ** 4
                + (1.0 - svf) * ENCLOSURE_EMISSIVITY * SIGMA
                * (surface_c + 273.15) ** 4)

    absorbed = BODY_ABSORPTIVITY * shortwave + BODY_EMISSIVITY * longwave
    return (absorbed / (BODY_EMISSIVITY * SIGMA)) ** 0.25 - 273.15


def globe_temperature(tmrt_c, temp_c, wind_mps, diameter=0.15, emissivity=0.95):
    """Invert the ISO 7726 relation to get globe temperature from Tmrt."""
    v = max(0.1, float(wind_mps))
    coeff = 1.1e8 * v ** 0.6 / (emissivity * diameter ** 0.4)
    target = (tmrt_c + 273.15) ** 4
    tg = max(temp_c, tmrt_c)
    for _ in range(24):
        f = (tg + 273.15) ** 4 + coeff * (tg - temp_c) - target
        df = 4.0 * (tg + 273.15) ** 3 + coeff
        step = f / df
        tg -= step
        if abs(step) < 1e-4:
            break
    return tg


def natural_wet_bulb(temp_c, rh_percent, globe_c):
    tw = wet_bulb(temp_c, rh_percent)
    return tw + TNW_RADIANT_COEFF * (globe_c - temp_c) + TNW_OFFSET


def hkhi(temp_c, rh_percent, wind_mps, sun_altitude_deg, beam_horizontal,
         diffuse, sky_view_factor=1.0, shade_fraction=0.0, cloudy=False):
    """Modelled Hong Kong Heat Index and its intermediate terms."""
    tmrt = mean_radiant_temperature(temp_c, sun_altitude_deg, beam_horizontal,
                                    diffuse, sky_view_factor, shade_fraction,
                                    cloudy)
    tg = globe_temperature(tmrt, temp_c, wind_mps)
    tnw = natural_wet_bulb(temp_c, rh_percent, tg)
    index = 0.7 * tnw + 0.2 * tg + 0.1 * temp_c
    return {
        "hkhi": round(index, 1),
        "tmrt": round(tmrt, 1),
        "globe": round(tg, 1),
        "natural_wet_bulb": round(tnw, 1),
        "wet_bulb": round(wet_bulb(temp_c, rh_percent), 1),
        "air": round(float(temp_c), 1),
        "modelled": True,
    }


def hsww_band(index):
    for limit, name, advice in HSWW_BANDS:
        if index < limit:
            return {"band": name, "advice": advice}
    return {"band": "black", "advice": HSWW_BANDS[-1][2]}


def shade_benefit(temp_c, rh_percent, wind_mps, sun_altitude_deg,
                  clear_sky_beam, clear_sky_diffuse, svf_sun=0.9,
                  svf_shade=0.35):
    """How much heat index a step into shade actually buys, at one spot.

    This is the number that makes the case: not "it is 33 degrees", which is
    true on both pavements, but "the modelled heat index drops 4.6 degrees
    and that crosses out of the Red band".
    """
    lit = hkhi(temp_c, rh_percent, wind_mps, sun_altitude_deg,
               clear_sky_beam, clear_sky_diffuse, svf_sun, 0.0)
    shaded = hkhi(temp_c, rh_percent, wind_mps, sun_altitude_deg,
                  0.0, clear_sky_diffuse, svf_shade, 1.0)
    delta = lit["hkhi"] - shaded["hkhi"]
    return {
        "sun": dict(lit, **hsww_band(lit["hkhi"])),
        "shade": dict(shaded, **hsww_band(shaded["hkhi"])),
        "delta": round(delta, 1),
        "tmrt_delta": round(lit["tmrt"] - shaded["tmrt"], 1),
        "crosses_band": lit["hkhi"] >= 30.0 > shaded["hkhi"]
        or (hsww_band(lit["hkhi"])["band"] != hsww_band(shaded["hkhi"])["band"]),
    }

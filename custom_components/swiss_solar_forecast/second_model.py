"""A second weather model beside the MeteoSwiss local forecast.

In summer the weather models agree with each other and with the sky. In
winter, when fog and low stratus lie over the plateau, they do not, and
two models together are off by less than one alone. This module reads the
radiation of ICON-EU, the European model of Germany's National
Meteorological Service (DWD), and mixes it into the MeteoSwiss forecast.

DWD publishes the model as files covering all of Europe. The point
forecast of open-meteo.com serves the same values for one place in a
single small answer; its free service is for non-commercial use, needs
no key and asks to be named as the source (CC BY 4.0). Because the place
leaves the house with the question, this is an option that is off until
someone switches it on, and the place is rounded to about a kilometre.

The share of the second model follows the season, by the height of the
sun at noon: a quarter in summer, three quarters in the darkest weeks.
Held against what six measurement stations of the plateau received from
autumn 2025 to December 2026, that share did as well as or better than
the MeteoSwiss model alone in every season.

Hours the second model does not reach stay as MeteoSwiss forecast them.
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import aiohttp

from .const import USER_AGENT
from .solar import clear_sky_hour, low_sun

URL = "https://api.open-meteo.com/v1/forecast"
MODEL = "icon_eu"
NAME = "ICON-EU (DWD) via Open-Meteo"
DAYS = 5  # the reach of the model
READ_EVERY = timedelta(hours=3)  # the model has a new run every three hours
RETRY = timedelta(minutes=30)
MAX_AGE = timedelta(hours=12)  # an answer older than this is not mixed in any more
SHARE_SUMMER = 0.25
SHARE_WINTER = 0.75
# How far apart the two models' days may lie, as a share of a cloudless day: up
# to the first figure they agree, from the second on they do not. On 1206 days
# of six stations (two winters) the forecast was off by more than a fifth of a
# cloudless day on 19 % of the days below, on 27 % between and on 33 % above.
APART_CLOSE = 0.06
APART_FAR = 0.16
_PLACE_DIGITS = 2  # of the coordinates sent: about a kilometre
_LIMIT = 200_000  # bytes: an answer has some ten thousand
_MAX_RADIATION = 1500.0  # W/m²: more is no hourly mean
_TIMEOUT = aiohttp.ClientTimeout(total=20, sock_connect=10)

Radiation = dict[datetime, tuple[float, float | None]]  # hour end -> global, diffuse radiation in W/m²


class SecondModelError(Exception):
    """The second model could not be read or made no sense."""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return max(0.0, float(value)) if value <= _MAX_RADIATION else None


def parse(body: bytes) -> Radiation:
    """The hours of an answer: hour end -> (global, diffuse) in W/m²."""
    try:
        hourly = json.loads(body)["hourly"]
        times, ghi, dhi = hourly["time"], hourly["shortwave_radiation"], hourly["diffuse_radiation"]
        ends = [datetime.fromtimestamp(int(stamp), UTC) for stamp in times]
        rows = list(zip(ends, ghi, dhi, strict=True))
    except (KeyError, TypeError, ValueError, OverflowError, OSError) as err:
        raise SecondModelError(f"answer not understood: {err!r}") from err
    out: Radiation = {}
    for end, value, diffuse in rows:
        if (known := _number(value)) is not None:
            out[end] = (known, _number(diffuse))
    if not out:
        raise SecondModelError("answer without radiation")
    return out


def describe_error(err: BaseException) -> str:
    """What went wrong with a request, in a few words. Not str(err): aiohttp
    writes the address of the request into some of its messages, and that
    holds the place, which has no business in a log."""
    if isinstance(err, aiohttp.ClientResponseError):
        return f"HTTP {err.status} {err.message or ''}".rstrip()
    if isinstance(err, TimeoutError):
        return "timeout"
    return str(err) or type(err).__name__


async def async_fetch(session: aiohttp.ClientSession, lat: float, lon: float) -> tuple[Radiation, int]:
    """The radiation the second model has for a place, and the bytes it took."""
    params = {
        "latitude": f"{lat:.{_PLACE_DIGITS}f}",
        "longitude": f"{lon:.{_PLACE_DIGITS}f}",
        "hourly": "shortwave_radiation,diffuse_radiation",
        "models": MODEL,
        "forecast_days": str(DAYS),
        "timeformat": "unixtime",
        "timezone": "UTC",
    }
    try:
        async with session.get(URL, params=params, headers={"User-Agent": USER_AGENT}, timeout=_TIMEOUT) as resp:
            if resp.status != 200:
                raise SecondModelError(f"HTTP {resp.status}")
            body = await resp.read()
    except (aiohttp.ClientError, TimeoutError) as err:
        raise SecondModelError(describe_error(err)) from err
    if len(body) > _LIMIT:
        raise SecondModelError("answer too large")
    return parse(body), len(body)


def apart(
    ghi: Iterable[tuple[datetime, float | None]], other: Radiation, lat: float, lon: float, day_of: Callable[[datetime], date]
) -> dict[date, float]:
    """How far the two models are apart on each day both have in full: the
    difference of their radiation as a share of a cloudless day's. `day_of`
    gives the local day of a moment."""
    days: dict[date, list[float]] = {}
    gaps: set[date] = set()
    if not other:
        return {}
    for end, value in ghi:
        start = end - timedelta(hours=1)
        clear = clear_sky_hour(start, lat, lon)
        if clear <= 0:
            continue
        day = day_of(start)
        found = other.get(end)
        if value is None or found is None:
            gaps.add(day)
            continue
        sums = days.setdefault(day, [0.0, 0.0])
        sums[0] += value - found[0]
        sums[1] += clear
    return {day: abs(sums[0]) / sums[1] for day, sums in days.items() if day not in gaps}


def confidence(distance: float | None) -> str | None:
    """What the distance of the two models says of a day's forecast."""
    if distance is None:
        return None
    return "high" if distance < APART_CLOSE else "medium" if distance < APART_FAR else "low"


def share(when: datetime, lat: float) -> float:
    """The share of the second model in the forecast of a day."""
    return SHARE_SUMMER + (SHARE_WINTER - SHARE_SUMMER) * low_sun(when, lat)


def mixed(
    ghi: dict[datetime, float | None], dhi: dict[datetime, float | None], other: Radiation, lat: float
) -> tuple[dict[datetime, float | None], dict[datetime, float | None]]:
    """The global and the diffuse radiation (by hour end) of both models
    together. An hour only one of them knows stays as it is; the diffuse
    share is mixed where both have it, and never exceeds the global."""
    new_ghi, new_dhi = dict(ghi), dict(dhi)
    for end, value in ghi.items():
        found = other.get(end)
        if value is None or found is None:
            continue
        part = share(end, lat)
        total = (1.0 - part) * value + part * found[0]
        new_ghi[end] = total
        diffuse = dhi.get(end)
        if diffuse is None:
            continue
        if found[1] is not None:
            diffuse = (1.0 - part) * diffuse + part * found[1]
        elif value > 0:
            diffuse *= total / value  # the same share of the light as before
        new_dhi[end] = min(diffuse, total)
    return new_ghi, new_dhi

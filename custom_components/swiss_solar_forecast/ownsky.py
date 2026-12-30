"""The sky over the plant, told from the plant itself.

A measurement station sees the sky some kilometres away; the plant sees its
own. What the yield meter counted in the last hour is turned back into the
light that must have fallen on the modules: for a sky from pitch dark to
cloudless the plant's output is computed as the forecast computes it, with
the factor learned for this plant, and the sky whose output matches the
meter is the one overhead. The result is the share of a cloudless sky's
radiation, the same figure a station gives, and it is carried forward the
same way in the season of low sun (see `nowcast`).

Set against 344 daylight hours of a plant on the plateau in November and
December, 7 km from its station, the next hour was forecast with 71 %
accuracy by the station, 75 % by the plant and 76 % by both together (41 %
by the weather models of the day before).

Nothing is told when the meter moves in big steps, when the inverter is at
its limit (the light may be anything above it), when the sun is too low or
when it does not reach the modules.

Pure arithmetic and plain data, so it can be tested without Home Assistant.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .nowcast import MIN_ELEVATION, SKY_MAX, SKY_MIN_CLEAR, WINDOW, Correction
from .solar import Plane, beam_fraction, clear_sky, low_sun, plane_irradiance, plane_power_kw, sky_view_factor, sun_position

SAMPLE_MINUTES = 10  # the meter is read this often
MIN_SPAN = timedelta(minutes=30)  # between the first and the last reading used
MIN_MOVES = 3  # readings in the window that showed an increase: a meter that moves once an hour tells no sky
MIN_SAMPLES = 24  # hours the calibration has to have learned: before that a wrong factor would pass for a cloud
MIN_CLEAR_SHARE = 0.04  # of the peak power a cloudless sky has to give: below it the shade of a chimney decides
# With the sun behind a ridge or behind the roof a plant makes more under thin
# cloud than under a blue sky: a cloudless sky has to stand out from a half grey one.
MIN_CONTRAST = 1.3
_AT_LIMIT = 0.95  # of the inverter limit: from here on the output says nothing about the light
_GRID = 0.05  # the shares of a cloudless sky the output is computed for
_STEP = timedelta(minutes=SAMPLE_MINUTES)


@dataclass
class Readings:
    """The meter's readings of the last hour, every ten minutes."""

    values: list[tuple[datetime, float]] = field(default_factory=list)  # (when, Wh), oldest first

    def add(self, when: datetime, reading_wh: float | None) -> None:
        """Take in a reading; a meter that is away leaves a gap, one that starts anew starts the window anew."""
        if reading_wh is None:
            return
        if self.values and (reading_wh < self.values[-1][1] or when <= self.values[-1][0]):
            self.values = []
        self.values = [(at, wh) for at, wh in self.values if when - at <= WINDOW + _STEP / 2]
        self.values.append((when, reading_wh))

    def counted(self) -> tuple[datetime, datetime, float] | None:
        """The stretch the meter was seen moving in and the Wh counted in
        it: from the reading of one increase to the reading of the last,
        so that a meter that reports every quarter of an hour is not cut
        in the middle. None when there is too little to go by."""
        moved = [index for index in range(1, len(self.values)) if self.values[index][1] > self.values[index - 1][1]]
        if len(moved) < MIN_MOVES:
            return None
        # an increase right after the first reading was counted from it on
        first, last = moved[0] - 1, moved[-1]
        if self.values[last][0] - self.values[first][0] < MIN_SPAN:
            return None
        return self.values[first][0], self.values[last][0], self.values[last][1] - self.values[first][1]


def clear_share(
    counted: tuple[datetime, datetime, float],
    planes: list[Plane],
    lat: float,
    lon: float,
    horizon: Callable[[float], float] | None = None,
    limit_kw: float = 0.0,
    temperature: Callable[[datetime], float | None] = lambda _when: None,
    factor: Callable[[datetime], float] = lambda _when: 1.0,
) -> float | None:
    """The share of a cloudless sky's radiation that makes the plant count
    this much in this stretch of time; None when it cannot be told.
    `factor` is the learned factor at a moment, `limit_kw` the plant's
    inverter limit (0: none)."""
    begin, end, wh = counted
    hours = (end - begin).total_seconds() / 3600.0
    if hours <= 0 or not planes or sun_position(end, lat, lon).elevation < MIN_ELEVATION:
        return None
    if limit_kw <= 0 and all(plane.inverter_kw > 0 for plane in planes):
        limit_kw = sum(plane.inverter_kw for plane in planes)
    if limit_kw > 0 and wh >= _AT_LIMIT * limit_kw * 1000.0 * hours:
        return None
    count = max(1, round((end - begin) / _STEP))
    middles = [begin + (end - begin) * (index + 0.5) / count for index in range(count)]
    views = [sky_view_factor(plane, horizon) for plane in planes]
    steps = []
    for when in middles:
        sun = sun_position(when, lat, lon)
        beam = 1.0 if horizon is None or sun.elevation > horizon(sun.azimuth) else 0.0
        steps.append((sun, beam, clear_sky(when, lat, lon), temperature(when), factor(when)))
    if sum(step[2] for step in steps) / count < SKY_MIN_CLEAR:
        return None

    def output(share: float) -> float:
        """Wh of the stretch under this share of a cloudless sky."""
        total = 0.0
        for sun, beam, clear, air, learned in steps:
            power = sum(plane_power_kw(plane_irradiance(share * clear, None, sun, plane, beam, view), air, plane) for plane, view in zip(planes, views))
            power *= learned
            total += min(power, limit_kw) if limit_kw > 0 else power
        return total / count * hours * 1000.0

    bright = output(1.0)
    if bright < MIN_CLEAR_SHARE * sum(plane.kwp for plane in planes) * 1000.0 * hours or bright < MIN_CONTRAST * output(0.5):
        return None
    below, share = 0.0, 0.0
    while share < SKY_MAX:
        share = min(SKY_MAX, share + _GRID)
        above = output(share)
        if above >= wh:
            return round(share - (above - wh) / max(above - below, 1e-9) * _GRID, 3) if above > below else round(share, 3)
        below = above
    return SKY_MAX


def correction(share: float | None, measured_at: datetime, expected: float | None, lat: float, lon: float) -> Correction | None:
    """The plant's word in the form of a station's: only the sky, carried
    forward in the season of low sun. In summer, when clouds come and go,
    it says nothing the forecast has any use for."""
    season = low_sun(measured_at, lat)
    if share is None or season <= 0:
        return None
    return Correction(
        ratio=1.0,
        measured=round(share * clear_sky(measured_at - WINDOW / 2, lat, lon), 1),
        expected=round(expected or 0.0, 1),
        measured_at=measured_at,
        trust=1.0,
        comparable=False,
        sky=max(0.0, share),
        season=round(season, 3),
    )


def together(found: Iterable[Correction | None]) -> Correction | None:
    """The station's and the plant's word as one: the mean of the skies
    both saw, with the weight of a sensor on the spot. The station's ratio
    stays the station's."""
    known = [one for one in found if one is not None]
    if len(known) < 2:
        return known[0] if known else None
    station, plant = known[0], known[1]
    if station.sky is None or plant.sky is None:
        return station if plant.sky is None else station.with_sky(plant.sky, plant.measured_at, plant.season)
    return station.with_sky((station.sky + plant.sky) / 2, max(station.measured_at, plant.measured_at), plant.season)

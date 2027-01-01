"""The data coordinator: reads the radiation, temperature, precipitation
and wind series of the entry's forecast point whenever MeteoSwiss publishes
a new model run, and turns them into the hourly output of every plane of
the plant and of the plant as a whole.

Four things refine that output, all optional: the terrain horizon of the
place (read once from the swisstopo elevation model, it blocks the direct
beam while the sun stands behind a mountain), the snow on the modules
(followed hour by hour from precipitation, temperature and irradiance),
the radiation a measurement station nearby recorded (the last hour
corrects the hours just ahead, and over the days it shows what the
weather model gets wrong under a clear, a mixed and a grey sky, which
corrects the hours further ahead) and the self-calibration against the
plant's own energy meter (a factor per place of the sun in the sky,
learned from what was forecast and what was counted). With the meter the
coordinator also keeps the record of how well the forecast did.

The forecast's cloud layers tell the hours under low stratus, the grey
lid over the plateau. They are shown, and with the meter they are learned
apart from the rest. The layers only mark hours and move slowly, so they
are read with every third run.

An hour that is over stays as it was forecast when it ended: later runs
leave it alone, and with the meter the day's sum takes what was counted
in it. All of it lives in a small store of the entry, so a restart loses
nothing.

On request a second weather model is mixed in: one small request every
three hours, and when it does not answer, MeteoSwiss alone.

It wakes every 15 minutes, asks with one HEAD request whether a new run
exists (with a second one in the minutes after the full hour, while the
run of that hour is not out yet) and reads the files only then, with
range requests. While the sun
is up the same wake reads the station's small file of the day. The temperature
file is laid out so that a read costs many times what the others cost; its
series is kept and read again every few hours only. What a read cost is
kept for the diagnostics, so the traffic stays visible.

A station's sensor has its own shade: a tree or a ridge the sun passes
behind. The station's record of the year shows where in the sky that is;
it is read once (some megabytes), then once a day its tail with the days
added since. What the station measures while the sun stands there is left
out of the correction and of what the weather model is judged by."""
from __future__ import annotations

import asyncio
import logging
from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import bias, fog, nowcast, ownsky, second_model
from .accuracy import Accuracy
from .bias import SkyBias
from .calibration import Calibration, energy_wh, sun_bin
from .const import (
    ALBEDO_SNOW,
    CONF_AZIMUTH,
    CONF_DAMPING,
    CONF_HORIZON,
    CONF_INVERTER_KW,
    CONF_KWP,
    CONF_LOSSES,
    CONF_PLANE_ID,
    CONF_PLANE_LABEL,
    CONF_PLANES,
    CONF_PLANT_INVERTER_KW,
    CONF_POINT_HEIGHT,
    CONF_POINT_ID,
    CONF_POINT_LAT,
    CONF_POINT_LON,
    CONF_POINT_TYPE,
    CONF_ROOF_IRRADIATION,
    CONF_ROOF_MONTHLY,
    CONF_SECOND_MODEL,
    CONF_SNOW,
    CONF_STATION,
    CONF_TILT,
    CONF_YIELD_SENSOR,
    DEFAULT_AZIMUTH,
    DEFAULT_DAMPING,
    DEFAULT_LOSSES,
    DEFAULT_TILT,
    DOMAIN,
    HOURLY_PARAMS,
    KEPT_PARAM_HOURS,
    KEPT_PARAMS,
    PARAM_CLOUD_LOW,
    PARAM_CLOUD_MID,
    PARAM_DIFFUSE,
    PARAM_GLOBAL,
    PARAM_PRECIPITATION,
    PARAM_TEMPERATURE,
    PARAM_WIND,
)
from .frozen import Frozen
from .horizon import Horizon, HorizonError, async_fetch_horizon
from .issues import IssueReporter
from .ogd import (
    OgdError,
    OgdUnavailable,
    ReadStats,
    RecordPart,
    async_catalogue_latest_run,
    async_fetch_forecast,
    async_fetch_station_history,
    async_fetch_station_radiation,
    async_fetch_station_record,
    async_fetch_stations,
    async_find_latest_run,
    distance_km,
    parse_station_record,
)
from .skyview import SkyView
from .snow import COVER_SHOWN, GROUND_SNOW_MM, SnowState, rearranged
from .solar import HourForecast, Plane, forecast_hours, clear_sky_hour, low_sun, plane_power_kw, sun_position
from .sonnendach import typical_day_kwh

_LOGGER = logging.getLogger(__name__)

_CHECK_INTERVAL = timedelta(minutes=15)
# A kept run older than this is no forecast any more: the entities go unavailable.
_FORECAST_MAX_AGE = timedelta(hours=12)
# A run caught while it was still being uploaded lacks some files: they are asked for again on
# the next wakes, this many times per run. A file that did not come by then is not run after in
# the runs that follow, until it could be read once.
_MISSING_RETRIES = 4
# A costly series is read again when the run it came from is this old.
_KEPT_PARAM_AGE = {param: timedelta(hours=hours) for param, hours in KEPT_PARAM_HOURS.items()}
# The terrain is read once; after a failure the next try waits, longer each time.
_HORIZON_RETRY = timedelta(hours=6)
_HORIZON_RETRY_MAX = timedelta(days=7)
# The measurement station is chosen once and looked for again after this long (stations come and go).
_STATION_CHECK = timedelta(days=30)
_STATION_RECHECK = timedelta(days=1)  # when a nearer station did not answer while the choice was made
# After a failure the station is left alone for a while: its file briefly, the choice longer.
_STATION_RETRY = timedelta(minutes=30)
_STATION_CHOICE_RETRY = timedelta(hours=6)
# The station's record is read whole once, then once a day its tail. When that brings
# nothing new (the day's rows are not out yet) or fails, the next try waits.
_RECORD_RETRY = timedelta(hours=3)
_RECORD_WHOLE_DAYS = 150  # days behind from which the whole record is read again, not its tail
_RECORD_SHORT_DAYS = 60  # this early in a year the record is short: the end of the year before tells the low sun's part
# Once the station's shade is known, what was learned while it passed for clouds is dropped, back to this many days.
_SETTLE_DAYS = 30
# The correction in force at the end of an hour came from what the station measured up to this long before.
_SETTLE_REACH = timedelta(minutes=90)
# Hours this far ahead are noted, so that an hour is known as it was forecast when it ended.
_FROZEN_AHEAD = timedelta(hours=24)
_SAVE_DELAY = 10  # seconds: several changes in a row are written once
_HOUR = timedelta(hours=1)
# The meter against the snow: modules the forecast shows at least half covered
# that deliver this share of their snow-free output are free after all.
_SNOW_REFUTED_COVER = 0.5
_SNOW_REFUTED_SHARE = 0.6
STORE_VERSION = 1


def storage_key(entry_id: str) -> str:
    """Where an entry keeps its terrain horizon, its snow, its finished hours, its station and what was learned from its meter."""
    return f"{DOMAIN}.{entry_id}"


def _kept_station(data: object) -> dict[str, Any]:
    """The station chosen earlier, when what was kept makes sense (an empty `abbr`: none in reach)."""
    if not isinstance(data, dict):
        return {}
    try:
        checked = datetime.fromisoformat(str(data["checked"]))
        if checked.tzinfo is None:
            return {}
        return {
            "abbr": str(data["abbr"]),
            "name": str(data.get("name") or ""),
            "distance_km": float(data.get("distance_km") or 0.0),
            "height": None if data.get("height") is None else float(data["height"]),
            "checked": checked.isoformat(),
            "at": [float(data["at"][0]), float(data["at"][1])],
        }
    except (KeyError, IndexError, TypeError, ValueError):
        return {}


def _with_record(kept: dict[str, Any], station: str, lat: float, lon: float, parts: list[RecordPart], before: date) -> tuple[SkyView, int, bool]:
    """A station's view with the days of some pieces of its record taken
    in: the view, the days taken, and whether the pieces reached back to
    the last day the view had. Runs in the executor: the record of a year
    has some 50 000 rows."""
    view = SkyView.from_dict(kept, station, lat, lon)
    taken = 0
    reached = True
    for index, part in enumerate(parts):
        values = parse_station_record(part)
        if index == 0 and values and view.covered:
            first = (min(end for end, _value in values) - timedelta(minutes=10)).date()
            reached = first <= date.fromisoformat(view.covered) + timedelta(days=1)
        taken += view.take(values, before)
    return view, taken, reached


def _bins_under_shade(kept: dict[str, Any], station: str, lat: float, lon: float, now: datetime) -> set[str]:
    """The parts of the sky (as the calibration keeps them) of the hours of
    the last weeks whose correction could come from values the station
    measured in the shade. Runs in the executor: thousands of places of
    the sun are looked at."""
    view = SkyView.from_dict(kept, station, lat, lon)
    step = timedelta(minutes=10)
    steps = int(_SETTLE_REACH / step)
    bins: set[str] = set()
    first = now.replace(minute=0, second=0, microsecond=0) - timedelta(days=_SETTLE_DAYS)
    for index in range(_SETTLE_DAYS * 24):
        start = first + _HOUR * index
        if sun_position(start + _HOUR / 2, lat, lon).elevation <= 0:
            continue
        ends = [start + _HOUR - step * n for n in range(steps)]
        if any(sun_position(end, lat, lon).elevation >= nowcast.MIN_ELEVATION and not view.usable([(end, 0.0)]) for end in ends):
            bins.add(sun_bin(start, lat, lon))
    return bins


@dataclass
class PlaneConfig:
    """One plane of the plant as configured, with its cadastre data if any."""

    index: int
    label: str
    plane: Plane
    roof_irradiation: float = 0.0  # kWh/m²/a on the plane, from the cadastre
    roof_monthly: dict[int, float] = field(default_factory=dict)  # month -> percent of the year
    raw: dict[str, Any] = field(default_factory=dict)
    # the plane's own id: it stays when other planes are removed, `index` (the place in the list) does not
    key: str = ""

    @property
    def has_roof(self) -> bool:
        return self.roof_irradiation > 0 and len(self.roof_monthly) == 12

    def typical_day_wh(self, day: date) -> float | None:
        kwh = typical_day_kwh(
            self.plane.kwp, self.roof_irradiation, self.roof_monthly, day.month, monthrange(day.year, day.month)[1], self.plane.losses, self.plane.damping
        )
        return None if kwh is None else kwh * 1000.0


def _f(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def plane_from_dict(raw: dict[str, Any]) -> Plane:
    return Plane(
        kwp=_f(raw.get(CONF_KWP), 0.0),
        azimuth=_f(raw.get(CONF_AZIMUTH), DEFAULT_AZIMUTH),
        tilt=_f(raw.get(CONF_TILT), DEFAULT_TILT),
        losses=_f(raw.get(CONF_LOSSES), DEFAULT_LOSSES),
        inverter_kw=_f(raw.get(CONF_INVERTER_KW), 0.0),
        damping=_f(raw.get(CONF_DAMPING), DEFAULT_DAMPING),
    )


def planes_from_entry(entry: ConfigEntry) -> list[PlaneConfig]:
    """The planes as configured: the options' list wins over the data's."""
    raw_planes = entry.options.get(CONF_PLANES) or entry.data.get(CONF_PLANES) or []
    out: list[PlaneConfig] = []
    for index, raw in enumerate(raw_planes):
        if not isinstance(raw, dict):
            continue
        monthly: dict[int, float] = {}
        for k, v in (raw.get(CONF_ROOF_MONTHLY) or {}).items():
            try:
                monthly[int(k)] = float(v)
            except (TypeError, ValueError):
                continue
        out.append(
            PlaneConfig(
                index=index,
                label=str(raw.get(CONF_PLANE_LABEL) or f"Plane {index + 1}"),
                plane=plane_from_dict(raw),
                roof_irradiation=_f(raw.get(CONF_ROOF_IRRADIATION), 0.0),
                roof_monthly=monthly,
                raw=raw,
                key=str(raw.get(CONF_PLANE_ID) or index + 1),
            )
        )
    return out


@dataclass
class Series:
    """The hourly output of one plane, or of the plant."""

    hours: list[HourForecast] = field(default_factory=list)
    # finished hours the yield meter counted (hour start -> Wh): in a day's sum they take the forecast's place
    measured: dict[datetime, float] = field(default_factory=dict)

    def day_energy_wh(self, day: date) -> float | None:
        values = [self.measured.get(h.start, h.energy_wh) for h in self.hours if dt_util.as_local(h.start).date() == day]
        return sum(values) if values else None

    def remaining_today_wh(self, now: datetime) -> float | None:
        """What is still to come today: the current hour pro rata, later hours whole."""
        today = dt_util.as_local(now).date()
        total = 0.0
        seen = False
        for h in self.hours:
            if dt_util.as_local(h.start).date() != today:
                continue
            seen = True
            end = h.start + timedelta(hours=1)
            if end <= now:
                continue
            if h.start <= now:
                total += h.energy_wh * (end - now).total_seconds() / 3600
            else:
                total += h.energy_wh
        return total if seen else None

    def hour_at(self, when: datetime) -> HourForecast | None:
        for h in self.hours:
            if h.start <= when < h.start + timedelta(hours=1):
                return h
        return None

    def peak(self, day: date) -> HourForecast | None:
        hours = [h for h in self.hours if dt_util.as_local(h.start).date() == day]
        return max(hours, key=lambda h: h.power_kw) if hours else None

    def best_window(self, day: date, length: int) -> tuple[datetime, float] | None:
        """The `length` hours in a row of a local day with the most forecast
        energy: their start and their Wh. The earliest such run wins a tie;
        none on a day without yield or with fewer hours than that."""
        hours = sorted((h for h in self.hours if dt_util.as_local(h.start).date() == day), key=lambda h: h.start)
        best: tuple[datetime, float] | None = None
        for first in range(len(hours) - length + 1):
            run = hours[first : first + length]
            if run[-1].start - run[0].start != timedelta(hours=length - 1):
                continue  # a gap in the series
            energy = sum(h.energy_wh for h in run)
            if energy > 0 and (best is None or energy > best[1]):
                best = (run[0].start, energy)
        return best

    def daily_kwh(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for h in self.hours:
            day = dt_util.as_local(h.start).date().isoformat()
            out[day] = out.get(day, 0.0) + self.measured.get(h.start, h.energy_wh)
        return {day: round(wh / 1000.0, 2) for day, wh in out.items()}


def _failed(key: str, message: str, **placeholders: str) -> UpdateFailed:
    """A failed refresh: the plain message for the log and the repair notice, the key for the translated one."""
    return UpdateFailed(message, translation_domain=DOMAIN, translation_key=key, translation_placeholders=placeholders)


@dataclass
class ForecastSnapshot:
    """What the entities read."""

    run: datetime | None = None
    fetched: datetime | None = None
    plant: Series = field(default_factory=Series)
    planes: list[Series] = field(default_factory=list)
    raw_plant: Series = field(default_factory=Series)  # the plant before the self-calibration
    missing: list[str] = field(default_factory=list)
    diffuse_forecast: bool = False  # whether the diffuse share came from MeteoSwiss or was estimated
    snow_known: bool = False  # whether the snow could be followed (switched on, precipitation in the run)
    ground_snow: dict[datetime, float] = field(default_factory=dict)  # hour start -> mm of water on the ground
    stratus_known: bool = False  # whether the cloud layers are there to tell low stratus from
    stratus: frozenset[datetime] = frozenset()  # the starts of the daylight hours the forecast sees under low stratus
    apart: dict[date, float] = field(default_factory=dict)  # local day -> how far the two weather models are apart (with a second model only)
    sky: dict[datetime, str] = field(default_factory=dict)  # hour start -> the kind of sky the forecast expects (with a station only)
    # traffic since local midnight
    traffic_day: datetime | None = None
    requests_today: int = 0
    bytes_today: int = 0
    # what the last read of a model run cost
    last_requests: int = 0
    last_bytes: int = 0


def stretched(kept: list[tuple[datetime, float | None]], timestamps: Iterable[datetime]) -> list[tuple[datetime, float | None]]:
    """A series kept from an earlier run ends a few hours before the new run
    does: the hours it lacks repeat the same hour of the day before."""
    values = dict(kept)
    for ts in sorted(timestamps):
        if ts not in values and values.get(ts - timedelta(days=1)) is not None:
            values[ts] = values[ts - timedelta(days=1)]
    return sorted(values.items())


def plant_inverter_kw(entry: ConfigEntry) -> float:
    return _f(entry.options.get(CONF_PLANT_INVERTER_KW, entry.data.get(CONF_PLANT_INVERTER_KW)), 0.0)


def _local_date(when: datetime) -> date:
    return dt_util.as_local(when).date()


def _under_snow(hour: HourForecast, plane: Plane, cover: float) -> HourForecast:
    """A plane's hour with a share of its modules under snow."""
    if cover <= 0:
        return hour
    power = plane_power_kw(hour.poa, hour.temperature, plane, hour.wind, share=1.0 - cover)
    return replace(hour, power_kw=power, snow_cover=cover, snow_loss_kw=max(0.0, hour.power_kw - power))


def _sum_hours(per_plane: list[list[HourForecast]], limit_kw: float = 0.0, kwp: list[float] | None = None) -> list[HourForecast]:
    """The plant's hours: the planes' values added per hour start, clipped
    at the plant's inverter limit when one is set. The plant's snow cover
    is the planes' mean, weighted with their peak power (`kwp`)."""
    by_start: dict[datetime, list[tuple[HourForecast, float]]] = {}
    for index, hours in enumerate(per_plane):
        weight = kwp[index] if kwp and index < len(kwp) else 1.0
        for h in hours:
            by_start.setdefault(h.start, []).append((h, weight))
    out: list[HourForecast] = []
    for start in sorted(by_start):
        items = [h for h, _weight in by_start[start]]
        weights = sum(weight for _h, weight in by_start[start])
        first = items[0]
        power = sum(h.power_kw for h in items)
        free = sum(h.power_kw + h.snow_loss_kw for h in items)
        if limit_kw > 0:
            power, free = min(power, limit_kw), min(free, limit_kw)
        out.append(
            HourForecast(
                start=start,
                ghi=first.ghi,
                dhi=first.dhi,
                temperature=first.temperature,
                poa=sum(h.poa for h in items) / len(items),
                power_kw=power,
                beam_fraction=first.beam_fraction,
                wind=first.wind,
                snow_cover=sum(h.snow_cover * weight for h, weight in by_start[start]) / weights if weights > 0 else max(h.snow_cover for h in items),
                snow_loss_kw=max(0.0, free - power),
            )
        )
    return out


class SolarForecastCoordinator(DataUpdateCoordinator[ForecastSnapshot]):
    """The output forecast of one plant (one or more planes)."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, name=f"{DOMAIN} forecast", update_interval=_CHECK_INTERVAL, config_entry=entry)
        self.entry = entry
        self.point = (int(entry.data[CONF_POINT_ID]), int(entry.data[CONF_POINT_TYPE]))
        self.lat = float(entry.data[CONF_POINT_LAT])
        self.lon = float(entry.data[CONF_POINT_LON])
        self.planes = planes_from_entry(entry)
        self.inverter_kw = plant_inverter_kw(entry)
        self._snapshot = ForecastSnapshot()
        self._series: dict[str, list[tuple[datetime, float | None]]] = {}
        self._series_run: dict[str, datetime] = {}  # the run every series in use was read from
        self._warned_run: datetime | None = None
        self._missing_tries = 0  # second reads of the files the run in use lacked
        self._given_up: set[str] = set()  # files that did not come in all those tries
        self.issues = IssueReporter(hass, entry.entry_id)
        self.use_horizon = bool(entry.options.get(CONF_HORIZON, True))
        self.yield_sensor = str(entry.options.get(CONF_YIELD_SENSOR) or "")
        self.calibration: Calibration | None = None
        self.accuracy: Accuracy | None = None
        self.use_snow = bool(entry.options.get(CONF_SNOW, True))
        self.snow: SnowState | None = None
        self.use_station = bool(entry.options.get(CONF_STATION, True))
        try:
            self.height: float | None = float(entry.data[CONF_POINT_HEIGHT])
        except (KeyError, TypeError, ValueError):
            self.height = None
        self.frozen = Frozen()
        self._station: dict[str, Any] = {}  # the measurement station chosen for this place
        self._station_task: asyncio.Task[None] | None = None
        self._station_retry_at: datetime | None = None
        self._correction: nowcast.Correction | None = None
        self._readings = ownsky.Readings()  # the yield meter every ten minutes
        self._own_sky: nowcast.Correction | None = None  # the sky over the plant, told from its meter
        self.use_second_model = bool(entry.options.get(CONF_SECOND_MODEL, False))
        self._second: second_model.Radiation = {}  # the second model's radiation, by hour end
        self._second_read: datetime | None = None  # when it was read
        self._second_next: datetime | None = None  # when it is asked again
        self.sky: SkyBias | None = None  # what the weather model gets wrong by the kind of sky, learned from the station
        self.sky_view: SkyView | None = None  # the part of the sky the station's sensor sees the sun in, from its record
        self._record_retry_at: datetime | None = None
        self._horizon: Horizon | None = None
        self._horizon_task: asyncio.Task[None] | None = None
        self._horizon_retry_at: datetime | None = None
        self._horizon_failures = 0
        self._store: Store[dict[str, Any]] = Store(hass, STORE_VERSION, storage_key(entry.entry_id))

    @property
    def series_runs(self) -> dict[str, datetime]:
        """The run every series in use was read from (a kept one is older than the forecast's run)."""
        return dict(self._series_run)

    @property
    def horizon(self) -> Horizon | None:
        """The terrain horizon in use (None while it is not read, or switched off)."""
        return self._horizon if self.use_horizon else None

    # ---------------------------------------------------------------- store

    async def _async_setup(self) -> None:
        """What was kept for this plant: its terrain horizon, the snow on it, its finished hours, its station and what was learned from its meter."""
        kept = await self._store.async_load() or {}
        horizon = Horizon.from_dict(kept.get("horizon"))
        if horizon is not None and horizon.matches(self.lat, self.lon):
            self._horizon = horizon
        if self.use_snow:
            # the snow is kept per plane in the order of the list: a plane removed or added since, and each keeps its own
            snow = rearranged(kept.get("snow"), kept.get("snow_planes"), [p.key for p in self.planes])
            self.snow = SnowState.from_dict(snow, len(self.planes))
        elif kept.get("snow"):
            self._store.async_delay_save(self._kept, _SAVE_DELAY)
        self.frozen = Frozen.from_dict(kept.get("frozen"), self._fingerprint())
        if self.use_station:
            self._station = _kept_station(kept.get("station"))
            # what one mix of weather models gets wrong is no lesson for another
            same = (kept.get("sky_source") or "") == self._sky_source
            self.sky = SkyBias.from_dict(kept.get("sky") if same else None, self.lat, self.lon)
            if self._station.get("abbr"):
                self.sky_view = SkyView.from_dict(kept.get("sky_view"), self._station["abbr"], self.lat, self.lon)
        if self.yield_sensor:
            self.calibration = Calibration.from_dict(kept.get("calibration"), self._fingerprint(), self.lat, self.lon)
            self.accuracy = Accuracy.from_dict(kept.get("accuracy"), self._fingerprint())
        elif kept.get("calibration") or kept.get("accuracy"):
            # the meter was taken away: what was learned with it goes too
            self._store.async_delay_save(self._kept, _SAVE_DELAY)

    def _kept(self) -> dict[str, Any]:
        return {
            "horizon": self._horizon.as_dict() if self._horizon else None,
            "calibration": self.calibration.as_dict() if self.calibration else None,
            "accuracy": self.accuracy.as_dict() if self.accuracy else None,
            "snow": self.snow.as_dict() if self.snow else None,
            "snow_planes": [p.key for p in self.planes] if self.snow else None,
            "frozen": self.frozen.as_dict(),
            "station": self._station or None,
            "sky": self.sky.as_dict() if self.sky is not None else None,
            "sky_source": self._sky_source,
            "sky_view": self.sky_view.as_dict() if self.sky_view is not None else None,
        }

    async def async_save(self) -> None:
        """Write what is kept now (on unload; otherwise it is written a few seconds after a change)."""
        await self._store.async_save(self._kept())

    def _fingerprint(self) -> str:
        """The meter and the figures the forecast is computed from: when one changes, what was learned no longer fits."""
        planes = ";".join(
            f"{p.plane.kwp:g},{p.plane.azimuth:g},{p.plane.tilt:g},{p.plane.losses:g},{p.plane.inverter_kw:g},{p.plane.damping:g}" for p in self.planes
        )
        return f"{self.yield_sensor}|{self.inverter_kw:g}|{planes}"

    def _recompute(self) -> None:
        """The same run computed again (new horizon, new factor, snow gone) and handed to the entities."""
        if self._series and self.last_update_success:
            self._compute(self._snapshot)
            self.async_set_updated_data(self._snapshot)

    # -------------------------------------------------------------- horizon

    def _start_horizon_read(self) -> None:
        """Read the terrain horizon in the background when it is wanted and not there yet."""
        if not self.use_horizon or self._horizon is not None or self._horizon_task is not None:
            return
        if self._horizon_retry_at is not None and dt_util.utcnow() < self._horizon_retry_at:
            return
        self._horizon_task = self.entry.async_create_background_task(self.hass, self._async_read_horizon(), f"{DOMAIN} terrain horizon")

    async def _async_read_horizon(self) -> None:
        try:
            horizon, requests, nbytes = await async_fetch_horizon(async_get_clientsession(self.hass), self.lat, self.lon, dt_util.utcnow())
        except HorizonError as err:
            self._horizon_failures += 1
            wait = min(_HORIZON_RETRY * 2 ** (self._horizon_failures - 1), _HORIZON_RETRY_MAX)
            self._horizon_retry_at = dt_util.utcnow() + wait
            _LOGGER.debug("Terrain horizon not read, next try in %s: %s", wait, err)
            return
        finally:
            self._horizon_task = None
        self._horizon = horizon
        self._horizon_failures = 0
        self._account(self._snapshot, requests, nbytes)
        self._store.async_delay_save(self._kept, _SAVE_DELAY)
        self._recompute()

    # -------------------------------------------------------------- station

    @property
    def station(self) -> dict[str, Any]:
        """The measurement station whose radiation corrects the hours just ahead (empty when none is in reach)."""
        return self._station if self._station.get("abbr") else {}

    @property
    def station_trust(self) -> float:
        """What the chosen station counts at its distance (0 without one)."""
        return nowcast.trust(float(self._station.get("distance_km") or 0.0)) if self._station.get("abbr") else 0.0

    @property
    def correction(self) -> nowcast.Correction | None:
        """The correction in force: the station's last hour against the forecast of the same time."""
        found = self._correction
        return found if found is not None and found.fresh(dt_util.utcnow()) else None

    @property
    def own_sky(self) -> nowcast.Correction | None:
        """The sky over the plant as its own meter tells it (in the season of low sun, with a calibrated meter)."""
        found = self._own_sky
        return found if found is not None and found.fresh(dt_util.utcnow()) else None

    @property
    def sky_now(self) -> nowcast.Correction | None:
        """The correction the forecast is computed with: what the station and the plant see, together."""
        return ownsky.together((self.correction, self.own_sky))

    def _station_due(self, now: datetime) -> bool:
        """Whether the station is to be chosen (again): never done, the place moved, or long ago."""
        kept = self._station
        if not kept or kept["at"] != [round(self.lat, 3), round(self.lon, 3)]:
            return True
        return now - datetime.fromisoformat(kept["checked"]) > _STATION_CHECK

    def _start_station_read(self) -> None:
        """Ask the station in the background, while the sun is up and there is a forecast to compare with."""
        if not self.use_station or (self._station_task is not None and not self._station_task.done()) or not self._series.get(PARAM_GLOBAL):
            return
        now = dt_util.utcnow()
        if self._station_retry_at is not None and now < self._station_retry_at:
            return
        if self._station and not self._station["abbr"] and not self._station_due(now):
            return  # no station in reach of this place
        if sun_position(now, self.lat, self.lon).elevation < nowcast.MIN_ELEVATION:
            return
        self._station_task = self.entry.async_create_background_task(self.hass, self._async_read_station(), f"{DOMAIN} station radiation")

    async def _async_read_station(self) -> None:
        now = dt_util.utcnow()
        choosing = self._station_due(now)
        cost = [0, 0]  # requests, bytes
        try:
            values = await (self._async_choose_station(cost, now) if choosing else self._async_station_values(cost))
            view = await self._async_sky_view(cost, now)
        except OgdError as err:
            wait = _STATION_CHOICE_RETRY if choosing else _STATION_RETRY
            self._station_retry_at = now + wait
            _LOGGER.debug("Station radiation not read, next try in %s: %s", wait, err)
            return
        finally:
            self._station_task = None
            self._account(self._snapshot, cost[0], cost[1])
        self._station_retry_at = None
        if values is None:
            return
        if view is not None:
            # what the station measured while its sensor stood in the shade says nothing about the sky
            values = view.usable(values)
        forecast, _diffuse = self._radiation()
        found = nowcast.correction(values, forecast, dt_util.utcnow(), self.lat, self.lon, float(self._station["distance_km"]))
        # the hours the station has finished today teach what the weather model gets wrong under their kind of sky
        learned = self.sky.learn(values) if self.sky is not None else 0
        if learned:
            self._store.async_delay_save(self._kept, _SAVE_DELAY)
        if found != self._correction or learned:
            self._correction = found
            self._recompute()

    async def _async_station_values(self, cost: list[int]) -> list[tuple[datetime, float]] | None:
        """What the chosen station measured today; None without a station in reach."""
        abbr = self._station.get("abbr")
        if not abbr:
            return None
        cost[0] += 1
        values, nbytes = await async_fetch_station_radiation(async_get_clientsession(self.hass), abbr)
        cost[1] += nbytes
        return values

    async def _async_choose_station(self, cost: list[int], now: datetime) -> list[tuple[datetime, float]] | None:
        """Choose the nearest station that measures radiation and keep the choice; returns what it measured today."""
        session = async_get_clientsession(self.hass)
        cost[0] += 1
        stations, nbytes = await async_fetch_stations(session)
        cost[1] += nbytes
        chosen: dict[str, Any] = {"abbr": "", "name": "", "distance_km": 0.0, "height": None}
        values: list[tuple[datetime, float]] | None = None
        failed: OgdError | None = None
        for km, station in nowcast.candidates(stations, self.lat, self.lon, self.height, distance_km):
            cost[0] += 1
            try:
                measured, nbytes = await async_fetch_station_radiation(session, station.abbr)
            except OgdError as err:
                failed = err
                continue
            cost[1] += nbytes
            if measured:
                chosen = {"abbr": station.abbr, "name": station.name, "distance_km": round(km, 1), "height": station.height}
                values = measured
                break
        if values is None and failed is not None:
            raise failed  # no telling whether a station is in reach: asked again later
        # a nearer station that did not answer gets its chance again tomorrow
        checked = now if failed is None else now - _STATION_CHECK + _STATION_RECHECK
        self._station = {**chosen, "checked": checked.isoformat(), "at": [round(self.lat, 3), round(self.lon, 3)]}
        self._store.async_delay_save(self._kept, _SAVE_DELAY)
        return values

    # --------------------------------------------------------- second model

    @property
    def _sky_source(self) -> str:
        """The weather model beside MeteoSwiss whose faults the kinds of sky are learned with (empty: none)."""
        return second_model.MODEL if self.use_second_model else ""

    @property
    def second_model_read(self) -> datetime | None:
        """When the second model that is mixed in was read; None while there is none."""
        if self._second_read is None or dt_util.utcnow() - self._second_read > second_model.MAX_AGE:
            return None
        return self._second_read

    async def _async_read_second_model(self) -> bool:
        """Read the second model when it is wanted and due; returns whether
        the forecast has to be computed again. Without an answer the last
        one serves for a while, then MeteoSwiss alone."""
        now = dt_util.utcnow()
        if not self.use_second_model or (self._second_next is not None and now < self._second_next):
            return False
        try:
            found, nbytes = await second_model.async_fetch(async_get_clientsession(self.hass), self.lat, self.lon)
        except second_model.SecondModelError as err:
            self._account(self._snapshot, 1, 0)
            self._second_next = now + second_model.RETRY
            _LOGGER.debug("Second model not read, next try in %s: %s", second_model.RETRY, err)
            if self._second and self.second_model_read is None:
                self._second = {}
                return True
            return False
        self._account(self._snapshot, 1, nbytes)
        self._second, self._second_read, self._second_next = found, now, now + second_model.READ_EVERY
        return True

    def _radiation(self) -> tuple[dict[datetime, float | None], dict[datetime, float | None]]:
        """The global and the diffuse radiation the forecast stands on, by hour end: MeteoSwiss, and the second model where there is one."""
        ghi, dhi = dict(self._series.get(PARAM_GLOBAL, [])), dict(self._series.get(PARAM_DIFFUSE, []))
        return second_model.mixed(ghi, dhi, self._second, self.lat) if self._second else (ghi, dhi)

    # ------------------------------------------------------------- sky view

    @property
    def station_in_shade(self) -> bool | None:
        """Whether the chosen station's sensor stands in the shade now, as
        far as its record tells; None without a station or a record."""
        view = self.sky_view
        if view is None or not view.known or not self._station.get("abbr"):
            return None
        return not view.usable([(dt_util.utcnow(), 0.0)])

    async def _async_sky_view(self, cost: list[int], now: datetime) -> SkyView | None:
        """The part of the sky the chosen station sees the sun in, brought
        up to yesterday from the station's record. None without a station,
        and while no record could be read: the station is then taken at
        its word, as it was before."""
        abbr = self._station.get("abbr")
        if not abbr:
            self.sky_view = None
            return None
        view = self.sky_view
        if view is None or view.station != abbr:
            view = self.sky_view = SkyView(station=abbr, lat=self.lat, lon=self.lon)
        today = now.astimezone(timezone.utc).date()
        yesterday = (today - timedelta(days=1)).isoformat()
        if view.covered < yesterday and (self._record_retry_at is None or now >= self._record_retry_at):
            try:
                taken = await self._async_read_record(view, cost, today)
            except OgdError as err:
                taken = 0
                _LOGGER.debug("Station record not read, next try in %s: %s", _RECORD_RETRY, err)
            view = self.sky_view if self.sky_view is not None else view
            # nothing new yet, or no answer: asked again later, not with every wake
            self._record_retry_at = None if view.covered >= yesterday else now + _RECORD_RETRY
            if taken:
                self._store.async_delay_save(self._kept, _SAVE_DELAY)
        if view.known and not view.settled:
            await self._async_drop_shade_lessons(view, now)
        return view if view.known else None

    async def _async_read_record(self, view: SkyView, cost: list[int], today: date) -> int:
        """Take the days the station's record has beyond what the view
        covers: the whole record the first time, its tail after that.
        Returns the days taken."""
        session = async_get_clientsession(self.hass)
        behind = (today - date.fromisoformat(view.covered)).days if view.known else None
        for days in (behind, None):
            parts: list[RecordPart] = []
            if days is None or days > _RECORD_WHOLE_DAYS:
                days = None
                if not view.known and today.timetuple().tm_yday <= _RECORD_SHORT_DAYS:
                    cost[0] += 1
                    try:
                        parts, _requests, nbytes = await async_fetch_station_history(session, view.station, today.year)
                        cost[1] += nbytes
                    except OgdError as err:
                        _LOGGER.debug("Earlier years of the station record not read: %s", err)
            cost[0] += 1
            recent, _requests, nbytes = await async_fetch_station_record(session, view.station, days)
            cost[1] += nbytes
            fresh, taken, reached = await self.hass.async_add_executor_job(
                _with_record, view.as_dict(), view.station, self.lat, self.lon, parts + recent, today
            )
            if reached or days is None:
                self.sky_view = fresh
                return taken
        return 0

    async def _async_drop_shade_lessons(self, view: SkyView, now: datetime) -> None:
        """Once, when the station's view is known: drop what was learned
        while its shade passed for clouds. The weather model's fault under
        a clear and a mixed sky was judged by those hours too, and the
        plant's calibration made up for the correction they caused, in the
        parts of the sky the sun stood in then."""
        view.settled = True
        shade = view.profile()
        if shade:
            if self.sky is not None and max(shade.values()) > bias.MIN_ELEVATION:
                self.sky.forget((bias.CLEAR, bias.MIXED))
            if self.calibration is not None:
                bins = await self.hass.async_add_executor_job(_bins_under_shade, view.as_dict(), view.station, self.lat, self.lon, now)
                if self.calibration is not None:
                    self.calibration.forget(bins)
        self._store.async_delay_save(self._kept, _SAVE_DELAY)

    # ---------------------------------------------------------- calibration

    @callback
    def async_start_learning(self) -> CALLBACK_TYPE:
        """Read the yield meter at every full hour (when one is set); returns the stop function."""
        if self.calibration is None:
            return lambda: None
        ticks = [
            async_track_time_change(self.hass, self._async_meter_tick, minute=0, second=5),
            async_track_time_change(self.hass, self._async_meter_sample, minute=list(range(0, 60, ownsky.SAMPLE_MINUTES)), second=5),
        ]

        def stop() -> None:
            for tick in ticks:
                tick()

        return stop

    def _meter_wh(self) -> float | None:
        """What the yield meter shows, in Wh."""
        state = self.hass.states.get(self.yield_sensor)
        return energy_wh(state.state, state.attributes.get("unit_of_measurement")) if state is not None else None

    @callback
    def _async_meter_sample(self, now: datetime) -> None:
        """The meter every ten minutes: what the sky over the plant is told from."""
        self._readings.add(dt_util.as_utc(now), self._meter_wh())

    def _read_own_sky(self, now: datetime) -> bool:
        """Tell the sky over the plant from its meter; returns whether the forecast has to be computed again."""
        before, self._own_sky = self._own_sky, self._tell_own_sky(now)
        if self._own_sky is None and before is not None and before.fresh(now):
            self._own_sky = before  # nothing new to go by: the last word stands for a while, as a station's does
        return self._own_sky != before

    def _tell_own_sky(self, now: datetime) -> nowcast.Correction | None:
        calibration = self.calibration
        counted = self._readings.counted()
        if calibration is None or calibration.samples < ownsky.MIN_SAMPLES or counted is None or now - counted[1] > nowcast.MAX_AGE:
            return None
        if low_sun(counted[1], self.lat) <= 0:
            return None
        hour = self._snapshot.plant.hour_at(counted[1])
        if hour is not None and hour.snow_cover > COVER_SHOWN:
            return None  # modules under snow are dark under any sky
        air = dict(self._series.get(PARAM_TEMPERATURE, []))

        def hour_start(when: datetime) -> datetime:
            return when.replace(minute=0, second=0, microsecond=0)

        share = ownsky.clear_share(
            counted,
            [p.plane for p in self.planes],
            self.lat,
            self.lon,
            self.horizon.elevation_at if self.horizon is not None else None,
            self.inverter_kw,
            lambda when: air.get(hour_start(when) + _HOUR),
            lambda when: calibration.factor_at(hour_start(when), hour_start(when) in self._snapshot.stratus),
        )
        expected = self._radiation()[0].get(hour_start(counted[1] - _HOUR / 2) + _HOUR)
        return ownsky.correction(share, counted[1], expected, self.lat, self.lon)

    @callback
    def _async_meter_tick(self, now: datetime) -> None:
        """A full hour: the meter's increase since the last one against that hour's forecast."""
        calibration = self.calibration
        if calibration is None:
            return
        reading = self._meter_wh()
        hour_end = dt_util.as_utc(now).replace(minute=0, second=0, microsecond=0)
        start = hour_end - _HOUR
        nominal_wh = self.total_kwp * 1000.0  # an hour at peak power
        min_wh, max_wh = max(20.0, 0.02 * nominal_wh), 1.3 * nominal_wh
        counted = calibration.increase(hour_end, reading)
        # A meter that froze and catches up counts the hours it stood still in
        # one: together they are what the day brought, so they are let through.
        day = _local_date(start)
        most_wh = max_wh * (1 + sum(_local_date(hour) == day for hour in calibration.still_hours()))
        learned = calibration.meter_read(hour_end, reading, min_wh, max_wh)
        if counted is not None and 0 <= counted <= most_wh:
            # the day's sum takes what was counted in the hour, in place of what was forecast for it
            self.frozen.measure(start, counted)
            if self.accuracy is not None:
                self.accuracy.measured(start, counted, _local_date)
            if self.snow is not None and self._snow_refuted(start, counted, min_wh):
                # the plant produces: its modules are free, whatever the snow model says
                self._recompute()  # follows the snow up to this hour first
                self.snow.clear_modules()
            learned = True
        self._store.async_delay_save(self._kept, _SAVE_DELAY)
        if learned:
            self._recompute()

    def _snow_refuted(self, start: datetime, counted_wh: float, min_wh: float) -> bool:
        """Whether the meter shows the modules free in an hour the forecast had them under snow."""
        hour = self._snapshot.plant.hour_at(start)
        if hour is None or hour.snow_cover < _SNOW_REFUTED_COVER:
            return False
        free_wh = (hour.power_kw + hour.snow_loss_kw) * 1000.0
        return free_wh >= min_wh and counted_wh >= _SNOW_REFUTED_SHARE * free_wh

    @property
    def total_kwp(self) -> float:
        return sum(p.plane.kwp for p in self.planes)

    def typical_day_wh(self, day: date) -> float | None:
        """The plant's long-term expectation of a day: the planes' sum, for the planes with a cadastre roof."""
        values = [v for p in self.planes if p.has_roof and (v := p.typical_day_wh(day)) is not None]
        return sum(values) if values else None

    async def _async_update_data(self) -> ForecastSnapshot:
        fetched = self._snapshot.fetched
        second = await self._async_read_second_model()
        own = self._read_own_sky(dt_util.utcnow())
        try:
            snap = await self._async_fetch()
        except UpdateFailed as err:
            self.issues.failure("forecast_unreachable", {"error": str(err)})
            raise
        self.issues.clear("forecast_unreachable")
        if self._correction is not None and not self._correction.fresh(dt_util.utcnow()):
            # the station fell silent or the sun went down: back to the forecast as the run has it
            self._correction = None
            self._compute(snap)
        elif (own or second) and snap.fetched == fetched:
            self._compute(snap)  # no new run, but a new second model or another sky over the plant
        self._start_horizon_read()
        self._start_station_read()
        return snap

    def _account(self, snap: ForecastSnapshot, requests: int, nbytes: int) -> None:
        today = dt_util.start_of_local_day()
        if snap.traffic_day != today:
            snap.traffic_day = today
            snap.requests_today = 0
            snap.bytes_today = 0
        snap.requests_today += requests
        snap.bytes_today += nbytes

    def _kept_serves(self, param: str, run: datetime, max_age: timedelta | None = None) -> bool:
        """Whether the series of a kept parameter, read from an earlier run, is young enough to serve this run."""
        kept_run = self._series_run.get(param)
        if param not in KEPT_PARAMS or not self._series.get(param) or kept_run is None:
            return False
        return timedelta(0) <= run - kept_run < (max_age or _KEPT_PARAM_AGE[param])

    @staticmethod
    def _usable(snap: ForecastSnapshot, now: datetime) -> bool:
        if snap.run is None:
            return False
        run = snap.run if snap.run.tzinfo else snap.run.replace(tzinfo=timezone.utc)
        return now - run <= _FORECAST_MAX_AGE

    def _compute(self, snap: ForecastSnapshot) -> None:
        """Every plane's output from the kept series, and the plant's sum."""
        now = dt_util.utcnow()
        ghi, dhi = self._radiation()
        temp = dict(self._series.get(PARAM_TEMPERATURE, []))
        wind = dict(self._series.get(PARAM_WIND, []))  # km/h
        precipitation = dict(self._series.get(PARAM_PRECIPITATION, []))
        rows = [(ts, value, dhi.get(ts), temp.get(ts), None if (blows := wind.get(ts)) is None else blows / 3.6) for ts, value in sorted(ghi.items())]
        snap.apart = second_model.apart(self._series.get(PARAM_GLOBAL, []), self._second, self.lat, self.lon, _local_date)
        sky = self.sky
        snap.sky = {}
        found, seen = self.correction, self.sky_now
        as_station: list[tuple[Any, ...]] = []
        if sky is not None:
            # the forecast as it came is what the station's hours will be measured against
            if sky.record_forecast([(ts - _HOUR, value) for ts, value in ghi.items()], now):
                self._store.async_delay_save(self._kept, _SAVE_DELAY)
            snap.sky = {ts - _HOUR: kind for ts, value in ghi.items() if (kind := sky.sky_at(ts - _HOUR, value)) is not None}
            # what the weather model was found to get wrong under each kind of sky corrects the hours
            # beyond the reach of the last hour's measurement
            rows = bias.corrected(rows, sky, found, now, self.station_trust)

        # what a station nearby measured in the last hour corrects the hours just ahead, and what the plant itself tells of the sky
        def cloudless(start: datetime) -> float:
            return clear_sky_hour(start, self.lat, self.lon)

        if seen != found:
            # The calibration is not to learn from hours its own factor had a hand in: a wrong
            # factor would confirm itself. It gets the forecast without the plant's own word.
            as_station = nowcast.corrected(rows, found, now, cloudless)
        rows = nowcast.corrected(rows, seen, now, cloudless)
        horizon = self.horizon.elevation_at if self.horizon is not None else None
        snow = self.snow
        albedo: dict[datetime, float] | None = None
        snap.ground_snow = {}
        snap.snow_known = snow is not None and bool(precipitation)
        if snow is not None:
            # snow on the ground first: it brightens what the steep planes receive
            weather: list[Any] = [(ts - _HOUR, precipitation.get(ts), temp.get(ts), value, []) for ts, value in sorted(ghi.items()) if value is not None]
            snap.ground_snow = snow.ground_track(weather)
            albedo = {start: ALBEDO_SNOW for start, load in snap.ground_snow.items() if load >= GROUND_SNOW_MM}
        covers: dict[datetime, list[float]] = {}
        per_plane = [forecast_hours(rows, self.lat, self.lon, p.plane, horizon, albedo) for p in self.planes]
        if snow is not None and per_plane:
            # then the snow on the modules, which melts and slides with what each plane receives
            weather = [
                (h.start, precipitation.get(h.start + _HOUR), h.temperature, h.ghi, [hours[index].poa for hours in per_plane]) for index, h in enumerate(per_plane[0])
            ]
            covers = snow.advance(weather, [p.plane.tilt for p in self.planes], now)
            per_plane = [[_under_snow(h, p.plane, covers[h.start][number]) for h in hours] for number, (p, hours) in enumerate(zip(self.planes, per_plane))]
            self._store.async_delay_save(self._kept, _SAVE_DELAY)
        peaks = [p.plane.kwp for p in self.planes]
        raw_plant = _sum_hours(per_plane, self.inverter_kw, peaks)
        to_learn = raw_plant
        if as_station:
            plain = [forecast_hours(as_station, self.lat, self.lon, p.plane, horizon, albedo) for p in self.planes]
            if covers:
                plain = [[_under_snow(h, p.plane, covers[h.start][number]) for h in hours] for number, (p, hours) in enumerate(zip(self.planes, plain))]
            to_learn = _sum_hours(plain, self.inverter_kw, peaks)
        # the hours under low stratus: the cloud layers come from MeteoSwiss, the light that speaks against
        # a lid from the radiation the forecast stands on (both models, where there are two), before any
        # correction. Where the station or the plant sees the sun now, there is none in the hours that takes over.
        low = dict(self._series.get(PARAM_CLOUD_LOW, []))
        mid = dict(self._series.get(PARAM_CLOUD_MID, []))
        grey = fog.stratus_hours(low, mid, precipitation, ghi, dhi)

        def under_lid(told: nowcast.Correction | None) -> set[datetime]:
            return {start for start in grey if told is None or start + _HOUR <= now or not told.sees_sun(start)}

        learn_grey = under_lid(found)
        grey = under_lid(seen)
        snap.stratus_known = bool(low) and bool(mid)
        snap.stratus = frozenset(h.start for h in raw_plant if h.start in grey and (h.ghi or 0) > 0)
        calibration = self.calibration
        if calibration is not None:
            # what is forecast now is what the meter will be compared with; then the learned factors apply.
            # Hours with snow on the modules are left out: the snow is no property of the plant.
            # Hours under low stratus are marked: they are learned together, apart from the sky.
            calibration.record_forecast(
                [(h.start, h.energy_wh) for h in to_learn],
                now,
                skip={h.start for h in to_learn if h.snow_cover > COVER_SHOWN},
                stratus={h.start for h in to_learn if h.start in learn_grey and (h.ghi or 0) > 0},
            )
            self._store.async_delay_save(self._kept, _SAVE_DELAY)
            factors = {h.start: calibration.factor_at(h.start, h.start in snap.stratus) for h in raw_plant}

            def scaled(hour: HourForecast, limit_kw: float) -> HourForecast:
                factor = factors.get(hour.start, 1.0)
                power = hour.power_kw * factor
                free = (hour.power_kw + hour.snow_loss_kw) * factor
                if limit_kw > 0:
                    power, free = min(power, limit_kw), min(free, limit_kw)
                return replace(hour, power_kw=power, snow_loss_kw=max(0.0, free - power))

            # the factors were learned against the plant behind its inverter limit, so they apply behind it too
            per_plane = [[scaled(h, p.plane.inverter_kw) for h in hours] for p, hours in zip(self.planes, per_plane)]
            plant = [scaled(h, self.inverter_kw) for h in raw_plant]
        else:
            plant = raw_plant
        if self.accuracy is not None:
            self.accuracy.record([(h.start, h.energy_wh) for h in plant], now, _local_date)
        per_plane, plant, raw_plant = self._settle(per_plane, plant, raw_plant, now)
        snap.raw_plant = Series(raw_plant)
        snap.planes = [Series(hours) for hours in per_plane]
        snap.plant = Series(plant, self.frozen.measured_hours())
        snap.diffuse_forecast = bool(dhi)

    def _settle(
        self, per_plane: list[list[HourForecast]], plant: list[HourForecast], raw_plant: list[HourForecast], now: datetime
    ) -> tuple[list[list[HourForecast]], list[HourForecast], list[HourForecast]]:
        """The hours that are over as they were forecast when they ended, whatever a later run makes of them."""
        ahead = now + _FROZEN_AHEAD
        places = [{h.start: index for index, h in enumerate(hours)} for hours in per_plane]
        per_plane = [list(hours) for hours in per_plane]
        plant, raw_plant = list(plant), list(raw_plant)
        for index, (hour, raw) in enumerate(zip(plant, raw_plant)):
            if hour.start >= ahead:
                continue
            found = [place.get(hour.start) for place in places]
            values = [hour.energy_wh, *(0.0 if at is None else hours[at].energy_wh for at, hours in zip(found, per_plane)), raw.energy_wh]
            kept = self.frozen.settle(hour.start, values, now)
            if kept is values:
                continue
            plant[index] = replace(hour, power_kw=kept[0] / 1000.0)
            raw_plant[index] = replace(raw, power_kw=kept[-1] / 1000.0)
            for number, (at, hours) in enumerate(zip(found, per_plane)):
                if at is not None:
                    hours[at] = replace(hours[at], power_kw=kept[number + 1] / 1000.0)
        self.frozen.prune(now)
        self._store.async_delay_save(self._kept, _SAVE_DELAY)
        return per_plane, plant, raw_plant

    async def _async_read_missing(self, session: Any, snap: ForecastSnapshot, run: datetime) -> None:
        """The files the run in use lacked when it was read, asked for once
        more: MeteoSwiss uploads a run file by file, and a wake can fall
        into that. Only those files are read, a few times per run at most,
        and what came is worked into the forecast."""
        wanted = tuple(param for param in snap.missing if param not in self._given_up)
        if not wanted:
            return
        self._missing_tries += 1
        try:
            data = await async_fetch_forecast(session, run, self.point, wanted)
        except OgdError as err:
            data = None
            _LOGGER.debug("Run %s: still not read: %s (%s)", run, ", ".join(wanted), err)
        if data is not None:
            self._account(snap, data.stats.requests, data.stats.bytes)
            snap.last_requests += data.stats.requests
            snap.last_bytes += data.stats.bytes
            for param, series in data.series.items():
                self._series[param] = series
                self._series_run[param] = run
            snap.missing = [param for param in snap.missing if param not in data.series]
            if data.series:
                self._compute(snap)
        if self._missing_tries >= _MISSING_RETRIES:
            self._given_up |= {param for param in wanted if param in snap.missing}

    async def _async_fetch(self) -> ForecastSnapshot:
        session = async_get_clientsession(self.hass)
        snap = self._snapshot
        now = dt_util.utcnow()
        probe = ReadStats()
        try:
            run = await async_find_latest_run(session, now, stats=probe)
        except OgdUnavailable as err:
            if self._usable(snap, now):
                _LOGGER.debug("Run check failed, keeping run %s: %s", snap.run, err)
                return snap
            raise _failed("forecast_unreachable", str(err), error=str(err)) from err
        if run is None:
            # The catalogue is only a second way to a run: whatever goes wrong with it, it names none.
            probe.requests += 1
            try:
                run = await async_catalogue_latest_run(session)
            except OgdError as err:
                _LOGGER.debug("The catalogue names no run: %s", err)
        self._account(snap, probe.requests, 0)
        if run is not None and now - run > _FORECAST_MAX_AGE:
            run = None  # too old to be a forecast, wherever it was found
        kept_run = None if snap.run is None else snap.run if snap.run.tzinfo else snap.run.replace(tzinfo=timezone.utc)
        if run is None or (kept_run is not None and snap.plant.hours and run < kept_run):
            # no run, or an older one than the run in use
            if self._usable(snap, now):
                return snap
            raise _failed("no_forecast_run", "MeteoSwiss has published no local forecast run for the last hours")
        if run == kept_run and snap.plant.hours:
            await self._async_read_missing(session, snap, run)
            return snap
        params = tuple(p for p in HOURLY_PARAMS if not self._kept_serves(p, run))
        try:
            data = await async_fetch_forecast(session, run, self.point, params)
        except OgdUnavailable as err:
            if self._usable(snap, now):
                if self._warned_run != run:
                    self._warned_run = run
                    _LOGGER.warning("Forecast run %s not read, keeping the previous one: %s", run, err)
                return snap
            raise _failed("forecast_unreachable", str(err), error=str(err)) from err
        except OgdError as err:
            raise _failed("forecast_unreachable", str(err), error=str(err)) from err
        if PARAM_GLOBAL not in data.series:
            if self._usable(snap, now):
                return snap
            raise _failed("no_radiation_in_run", f"run {run:%Y-%m-%d %H:%M} has no global radiation for this point", run=f"{run:%Y-%m-%d %H:%M}")
        self._account(snap, data.stats.requests, data.stats.bytes)
        snap.last_requests, snap.last_bytes = data.stats.requests, data.stats.bytes
        series = dict(data.series)
        runs = {param: run for param in series}
        for param in KEPT_PARAMS:
            # not read this time, or not readable: the series of an earlier run serves
            # (one that could not be read again for as long as a forecast counts as one)
            if param not in series and self._kept_serves(param, run, _FORECAST_MAX_AGE):
                series[param] = stretched(self._series[param], [ts for ts, _value in series[PARAM_GLOBAL]])
                runs[param] = self._series_run[param]
        self._series, self._series_run = series, runs
        snap.run = run
        snap.fetched = now
        snap.missing = [param for param in data.missing if param not in series]
        self._missing_tries = 0
        self._given_up -= set(data.series)
        self._compute(snap)
        if data.missing:
            _LOGGER.debug("Run %s: parameters not read: %s", run, ", ".join(data.missing))
        return snap

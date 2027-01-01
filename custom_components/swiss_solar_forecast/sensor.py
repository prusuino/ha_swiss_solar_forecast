"""Sensors of the plant (the planes' sum) and of every plane: energy of
today, tomorrow and the rest of today, power now and next hour, today's
peak, the cadastre's typical day, the snow on the modules, the hours under
low stratus, and diagnostics
about the run, the traffic, the terrain horizon, the correction from a
measurement station, the self-calibration and how accurate the forecast
was."""
from __future__ import annotations

import re
from calendar import monthrange
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfPower, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_change, async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import SolarForecastConfigEntry, fog, second_model
from .const import ATTRIBUTION, ATTRIBUTION_SECOND_MODEL, DOMAIN
from .coordinator import ForecastSnapshot, PlaneConfig, Series, SolarForecastCoordinator
from .device import device_info, entry_suffix
from .horizon import ATTRIBUTION_TERRAIN
from .planes import plane_prefix
from .snow import COVER_SHOWN
from .sonnendach import ATTRIBUTION_SONNENDACH

# The sensors only read what the coordinator holds; nothing is requested per entity.
PARALLEL_UPDATES = 0

# key: (device class, unit, state class, enabled by default, entity category)
_META: dict[str, tuple[SensorDeviceClass | None, str | None, SensorStateClass | None, bool, EntityCategory | None]] = {
    "energy_today": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, None, True, None),
    "energy_tomorrow": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, None, True, None),
    "energy_remaining_today": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, None, True, None),
    "energy_day_after_tomorrow": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, None, False, None),
    # the range the day will most likely end in, learned from the days before (only with a yield meter)
    "energy_today_low": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, None, True, None),
    "energy_today_high": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, None, False, None),
    "energy_tomorrow_low": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, None, True, None),
    "energy_tomorrow_high": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, None, False, None),
    # whether the two weather models agree on tomorrow (only with the second model)
    "confidence_tomorrow": (SensorDeviceClass.ENUM, None, None, True, None),
    "power_now": (SensorDeviceClass.POWER, UnitOfPower.WATT, SensorStateClass.MEASUREMENT, True, None),
    "power_next_hour": (SensorDeviceClass.POWER, UnitOfPower.WATT, SensorStateClass.MEASUREMENT, True, None),
    "peak_power_today": (SensorDeviceClass.POWER, UnitOfPower.WATT, None, True, None),
    "peak_time_today": (SensorDeviceClass.TIMESTAMP, None, None, True, None),
    "peak_power_tomorrow": (SensorDeviceClass.POWER, UnitOfPower.WATT, None, False, None),
    # the start of today's hours in a row with the most energy: when to run what can wait for the sun
    "best_hours_today": (SensorDeviceClass.TIMESTAMP, None, None, True, None),
    # from the Sonnendach cadastre, only for planes chosen there
    "typical_day_energy": (SensorDeviceClass.ENERGY, UnitOfEnergy.KILO_WATT_HOUR, None, True, None),
    "forecast_vs_typical": (None, "%", SensorStateClass.MEASUREMENT, True, None),
    # today's daylight hours the forecast sees under low stratus (unknown while a run carries no cloud layers)
    "low_stratus_today": (SensorDeviceClass.DURATION, UnitOfTime.HOURS, None, True, None),
    "run": (SensorDeviceClass.TIMESTAMP, None, None, False, EntityCategory.DIAGNOSTIC),
    "requests_today": (None, None, SensorStateClass.TOTAL, False, EntityCategory.DIAGNOSTIC),
    "bytes_today": (SensorDeviceClass.DATA_SIZE, "B", SensorStateClass.TOTAL, False, EntityCategory.DIAGNOSTIC),
    # only with the snow model / the terrain horizon / the station correction switched on / with a yield meter set
    "snow_cover": (None, "%", SensorStateClass.MEASUREMENT, True, None),
    "terrain_horizon": (None, "°", SensorStateClass.MEASUREMENT, True, EntityCategory.DIAGNOSTIC),
    "station_correction": (None, "%", SensorStateClass.MEASUREMENT, True, EntityCategory.DIAGNOSTIC),
    "calibration_factor": (None, None, SensorStateClass.MEASUREMENT, True, EntityCategory.DIAGNOSTIC),
    "accuracy_7_days": (None, "%", SensorStateClass.MEASUREMENT, True, EntityCategory.DIAGNOSTIC),
    "accuracy_30_days": (None, "%", SensorStateClass.MEASUREMENT, True, EntityCategory.DIAGNOSTIC),
}
_TRAFFIC_KEYS = ("requests_today", "bytes_today")  # totals that start again every local day
_RANGE_KEYS = ("energy_today_low", "energy_today_high", "energy_tomorrow_low", "energy_tomorrow_high")
_ROOF_KEYS = ("typical_day_energy", "forecast_vs_typical")
_ACCURACY_DAYS = {"accuracy_7_days": 7, "accuracy_30_days": 30}
# per plane: the figures worth a sensor of their own (the rest is in the plant's attributes)
_PLANE_KEYS = ("energy_today", "energy_tomorrow", "power_now", "peak_power_today", "typical_day_energy", "forecast_vs_typical")
_PLANE_ENABLED = ("energy_today", "power_now")
_BEST_HOURS = 3  # the length of the run the sensor "best hours today" stands for
_BEST_LENGTHS = (1, 2, 3, 4, 5, 6)  # the lengths its attributes carry a start for
_TICK = timedelta(minutes=5)  # the time-dependent values (now, remaining) move between runs


async def async_setup_entry(hass: HomeAssistant, entry: SolarForecastConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    any_roof = any(p.has_roof for p in coordinator.planes)
    optional = {
        "snow_cover": coordinator.use_snow,
        "terrain_horizon": coordinator.use_horizon,
        "station_correction": coordinator.use_station,
        "confidence_tomorrow": coordinator.use_second_model,
        "calibration_factor": coordinator.calibration is not None,
        "accuracy_7_days": coordinator.accuracy is not None,
        "accuracy_30_days": coordinator.accuracy is not None,
        **dict.fromkeys(_RANGE_KEYS, coordinator.accuracy is not None),
    }
    entities: list[SensorEntity] = [
        PlantSensor(coordinator, entry, key) for key in _META if (any_roof or key not in _ROOF_KEYS) and optional.get(key, True)
    ]
    if len(coordinator.planes) > 1:
        for plane in coordinator.planes:
            entities += [PlaneSensor(coordinator, entry, key, plane) for key in _PLANE_KEYS if plane.has_roof or key not in _ROOF_KEYS]
    # What the entry no longer provides leaves the registry, it would only
    # stand there unavailable: a sensor switched off in the options, the
    # sensors of a plane that was removed, the per-plane sensors of a plant
    # left with one plane, the cadastre's yardstick of a roof now entered
    # by hand.
    provided = {entity.unique_id for entity in entities}
    registry = er.async_get(hass)
    for known in er.async_entries_for_config_entry(registry, entry.entry_id):
        if known.domain == "sensor" and known.unique_id not in provided:
            registry.async_remove(known.entity_id)
    numbers = _plane_numbers(registry, entry, coordinator.planes)
    for entity in entities:
        if isinstance(entity, PlaneSensor):
            entity.suggest_number(numbers[entity.plane_key])
    async_add_entities(entities)

    @callback
    def _tick(_now: datetime) -> None:
        for entity in entities:
            if entity.enabled:
                entity.async_write_ha_state()

    entry.async_on_unload(async_track_time_interval(hass, _tick, _TICK))
    # The tick counts from the setup, so it falls anywhere in its five minutes:
    # the day's figures and curves turn with the local day, just after midnight.
    entry.async_on_unload(async_track_time_change(hass, _tick, hour=0, minute=0, second=1))


def _plane_numbers(registry: er.EntityRegistry, entry: SolarForecastConfigEntry, planes: list[PlaneConfig]) -> dict[str, int]:
    """The number in the entity ids suggested for the sensors of each
    plane (`…_plane<n>_…`). Only a sensor created now takes the
    suggestion. A plane that has sensors keeps their number, so a sensor
    it gets later sits beside its others. A new plane takes its place in
    the list, or the next number no other plane's sensors carry: after
    the first of three planes is removed, a plane added is plane 4, not a
    second plane 3."""
    numbered = re.compile(re.escape(f"sensor.{DOMAIN}_{entry_suffix(entry)}_plane") + r"(\d+)_")
    prefixes = {f"{entry.entry_id}_{plane_prefix(plane.key)}": plane.key for plane in planes}
    numbers: dict[str, int] = {}
    in_use: set[int] = set()
    for known in er.async_entries_for_config_entry(registry, entry.entry_id):
        match = numbered.match(known.entity_id)
        if match is None:
            continue
        in_use.add(int(match[1]))
        for prefix, key in prefixes.items():
            if known.unique_id.startswith(prefix):
                numbers.setdefault(key, int(match[1]))
    for plane in planes:
        if plane.key in numbers:
            continue
        number = plane.index + 1
        while number in in_use:
            number += 1
        in_use.add(number)
        numbers[plane.key] = number
    return numbers


def _kwh(wh: float | None) -> float | None:
    return None if wh is None else round(wh / 1000.0, 3)


# the energy sensors that carry the curve of their day, and which day that is
_CURVE_DAY = {"energy_today": 0, "energy_tomorrow": 1, "energy_day_after_tomorrow": 2}


def _curve(series: Series, day: date) -> list[dict[str, Any]]:
    """The hours of a local day as a list, for what plans with a curve (an
    energy optimiser, a chart): start and end in local time and the mean
    power of the hour in W. The night's hours are in it with 0."""
    hours = sorted((h for h in series.hours if dt_util.as_local(h.start).date() == day), key=lambda h: h.start)
    return [
        {
            "start": dt_util.as_local(h.start).isoformat(),
            "end": dt_util.as_local(h.start + timedelta(hours=1)).isoformat(),
            "value": round(h.power_kw * 1000),
        }
        for h in hours
    ]


def _value(key: str, series: Series, typical_wh: Callable[[date], float | None], day0: date, day1: date, day2: date, now: datetime) -> Any:
    """The figure of a key for a series (the plant's or a plane's)."""
    if key == "energy_today":
        return _kwh(series.day_energy_wh(day0))
    if key == "energy_tomorrow":
        return _kwh(series.day_energy_wh(day1))
    if key == "energy_day_after_tomorrow":
        return _kwh(series.day_energy_wh(day2))
    if key == "energy_remaining_today":
        return _kwh(series.remaining_today_wh(now))
    if key == "power_now":
        hour = series.hour_at(now)
        return round(hour.power_kw * 1000) if hour else None
    if key == "power_next_hour":
        hour = series.hour_at(now + timedelta(hours=1))
        return round(hour.power_kw * 1000) if hour else None
    if key == "peak_power_today":
        peak = series.peak(day0)
        return round(peak.power_kw * 1000) if peak else None
    if key == "peak_power_tomorrow":
        peak = series.peak(day1)
        return round(peak.power_kw * 1000) if peak else None
    if key == "peak_time_today":
        peak = series.peak(day0)
        return peak.start + timedelta(minutes=30) if peak and peak.power_kw > 0 else None
    if key == "best_hours_today":
        found = series.best_window(day0, _BEST_HOURS)
        return found[0] if found else None
    if key == "typical_day_energy":
        return _kwh(typical_wh(day0))
    if key == "forecast_vs_typical":
        typical = typical_wh(day0)
        today = series.day_energy_wh(day0)
        return round(today / typical * 100) if typical and today is not None else None
    return None


class _Base(CoordinatorEntity[SolarForecastCoordinator], SensorEntity):
    _attr_has_entity_name = True
    _attr_attribution = ATTRIBUTION

    def __init__(
        self, coordinator: SolarForecastCoordinator, entry: SolarForecastConfigEntry, key: str, suffix: str = "", object_suffix: str | None = None
    ) -> None:
        super().__init__(coordinator)
        self._key = key
        self._entry = entry
        device_class, unit, state_class, enabled, category = _META[key]
        if device_class is not None:
            self._attr_device_class = device_class
        if unit is not None:
            self._attr_native_unit_of_measurement = unit
        if device_class is SensorDeviceClass.ENUM:
            self._attr_options = ["high", "medium", "low"]
        if state_class is not None:
            self._attr_state_class = state_class
        if category is not None:
            self._attr_entity_category = category
        if key in _ROOF_KEYS:
            self._attr_attribution = ATTRIBUTION_SONNENDACH
        elif key == "terrain_horizon":
            self._attr_attribution = ATTRIBUTION_TERRAIN
        elif coordinator.use_second_model:
            self._attr_attribution = ATTRIBUTION_SECOND_MODEL
        self._attr_entity_registry_enabled_default = enabled
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry.entry_id}_{suffix}{key}"
        # the id suggested on first creation: keeps two plants apart, stays stable on renames
        self.entity_id = f"sensor.{DOMAIN}_{entry_suffix(entry)}_{suffix if object_suffix is None else object_suffix}{key}"
        self._attr_device_info = device_info(entry)
        if key in ("energy_today", "energy_tomorrow", "energy_day_after_tomorrow", "energy_remaining_today", "typical_day_energy", *_RANGE_KEYS):
            self._attr_suggested_display_precision = 2
        elif unit == UnitOfPower.WATT:
            self._attr_suggested_display_precision = 0
        elif key == "terrain_horizon":
            self._attr_suggested_display_precision = 1
        elif key == "calibration_factor":
            self._attr_suggested_display_precision = 2
        elif key in _ACCURACY_DAYS:
            self._attr_suggested_display_precision = 1
        elif key in ("snow_cover", "station_correction", "low_stratus_today"):
            self._attr_suggested_display_precision = 0

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data is not None and bool(self.coordinator.data.plant.hours)

    def _days(self) -> tuple[date, date, date]:
        today = dt_util.now().date()
        return today, today + timedelta(days=1), today + timedelta(days=2)


def _daylight(snap: ForecastSnapshot) -> list[datetime]:
    """The starts of the hours in which the forecast has light."""
    return [hour.start for hour in snap.raw_plant.hours if (hour.ghi or 0) > 0]


class PlantSensor(_Base):
    """The plant: the planes' sum."""

    def _range_wh(self) -> float | None:
        """The low or high figure of today or tomorrow. Of today only what is
        still to come is uncertain: the hours that are over count as they are."""
        accuracy = self.coordinator.accuracy
        day0, day1, _day2 = self._days()
        spread = None if accuracy is None else accuracy.spread(day0)
        if spread is None:
            return None
        plant = self.coordinator.data.plant
        factor = spread[0] if self._key.endswith("_low") else spread[1]
        if self._key.startswith("energy_tomorrow"):
            tomorrow = plant.day_energy_wh(day1)
            return None if tomorrow is None else tomorrow * factor
        today, remaining = plant.day_energy_wh(day0), plant.remaining_today_wh(dt_util.utcnow())
        if today is None or remaining is None:
            return None
        return max(0.0, today - remaining) + remaining * factor

    # the curve changes with every run and would fill the database
    _unrecorded_attributes = frozenset({"forecast"})

    @property
    def last_reset(self) -> datetime | None:
        """Since when the day's traffic counters count: they start again with the local day."""
        if self._key in _TRAFFIC_KEYS:
            return self.coordinator.data.traffic_day
        return None

    @property
    def native_value(self) -> Any:
        snap: ForecastSnapshot = self.coordinator.data
        if self._key == "run":
            return snap.run
        if self._key == "requests_today":
            return snap.requests_today
        if self._key == "bytes_today":
            return snap.bytes_today
        if self._key == "terrain_horizon":
            horizon = self.coordinator.horizon
            return None if horizon is None else round(horizon.highest[0], 1)
        if self._key == "station_correction":
            # what the station measured in the last hour, in percent of what was forecast for it
            found = self.coordinator.correction
            return None if found is None or not found.comparable else round(found.ratio * 100)
        if self._key == "calibration_factor":
            calibration = self.coordinator.calibration
            return None if calibration is None else round(calibration.overall, 3)
        day0, day1, day2 = self._days()
        if self._key in _ACCURACY_DAYS:
            accuracy = self.coordinator.accuracy
            return None if accuracy is None else accuracy.figures(day0, _ACCURACY_DAYS[self._key])["day_ahead_accuracy"]
        if self._key in _RANGE_KEYS:
            return _kwh(self._range_wh())
        if self._key == "snow_cover":
            hour = snap.plant.hour_at(dt_util.utcnow())
            return round(hour.snow_cover * 100) if hour and snap.snow_known else None
        if self._key == "low_stratus_today":
            return len(fog.day_hours(snap.stratus, _daylight(snap), day0, dt_util.as_local)) if snap.stratus_known else None
        if self._key == "confidence_tomorrow":
            return second_model.confidence(snap.apart.get(day1))
        if self._key == "forecast_vs_typical":
            # like against like: only the planes with a cadastre roof have an expectation
            typical = self.coordinator.typical_day_wh(day0)
            today = [
                wh for p, series in zip(self.coordinator.planes, snap.planes) if p.has_roof and (wh := series.day_energy_wh(day0)) is not None
            ]
            return round(sum(today) / typical * 100) if typical and today else None
        return _value(self._key, snap.plant, self.coordinator.typical_day_wh, day0, day1, day2, dt_util.utcnow())

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        snap: ForecastSnapshot = self.coordinator.data
        if self._key == "energy_today":
            day0 = self._days()[0]
            return {
                # today's hours as a list, the same on the sensors of tomorrow and the day after
                "forecast": _curve(snap.plant, day0),
                "hourly": {h.start.isoformat(): round(h.power_kw * 1000) for h in snap.plant.hours},
                "daily": snap.plant.daily_kwh(),
                "planes": {p.label: _kwh(series.day_energy_wh(day0)) for p, series in zip(self.coordinator.planes, snap.planes)},
                "kwp": round(self.coordinator.total_kwp, 2),
                "diffuse_from_forecast": snap.diffuse_forecast,
                "terrain_horizon": self.coordinator.horizon is not None,
                "calibrated": self.coordinator.calibration is not None and self.coordinator.calibration.samples > 0,
                # today's hours that are over and count with what the yield meter counted in them
                "measured_hours": sum(1 for start in snap.plant.measured if dt_util.as_local(start).date() == day0),
                "station_correction": self.coordinator.correction is not None,
                # the sky over the plant as its own meter tells it, in percent of a cloudless sky's radiation; it
                # corrects the hours just ahead in the season of low sun
                "own_sky": None if (own := self.coordinator.own_sky) is None or own.sky is None else round(own.sky * 100),
                # whether a factor learned for a kind of sky is at work on the hours further ahead
                "sky_correction": self.coordinator.sky is not None and self.coordinator.sky.in_force and self.coordinator.station_trust > 0,
                # whether the second weather model is mixed in
                "second_model": second_model.NAME if self.coordinator.second_model_read is not None else None,
            }
        if self._key in _CURVE_DAY:
            return {"forecast": _curve(snap.plant, self._days()[_CURVE_DAY[self._key]])}
        if self._key == "best_hours_today":
            day0, day1, _day2 = self._days()
            best = snap.plant.best_window(day0, _BEST_HOURS)
            total = snap.plant.day_energy_wh(day0)
            tomorrow = snap.plant.best_window(day1, _BEST_HOURS)
            starts = {length: snap.plant.best_window(day0, length) for length in _BEST_LENGTHS}
            return {
                "end": (best[0] + timedelta(hours=_BEST_HOURS)).isoformat() if best else None,
                "energy": _kwh(best[1]) if best else None,
                # what these hours hold of the whole day, in percent
                "share_of_day": round(best[1] / total * 100) if best and total else None,
                # the same for a run of another length: hours in a row -> their start
                "start_by_hours": {str(length): window[0].isoformat() for length, window in starts.items() if window},
                "tomorrow": tomorrow[0].isoformat() if tomorrow else None,
                "energy_tomorrow": _kwh(tomorrow[1]) if tomorrow else None,
            }
        if self._key == "terrain_horizon":
            horizon = self.coordinator.horizon
            if horizon is None:
                return None
            return {
                "highest_azimuth": horizon.highest[1],
                "site_height": horizon.site_height,
                "profile": horizon.profile(),
                "fetched": horizon.fetched or None,
            }
        if self._key == "calibration_factor":
            calibration = self.coordinator.calibration
            if calibration is None:
                return None
            day0 = self._days()[0]
            learned = calibration.factors()
            today = {}
            for lit_hour in snap.raw_plant.hours:
                local = dt_util.as_local(lit_hour.start)
                if local.date() != day0 or (lit_hour.ghi or 0) <= 0:
                    continue
                if lit_hour.start in snap.stratus:
                    if calibration.stratus_learned:
                        today[local.strftime("%H:%M")] = round(calibration.stratus_factor, 3)
                elif (key := calibration.bin_of(lit_hour.start)) in learned:
                    today[local.strftime("%H:%M")] = learned[key]
            return {
                # today's hours whose part of the sky has evidence of its own (the others take the overall factor),
                # and the hours under low stratus once such hours were learned
                "hourly": today,
                # all that was learned, by the sun's bearing and height in degrees (the lower edges of each part)
                "sun_position": learned,
                # the factor of the hours under low stratus and how many of them stand behind it (older ones fade)
                "low_stratus": round(calibration.stratus_factor, 3) if calibration.stratus_learned else None,
                "low_stratus_samples": round(calibration.stratus[2], 1),
                "samples": calibration.samples,
                "last_sample": calibration.last_sample or None,
                "yield_sensor": self.coordinator.yield_sensor,
                "energy_today_uncalibrated": _kwh(snap.raw_plant.day_energy_wh(day0)),
            }
        if self._key == "station_correction":
            station = self.coordinator.station
            found = self.coordinator.correction
            sky = self.coordinator.sky
            view = self.coordinator.sky_view if station else None
            now = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
            return {
                "station": station.get("name") or None,
                "distance_km": station.get("distance_km"),
                "measured_w_m2": None if found is None else found.measured,
                "forecast_w_m2": None if found is None else found.expected,
                "measured_at": None if found is None else found.measured_at.isoformat(),
                # the share of the difference that is applied to the current hour
                "weight": None if found is None else round(found.weight(now), 2),
                # the season of low sun: the share of a cloudless sky's radiation the station received, which is
                # carried forward, and how much of the current hour is taken from it
                "clear_sky_share": None if found is None or found.sky is None else round(found.sky * 100),
                "clear_sky_weight": None if found is None else round(found.season * found.sky_weight(now), 2),
                # what was learned for the hours further ahead: the factor on the forecast radiation under a clear,
                # a mixed and a grey sky (none while a sky has too few hours), and the hours behind each (older ones fade)
                "sky_factors": None if sky is None else sky.factors(),
                "sky_hours": None if sky is None else sky.hours(),
                "sky_samples": None if sky is None else sky.samples,
                "sky_last_sample": None if sky is None else sky.last_sample or None,
                # the station's own shade, from its record: whether the sun stands in it now (the station is then
                # not asked), and per compass bearing the height of the sun up to which the sensor is in the shade
                "station_in_shade": self.coordinator.station_in_shade,
                "station_shade": None if view is None or not view.known else {str(bearing): height for bearing, height in view.profile().items()},
            }
        if self._key in _ACCURACY_DAYS:
            accuracy = self.coordinator.accuracy
            if accuracy is None:
                return None
            figures = accuracy.figures(self._days()[0], _ACCURACY_DAYS[self._key])
            del figures["day_ahead_accuracy"]  # the state
            return figures
        if self._key in _RANGE_KEYS:
            accuracy = self.coordinator.accuracy
            spread = None if accuracy is None else accuracy.spread(self._days()[0])
            if spread is None:
                return None
            return {
                # what the energy still to come is multiplied with, and the days this was learned from
                "factor": round(spread[0] if self._key.endswith("_low") else spread[1], 3),
                "days": spread[2],
            }
        if self._key == "confidence_tomorrow":
            day0, day1, day2 = self._days()
            return {
                # how far the two weather models are apart, in percent of a cloudless day's radiation
                "models_apart": None if (distance := snap.apart.get(day1)) is None else round(distance * 100),
                "today": second_model.confidence(snap.apart.get(day0)),
                "day_after_tomorrow": second_model.confidence(snap.apart.get(day2)),
            }
        if self._key == "low_stratus_today":
            if not snap.stratus_known:
                return None
            day0, day1, _day2 = self._days()
            lit = _daylight(snap)
            clears = fog.clears_at(snap.stratus, lit, day0, dt_util.as_local)
            return {
                # the hours of today under low stratus, by their start in local time
                "hours": [dt_util.as_local(start).strftime("%H:%M") for start in fog.day_hours(snap.stratus, lit, day0, dt_util.as_local)],
                # when the lid is expected to open: the end of today's last such hour, if daylight follows it
                "clears_at": clears.isoformat() if clears else None,
                "daylight_hours": sum(1 for start in lit if dt_util.as_local(start).date() == day0),
                "tomorrow": len(fog.day_hours(snap.stratus, lit, day1, dt_util.as_local)),
            }
        if self._key == "snow_cover":
            now = dt_util.utcnow()
            hour = snap.plant.hour_at(now)
            if hour is None or not snap.snow_known:
                return None
            day0 = self._days()[0]
            ground = snap.ground_snow.get(hour.start)
            covers = {p.label: series.hour_at(now) for p, series in zip(self.coordinator.planes, snap.planes)}
            # when the modules are expected to be free again: the first hour without snow on them
            free = next((h.start for h in snap.plant.hours if h.start > hour.start and h.snow_cover < COVER_SHOWN), None)
            return {
                "planes": {label: round(h.snow_cover * 100) for label, h in covers.items() if h is not None},
                "ground_snow_mm": None if ground is None else round(ground, 1),
                "snow_free_from": free.isoformat() if free and hour.snow_cover >= COVER_SHOWN else None,
                "energy_lost_today": _kwh(sum(h.snow_loss_kw * 1000.0 for h in snap.plant.hours if dt_util.as_local(h.start).date() == day0)),
            }
        if self._key == "run":
            return {
                "fetched": snap.fetched.isoformat() if snap.fetched else None,
                "missing": snap.missing,
                "requests": snap.last_requests,
                "bytes": snap.last_bytes,
            }
        if self._key == "typical_day_energy":
            day0, day1, _day2 = self._days()
            typical = self.coordinator.typical_day_wh(day0)
            return {
                "typical_tomorrow": _kwh(self.coordinator.typical_day_wh(day1)),
                "typical_month_total": _kwh((typical or 0) * monthrange(day0.year, day0.month)[1]) if typical else None,
                "planes": {p.label: _kwh(p.typical_day_wh(day0)) for p in self.coordinator.planes if p.has_roof},
            }
        return None


class PlaneSensor(_Base):
    """One plane of a plant with several. The sensor belongs to the plane
    by the plane's own id, not by its place in the list: the planes that
    stay keep their sensors when another one is removed."""

    def __init__(self, coordinator: SolarForecastCoordinator, entry: SolarForecastConfigEntry, key: str, plane: PlaneConfig) -> None:
        super().__init__(coordinator, entry, key, suffix=plane_prefix(plane.key), object_suffix=f"plane{plane.index + 1}_")
        self._plane = plane
        self.plane_key = plane.key
        self._attr_translation_key = f"plane_{key}"
        self._attr_translation_placeholders = {"plane": plane.label}
        self._attr_entity_registry_enabled_default = key in _PLANE_ENABLED

    def suggest_number(self, number: int) -> None:
        """The number in the entity id suggested on first creation; before the sensor is added."""
        self.entity_id = f"sensor.{DOMAIN}_{entry_suffix(self._entry)}_plane{number}_{self._key}"

    @property
    def native_value(self) -> Any:
        snap: ForecastSnapshot = self.coordinator.data
        if self._plane.index >= len(snap.planes):
            return None
        day0, day1, day2 = self._days()
        return _value(self._key, snap.planes[self._plane.index], self._plane.typical_day_wh, day0, day1, day2, dt_util.utcnow())

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        raw = self._plane.raw
        if self._key == "energy_today":
            return {
                "kwp": self._plane.plane.kwp,
                "azimuth": self._plane.plane.azimuth,
                "tilt": self._plane.plane.tilt,
                "roof_area_m2": raw.get("roof_area"),
                "roof_suitability_class": raw.get("roof_class"),
            }
        return None

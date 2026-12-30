"""The sky over the plant, told from its yield meter: the arithmetic, what
it is not told from, and what the coordinator does with it."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.swiss_solar_forecast import ownsky
from custom_components.swiss_solar_forecast.diagnostics import async_get_config_entry_diagnostics
from custom_components.swiss_solar_forecast.nowcast import Correction
from custom_components.swiss_solar_forecast.ogd import Station
from custom_components.swiss_solar_forecast.ownsky import Readings, clear_share, correction, together
from custom_components.swiss_solar_forecast.solar import Plane, clear_sky, plane_irradiance, plane_power_kw, sun_position

from .test_init import PREFIX, _entry, _full_hour, _setup

LAT, LON = 47.3769, 8.5417
NOON = datetime(2026, 1, 15, 11, 0, tzinfo=UTC)
STEP = timedelta(minutes=10)
PLANES = [Plane(5.0, 140.0, 28.0), Plane(4.0, 230.0, 20.0)]
NEAR = Station(abbr="ZZZ", name="Somewhere", height=420.0, lat=47.38, lon=8.55)


def _made(share: float, begin: datetime, end: datetime, planes: list[Plane] = PLANES, factor: float = 1.0) -> float:
    """What the planes count under a share of a cloudless sky, in Wh."""
    total, when = 0.0, begin + STEP / 2
    while when < end:
        sun = sun_position(when, LAT, LON)
        light = share * clear_sky(when, LAT, LON)
        total += factor * sum(plane_power_kw(plane_irradiance(light, None, sun, plane), None, plane) for plane in planes) * 1000 / 6
        when += STEP
    return total


def test_the_sky_that_makes_the_meter_count_this_much() -> None:
    begin = NOON - timedelta(hours=1)
    for share in (0.15, 0.4, 0.8, 1.0):
        found = clear_share((begin, NOON, _made(share, begin, NOON)), PLANES, LAT, LON)
        assert found is not None and abs(found - share) < 0.03
    # a plant that makes half of what the model has for it, and is known to
    found = clear_share((begin, NOON, _made(0.6, begin, NOON, factor=0.5)), PLANES, LAT, LON, factor=lambda _when: 0.5)
    assert found is not None and abs(found - 0.6) < 0.03
    # nothing counted is a dark sky, more than any sky gives is a cloud's edge
    assert clear_share((begin, NOON, 0.0), PLANES, LAT, LON) == 0.0
    assert clear_share((begin, NOON, 9000.0), PLANES, LAT, LON) == 1.15


def test_what_the_sky_is_not_told_from() -> None:
    begin = NOON - timedelta(hours=1)
    counted = (begin, NOON, _made(0.9, begin, NOON))
    assert clear_share(counted, PLANES, LAT, LON, limit_kw=counted[2] / 1000) is None  # at the inverter's limit
    assert clear_share(counted, [Plane(5.0, 140.0, 28.0, inverter_kw=0.5), Plane(4.0, 230.0, 20.0, inverter_kw=0.5)], LAT, LON) is None
    assert clear_share(counted, [], LAT, LON) is None
    assert clear_share((NOON, NOON, 100.0), PLANES, LAT, LON) is None
    evening = datetime(2026, 1, 15, 16, 0, tzinfo=UTC)
    assert clear_share((evening - timedelta(hours=1), evening, 50.0), PLANES, LAT, LON) is None  # the sun is too low
    assert clear_share(counted, [Plane(5.0, 0.0, 90.0)], LAT, LON, factor=lambda _when: 0.05) is None  # a wall in the shade
    dawn = datetime(2026, 1, 15, 8, 10, tzinfo=UTC)
    assert clear_share((dawn - timedelta(minutes=50), dawn, 50.0), PLANES, LAT, LON) is None


def test_without_the_sun_on_the_modules_it_cannot_be_told() -> None:
    begin = NOON - timedelta(hours=1)
    counted = (begin, NOON, _made(0.3, begin, NOON))
    assert clear_share(counted, PLANES, LAT, LON, lambda _bearing: 5.0) is not None
    assert clear_share(counted, PLANES, LAT, LON, lambda _bearing: 25.0) is None  # the sun is behind a ridge
    assert clear_share(counted, [Plane(5.0, 0.0, 60.0)], LAT, LON) is None  # a steep roof to the north


def test_the_readings_of_the_last_hour() -> None:
    readings = Readings()
    assert readings.counted() is None
    for index in range(13):
        readings.add(NOON + index * STEP, 1000.0 + 50.0 * index)
    readings.add(NOON + 13 * STEP, None)  # the meter was away
    assert readings.counted() == (NOON + 6 * STEP, NOON + 12 * STEP, 300.0)
    readings.add(NOON + 14 * STEP, 10.0)  # a daily meter starts anew
    assert readings.values == [(NOON + 14 * STEP, 10.0)] and readings.counted() is None
    # one that moves once an hour tells no sky, one that moves every twenty minutes does
    hourly, slow = Readings(), Readings()
    for index in range(7):
        hourly.add(NOON + index * STEP, 1000.0 if index < 5 else 1300.0)
        slow.add(NOON + index * STEP, 1000.0 + 100.0 * (index // 2))
    assert hourly.counted() is None
    assert slow.counted() == (NOON + STEP, NOON + 6 * STEP, 300.0)
    # nor do twenty minutes
    short = Readings()
    for index in range(3):
        short.add(NOON + index * timedelta(minutes=5), 1000.0 + index)
    short.add(NOON + timedelta(minutes=15), 1003.0)
    assert short.counted() is None


def test_only_in_the_season_of_low_sun() -> None:
    found = correction(0.4, NOON, 120.0, LAT, LON)
    assert found is not None and found.sky == 0.4 and found.season == 1.0 and not found.comparable
    assert found.factor(NOON) == 1.0  # no ratio of its own
    assert abs(found.radiation(NOON, 100.0, 400.0) - (100.0 + found.sky_weight(NOON) * 60.0)) < 0.01
    assert correction(0.4, datetime(2026, 6, 21, 11, tzinfo=UTC), 120.0, LAT, LON) is None
    assert correction(None, NOON, 120.0, LAT, LON) is None


def test_the_station_and_the_plant_together() -> None:
    station = Correction(ratio=0.5, measured=100.0, expected=200.0, measured_at=NOON - STEP, trust=0.5, sky=0.2, season=1.0)
    plant = correction(0.6, NOON, 200.0, LAT, LON)
    assert plant is not None
    assert together((None, None)) is None and together((station, None)) is station and together((None, plant)) is plant
    both = together((station, plant))
    assert both is not None and both.sky == 0.4 and both.ratio == 0.5 and both.trust == 0.5 and both.measured_at == NOON - STEP
    assert both.sky_weight(NOON) == plant.sky_weight(NOON) > station.sky_weight(NOON)
    dim = Correction(ratio=0.5, measured=100.0, expected=200.0, measured_at=NOON, trust=0.5)
    only = together((dim, plant))
    assert only is not None and only.sky == 0.6 and only.ratio == 0.5


async def _morning(hass: HomeAssistant, freezer, storage: dict, share: float, samples: int = 30, options: dict | None = None):
    """A January morning until 10:10 UTC: the meter counts what this share of a cloudless sky makes."""
    await hass.config.async_set_time_zone("Europe/Zurich")
    freezer.move_to(datetime(2026, 1, 15, 9, 1, tzinfo=UTC))
    entry = _entry(options={"yield_sensor": "sensor.pv_total", **(options or {})})
    hass.states.async_set("sensor.pv_total", "1000.0", {"unit_of_measurement": "kWh"})
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    coordinator.calibration.samples = samples
    planes = [plane.plane for plane in coordinator.planes]
    before = {hour.start: hour.energy_wh for hour in coordinator.data.plant.hours}
    learned = dict(coordinator.calibration.log)
    wh = 1_000_000.0
    begin = datetime(2026, 1, 15, 9, 10, 5, tzinfo=UTC)
    for index in range(7):
        now = begin + index * STEP
        if index:
            wh += _made(share, now - STEP, now, planes)
        hass.states.async_set("sensor.pv_total", str(wh / 1000), {"unit_of_measurement": "kWh"})
        await _full_hour(hass, freezer, now)
    await _full_hour(hass, freezer, begin + 6 * STEP + timedelta(minutes=9))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    return entry, coordinator, before, learned


async def test_a_sun_the_forecast_did_not_see(hass: HomeAssistant, enable_custom_integrations, stratus_forecast, freezer, hass_storage) -> None:
    entry, coordinator, before, learned = await _morning(hass, freezer, hass_storage, 0.95)
    own = coordinator.own_sky
    assert own is not None and 0.85 < own.sky < 1.05 and coordinator.correction is None
    after = {hour.start: hour.energy_wh for hour in coordinator.data.plant.hours}
    running = datetime(2026, 1, 15, 10, tzinfo=UTC)
    assert after[running] > 2 * before[running] > 0
    tomorrow = running + timedelta(days=1)
    assert after[tomorrow] == before[tomorrow]
    assert running not in coordinator.data.stratus  # the lid is gone
    # the calibration learns against the forecast without the plant's own word
    key = running.isoformat()
    assert coordinator.calibration.log[key] == learned[key] and key in coordinator.calibration.stratus_log
    assert 85 < hass.states.get(PREFIX + "energy_today").attributes["own_sky"] < 105
    told = await async_get_config_entry_diagnostics(hass, entry)
    assert told["station_correction"]["own_sky"]["clear_sky_share"] == own.sky
    # the meter falls silent: the word grows old and is dropped
    hass.states.async_set("sensor.pv_total", "unavailable")
    freezer.move_to(dt_util.utcnow() + timedelta(minutes=70))
    await coordinator.async_refresh()
    assert coordinator.own_sky is None and hass.states.get(PREFIX + "energy_today").attributes["own_sky"] is None


async def test_a_young_calibration_says_nothing(hass: HomeAssistant, enable_custom_integrations, stratus_forecast, freezer, hass_storage) -> None:
    _entry_, coordinator, before, _learned = await _morning(hass, freezer, hass_storage, 0.95, samples=ownsky.MIN_SAMPLES - 5)
    assert coordinator.own_sky is None
    running = datetime(2026, 1, 15, 10, tzinfo=UTC)
    assert coordinator.data.plant.hour_at(running).energy_wh == before[running]


async def test_modules_under_snow_are_no_dark_sky(hass: HomeAssistant, enable_custom_integrations, snow_forecast, freezer, hass_storage) -> None:
    _entry_, coordinator, _before, _learned = await _morning(hass, freezer, hass_storage, 0.02)
    assert coordinator.data.plant.hour_at(datetime(2026, 1, 15, 10, tzinfo=UTC)).snow_cover > 0
    assert coordinator.own_sky is None

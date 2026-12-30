"""Hours the cloud layers call low stratus although the sun is seen: by the
second weather model, or by the station nearby."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant

from custom_components.swiss_solar_forecast.nowcast import Correction
from custom_components.swiss_solar_forecast.ogd import Station
from custom_components.swiss_solar_forecast.solar import clear_sky

from .conftest import snow_run, stratus_run
from .test_init import PREFIX, WINTER, _entry, _full_hour, _setup

FETCH_SECOND = "custom_components.swiss_solar_forecast.second_model.async_fetch"
NEAR = Station(abbr="ZZZ", name="Somewhere", height=420.0, lat=47.38, lon=8.55)
STEP = timedelta(minutes=10)


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 1, day, hour, minute, tzinfo=UTC)


async def _tomorrow_grey(hass: HomeAssistant, second: dict) -> int:
    await hass.config.async_set_time_zone("Europe/Zurich")
    with patch(FETCH_SECOND, return_value=(second, 5000)):
        entry = _entry(options={"second_model": True})
        await _setup(hass, entry)
    return hass.states.get(PREFIX + "low_stratus_today").attributes["tomorrow"]


async def test_a_second_model_with_sun_takes_the_lid_away(hass: HomeAssistant, enable_custom_integrations, stratus_forecast, freezer) -> None:
    freezer.move_to(WINTER)
    clear = snow_run(snowfall_hours=0).series
    diffuse = dict(clear["ods000h0"])
    assert await _tomorrow_grey(hass, {end: (value, diffuse[end]) for end, value in clear["gre000h0"]}) == 0


async def test_a_second_model_under_the_same_lid_leaves_it(hass: HomeAssistant, enable_custom_integrations, stratus_forecast, freezer) -> None:
    freezer.move_to(WINTER)
    grey = stratus_run().series
    diffuse = dict(grey["ods000h0"])
    assert await _tomorrow_grey(hass, {end: (value, diffuse[end]) for end, value in grey["gre000h0"]}) == 7


async def test_a_station_in_the_sun_takes_the_next_hours_out(hass: HomeAssistant, enable_custom_integrations, stratus_forecast, fake_stations, freezer) -> None:
    stations, radiation = fake_stations
    stations.return_value = ([NEAR], 150000)

    def sky(share: float, newest: datetime) -> list[tuple[datetime, float]]:
        ends = [newest - index * STEP for index in range(6)]
        return sorted((end, share * clear_sky(end - STEP / 2, 47.3769, 8.5417)) for end in ends)

    await hass.config.async_set_time_zone("Europe/Zurich")
    freezer.move_to(_at(15, 9, 40))
    radiation.return_value = (sky(0.4, _at(15, 9, 30)), 2000)  # brighter than forecast, but no sun
    entry = _entry()
    await _setup(hass, entry)
    lid = {_at(15, 8), _at(15, 9), _at(15, 10)}
    assert lid <= entry.runtime_data.data.stratus

    radiation.return_value = (sky(0.95, _at(15, 9, 40)), 2000)
    await _full_hour(hass, freezer, _at(15, 9, 56))
    left = entry.runtime_data.data.stratus
    assert _at(15, 8) in left  # over: it stays as it was forecast
    assert not {_at(15, 9), _at(15, 10)} & left
    assert _at(16, 10) in left  # tomorrow is not the station's to tell


def test_when_the_station_settles_it() -> None:
    now = _at(15, 10)

    def seen(sky: float | None, trust: float = 1.0) -> Correction:
        return Correction(ratio=1.0, measured=200.0, expected=60.0, measured_at=now, trust=trust, sky=sky, season=1.0)

    assert seen(0.9).sees_sun(now)
    assert not seen(0.6).sees_sun(now)  # bright, but no sun
    assert not seen(None).sees_sun(now)  # not the season of low sun
    assert not seen(0.9).sees_sun(now + timedelta(hours=3))  # too far ahead
    assert seen(0.9).sees_sun(now + timedelta(hours=1)) and not seen(0.9, trust=0.2).sees_sun(now + timedelta(hours=1))  # too far away

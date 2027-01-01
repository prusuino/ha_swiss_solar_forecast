"""The best hours of a day: the hours in a row with the most forecast
energy, and the sensor that gives their start. And the failed refresh, which
carries a key for its translated message."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest
from freezegun import freeze_time
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed

from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.swiss_solar_forecast.const import DOMAIN
from custom_components.swiss_solar_forecast.coordinator import Series
from custom_components.swiss_solar_forecast.ogd import OgdError, OgdUnavailable
from custom_components.swiss_solar_forecast.solar import HourForecast

from .conftest import RUN, clear_sky_run
from .test_init import PREFIX, _entry, _setup

DAY = date(2026, 6, 21)
FIND = "custom_components.swiss_solar_forecast.coordinator.async_find_latest_run"
CATALOGUE = "custom_components.swiss_solar_forecast.coordinator.async_catalogue_latest_run"
FETCH = "custom_components.swiss_solar_forecast.coordinator.async_fetch_forecast"


def _series(powers: dict[int, float]) -> Series:
    """Hours of 21 June (UTC) with the given power in kW."""
    return Series(hours=[HourForecast(start=datetime(2026, 6, 21, hour, tzinfo=UTC), ghi=500.0, dhi=None, temperature=None, poa=500.0, power_kw=kw) for hour, kw in powers.items()])


async def test_the_hours_in_a_row_with_the_most_energy(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("UTC")
    series = _series({8: 1.0, 9: 2.0, 10: 5.0, 11: 4.0, 12: 4.5, 13: 1.0})
    assert series.best_window(DAY, 3) == (datetime(2026, 6, 21, 10, tzinfo=UTC), 13500.0)
    assert series.best_window(DAY, 1) == (datetime(2026, 6, 21, 10, tzinfo=UTC), 5000.0)
    assert series.best_window(DAY, 2) == (datetime(2026, 6, 21, 10, tzinfo=UTC), 9000.0)
    assert series.best_window(DAY, 6) == (datetime(2026, 6, 21, 8, tzinfo=UTC), 17500.0)
    # more hours than the day has, another day, a day without yield
    assert series.best_window(DAY, 7) is None
    assert series.best_window(DAY + timedelta(days=1), 3) is None
    assert _series({8: 0.0, 9: 0.0, 10: 0.0}).best_window(DAY, 3) is None


async def test_a_tie_goes_to_the_earlier_hours_and_a_gap_breaks_a_row(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("UTC")
    assert _series({9: 2.0, 10: 2.0, 11: 2.0, 12: 2.0}).best_window(DAY, 2) == (datetime(2026, 6, 21, 9, tzinfo=UTC), 4000.0)
    # 11:00 is missing: 10 and 12 are not two hours in a row
    assert _series({9: 1.0, 10: 5.0, 12: 5.0, 13: 1.5}).best_window(DAY, 2) == (datetime(2026, 6, 21, 12, tzinfo=UTC), 6500.0)


@freeze_time(datetime(2026, 6, 21, 10, 15, tzinfo=UTC))
async def test_the_sensor_gives_the_start_of_the_best_three_hours(hass: HomeAssistant, enable_custom_integrations, fake_forecast) -> None:
    await hass.config.async_set_time_zone("Europe/Zurich")
    await _setup(hass, _entry())
    best = hass.states.get(PREFIX + "best_hours_today")
    assert best is not None
    start = datetime.fromisoformat(best.state)
    # a clear June day on a south and an east plane: the three hours lie around noon
    assert start.date() == DAY and 7 <= start.hour <= 11
    attributes = best.attributes
    assert datetime.fromisoformat(attributes["end"]) == start + timedelta(hours=3)
    today = float(hass.states.get(PREFIX + "energy_today").state)
    assert 0 < attributes["energy"] < today
    assert attributes["share_of_day"] == round(attributes["energy"] / today * 100)
    assert set(attributes["start_by_hours"]) == {"1", "2", "3", "4", "5", "6"}
    assert datetime.fromisoformat(attributes["start_by_hours"]["3"]) == start
    assert datetime.fromisoformat(attributes["tomorrow"]).date() == DAY + timedelta(days=1)
    assert attributes["energy_tomorrow"] > 0
    # the hour of the peak is one of the three
    peak = datetime.fromisoformat(hass.states.get(PREFIX + "peak_time_today").state)
    assert start <= peak < start + timedelta(hours=3)


async def test_a_day_without_a_forecast_has_no_best_hours(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer) -> None:
    freezer.move_to(datetime(2026, 6, 21, 10, 15, tzinfo=UTC))
    await hass.config.async_set_time_zone("Europe/Zurich")
    await _setup(hass, _entry())
    later = datetime(2026, 7, 21, 10, 15, tzinfo=UTC)  # long after the last hour of what the run holds
    freezer.move_to(later)
    with patch(FIND, return_value=later.replace(hour=4, minute=0)):  # a run of that day, with hours of June only
        async_fire_time_changed(hass, later)
        await hass.async_block_till_done()
    best = hass.states.get(PREFIX + "best_hours_today")
    assert best.state == "unknown"
    assert best.attributes["end"] is None and best.attributes["energy"] is None and best.attributes["share_of_day"] is None
    assert best.attributes["start_by_hours"] == {} and best.attributes["tomorrow"] is None and best.attributes["energy_tomorrow"] is None


@pytest.mark.parametrize(
    ("find", "catalogue", "fetch", "key", "placeholders"),
    [
        (OgdUnavailable("HTTP 503"), None, None, "forecast_unreachable", {"error": "HTTP 503"}),
        (None, None, None, "no_forecast_run", {}),
        (RUN, None, OgdUnavailable("HTTP 500 for a file"), "forecast_unreachable", {"error": "HTTP 500 for a file"}),
        (RUN, None, OgdError("no such point"), "forecast_unreachable", {"error": "no such point"}),
        (RUN, None, "empty", "no_radiation_in_run", {"run": f"{RUN:%Y-%m-%d %H:%M}"}),
    ],
)
@freeze_time(datetime(2026, 6, 21, 10, 15, tzinfo=UTC))
async def test_a_failed_refresh_names_its_translated_message(hass: HomeAssistant, enable_custom_integrations, fake_forecast, find, catalogue, fetch, key, placeholders) -> None:
    entry = _entry()
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    coordinator.data.plant.hours.clear()  # nothing usable is left to fall back on
    coordinator.data.run = None
    empty = clear_sky_run()
    empty.series.clear()
    find_patch = patch(FIND, side_effect=find) if isinstance(find, Exception) else patch(FIND, return_value=find)
    fetch_patch = patch(FETCH, side_effect=fetch) if isinstance(fetch, Exception) else patch(FETCH, return_value=empty)
    with find_patch, patch(CATALOGUE, return_value=catalogue), fetch_patch, pytest.raises(UpdateFailed) as raised:
        await coordinator._async_update_data()
    assert raised.value.translation_domain == DOMAIN
    assert raised.value.translation_key == key
    assert raised.value.translation_placeholders == placeholders
    assert str(raised.value)  # the plain text for the log and the repair notice

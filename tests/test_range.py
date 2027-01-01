"""The low and the high figure of a day: learned from what the past days
delivered of their forecast, and plain numbers for automations."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from freezegun import freeze_time
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.swiss_solar_forecast.accuracy import Accuracy

from .test_init import PREFIX, _entry, _setup

TODAY = date(2026, 6, 21)


def _days(shares: list[float], hours: int = 24) -> dict[str, list[float]]:
    """Past days with 10 kWh forecast each, of which `shares` was delivered; the last one is yesterday."""
    first = TODAY - timedelta(days=len(shares))
    return {
        (first + timedelta(days=i)).isoformat(): [10000.0 * share, 10000.0, 0.0, hours, 10000.0 * share, 10000.0, hours]
        for i, share in enumerate(shares)
    }


def test_the_outer_tenth_of_the_days_is_left_aside() -> None:
    shares = [0.1, *(0.5 + 0.05 * i for i in range(19)), 3.0]  # 21 days: 0.1, 0.5 … 1.4, 3.0
    low, high, days = Accuracy(days=_days(shares)).spread(TODAY)
    assert days == 21
    assert low == pytest.approx(0.55) and high == pytest.approx(1.35)  # the third from either end


def test_the_forecast_lies_in_the_range() -> None:
    assert Accuracy(days=_days([1.2] * 20)).spread(TODAY) == (1.0, pytest.approx(1.2), 20)
    assert Accuracy(days=_days([0.8] * 20)).spread(TODAY) == (pytest.approx(0.8), 1.0, 20)


def test_too_few_or_incomplete_days_say_nothing() -> None:
    assert Accuracy(days=_days([1.0] * 13)).spread(TODAY) is None
    assert Accuracy(days=_days([1.0] * 14)).spread(TODAY) is not None
    assert Accuracy(days=_days([1.0] * 20, hours=12)).spread(TODAY) is None
    # neither the running day nor a day without a forecast counts
    days = _days([1.0] * 13) | {TODAY.isoformat(): [1.0] * 3 + [24.0, 1.0, 1.0, 24.0], "2026-05-01": [5.0, 0.0, 0.0, 24.0, 5.0, 0.0, 24.0]}
    assert Accuracy(days=days).spread(TODAY) is None


@freeze_time(datetime(2026, 6, 21, 10, 15, tzinfo=UTC))
async def test_the_sensors_are_plain_numbers(hass: HomeAssistant, enable_custom_integrations, fake_forecast, memory_store) -> None:
    await hass.config.async_set_time_zone("Europe/Zurich")
    hass.states.async_set("sensor.pv_total", "1000", {"unit_of_measurement": "kWh"})
    entry = _entry(options={"yield_sensor": "sensor.pv_total"})
    registry = er.async_get(hass)
    for key in ("energy_today_high", "energy_tomorrow_high"):
        registry.async_get_or_create("sensor", "swiss_solar_forecast", f"{entry.entry_id}_{key}", suggested_object_id=f"swiss_solar_forecast_1234_{key}", disabled_by=None)
    await _setup(hass, entry)
    low = hass.states.get(PREFIX + "energy_tomorrow_low")
    assert low.state == "unknown" and "factor" not in low.attributes  # nothing learned yet

    coordinator = entry.runtime_data
    coordinator.accuracy.days = _days([0.5] * 10 + [2.0] * 10)
    coordinator.async_update_listeners()
    await hass.async_block_till_done()
    value = lambda key: float(hass.states.get(PREFIX + key).state)  # noqa: E731
    assert value("energy_tomorrow_low") == pytest.approx(value("energy_tomorrow") * 0.5, abs=0.002)
    assert value("energy_tomorrow_high") == pytest.approx(value("energy_tomorrow") * 2.0, abs=0.002)
    # of today only what is still to come is uncertain
    over = value("energy_today") - value("energy_remaining_today")
    assert over > 1
    assert value("energy_today_low") == pytest.approx(over + value("energy_remaining_today") * 0.5, abs=0.002)
    assert value("energy_today_high") == pytest.approx(over + value("energy_remaining_today") * 2.0, abs=0.002)
    attributes = hass.states.get(PREFIX + "energy_tomorrow_low").attributes
    assert attributes["factor"] == 0.5 and attributes["days"] == 20 and attributes["unit_of_measurement"] == "kWh"


@freeze_time(datetime(2026, 6, 21, 10, 15, tzinfo=UTC))
async def test_no_yield_meter_no_range(hass: HomeAssistant, enable_custom_integrations, fake_forecast) -> None:
    await _setup(hass, _entry())
    assert hass.states.get(PREFIX + "energy_tomorrow_low") is None

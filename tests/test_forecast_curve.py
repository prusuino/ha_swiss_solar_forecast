"""The forecast as a curve: the attribute `forecast` of the energy sensors,
the hours of a local day as a list for what plans with a curve."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from freezegun import freeze_time
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from custom_components.swiss_solar_forecast.coordinator import Series
from custom_components.swiss_solar_forecast.sensor import PlantSensor, _curve
from custom_components.swiss_solar_forecast.solar import HourForecast

from .test_init import PREFIX, _entry, _setup

DAY = date(2026, 6, 21)


def _hour(start: datetime, kw: float) -> HourForecast:
    return HourForecast(start=start, ghi=500.0, dhi=None, temperature=None, poa=500.0, power_kw=kw)


async def test_the_hours_of_a_local_day_in_order(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("Europe/Zurich")
    # 22:00 UTC of the 20th is midnight of the 21st in Zurich; the hours come unsorted
    series = Series(
        hours=[
            _hour(datetime(2026, 6, 21, 10, tzinfo=UTC), 5.1204),
            _hour(datetime(2026, 6, 20, 22, tzinfo=UTC), 0.0),
            _hour(datetime(2026, 6, 20, 21, tzinfo=UTC), 0.3),  # still the 20th
            _hour(datetime(2026, 6, 21, 22, tzinfo=UTC), 0.2),  # already the 22nd
        ]
    )
    assert _curve(series, DAY) == [
        {"start": "2026-06-21T00:00:00+02:00", "end": "2026-06-21T01:00:00+02:00", "value": 0},
        {"start": "2026-06-21T12:00:00+02:00", "end": "2026-06-21T13:00:00+02:00", "value": 5120},
    ]
    assert _curve(series, DAY + timedelta(days=5)) == []


async def test_the_day_the_clocks_go_back_has_25_hours(hass: HomeAssistant) -> None:
    await hass.config.async_set_time_zone("Europe/Zurich")
    first = datetime(2026, 10, 24, 22, tzinfo=UTC)  # midnight of 25 October in Zurich
    series = Series(hours=[_hour(first + timedelta(hours=i), 1.0) for i in range(30)])
    curve = _curve(series, date(2026, 10, 25))
    assert len(curve) == 25
    assert curve[2]["start"] == "2026-10-25T02:00:00+02:00" and curve[3]["start"] == "2026-10-25T02:00:00+01:00"
    assert all(datetime.fromisoformat(point["end"]) - datetime.fromisoformat(point["start"]) == timedelta(hours=1) for point in curve)


@freeze_time(datetime(2026, 6, 21, 10, 15, tzinfo=UTC))
async def test_the_energy_sensors_carry_the_curve_of_their_day(hass: HomeAssistant, enable_custom_integrations, fake_forecast) -> None:
    await hass.config.async_set_time_zone("Europe/Zurich")
    entry = _entry()
    registry = er.async_get(hass)
    # the day after tomorrow is disabled by default: enabled before the setup
    registry.async_get_or_create("sensor", "swiss_solar_forecast", f"{entry.entry_id}_energy_day_after_tomorrow", suggested_object_id="swiss_solar_forecast_1234_energy_day_after_tomorrow", disabled_by=None)
    await _setup(hass, entry)
    today = hass.states.get(PREFIX + "energy_today")
    tomorrow = hass.states.get(PREFIX + "energy_tomorrow")
    curve = today.attributes["forecast"]
    # the run starts at 00:00 UTC, which is 02:00 in Zurich: 22 hours of the 21st
    assert len(curve) == 22
    assert all(datetime.fromisoformat(point["start"]).date() == DAY for point in curve)
    assert [point["start"] for point in curve] == sorted(point["start"] for point in curve)
    # the hours' mean power adds up to the day's energy, and the night is in the list with 0
    assert abs(sum(point["value"] for point in curve) / 1000 - float(today.state)) < 0.02
    assert curve[0]["value"] == 0 and max(point["value"] for point in curve) > 1000
    # the same figures as the attribute `hourly`, which stays
    hourly = today.attributes["hourly"]
    assert all(hourly[datetime.fromisoformat(point["start"]).astimezone(UTC).isoformat()] == point["value"] for point in curve)
    # tomorrow's sensor carries tomorrow's hours and nothing else
    assert set(tomorrow.attributes) >= {"forecast"} and "hourly" not in tomorrow.attributes
    assert len(tomorrow.attributes["forecast"]) == 24
    assert datetime.fromisoformat(tomorrow.attributes["forecast"][0]["start"]) == datetime.fromisoformat(curve[-1]["end"])
    after = hass.states.get(PREFIX + "energy_day_after_tomorrow")
    assert after is not None and {datetime.fromisoformat(point["start"]).date() for point in after.attributes["forecast"]} == {DAY + timedelta(days=2)}
    # the other sensors have no curve
    assert "forecast" not in (hass.states.get(PREFIX + "power_now").attributes)


def test_the_curve_is_not_recorded() -> None:
    assert "forecast" in PlantSensor._unrecorded_attributes

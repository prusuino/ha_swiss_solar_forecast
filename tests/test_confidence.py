"""How far the two weather models are apart on a day, and what the sensor makes of it."""
from __future__ import annotations

from datetime import UTC, date, datetime
from unittest.mock import patch

from homeassistant.core import HomeAssistant

from custom_components.swiss_solar_forecast import second_model

from .conftest import clear_sky_run
from .test_init import NOW, PREFIX, _entry, _setup

LAT, LON = 47.3769, 8.5417
FETCH_SECOND = "custom_components.swiss_solar_forecast.second_model.async_fetch"


def _day(share: float) -> second_model.Radiation:
    return {end: (value * share, value * share / 3) for end, value in clear_sky_run().series["gre000h0"]}


def _apart(share: float) -> dict[date, float]:
    return second_model.apart(clear_sky_run().series["gre000h0"], _day(share), LAT, LON, lambda when: when.date())


def test_the_distance_of_the_models() -> None:
    assert set(_apart(1.0).values()) == {0.0} and len(_apart(1.0)) == 3
    assert 0.3 < _apart(0.5)[date(2026, 6, 22)] < 0.6 and abs(_apart(1.5)[date(2026, 6, 22)] - _apart(0.5)[date(2026, 6, 22)]) < 1e-9
    assert second_model.apart(clear_sky_run().series["gre000h0"], {}, LAT, LON, lambda when: when.date()) == {}
    # a day one of them has only in part is not compared
    part = _day(1.0)
    del part[datetime(2026, 6, 22, 12, tzinfo=UTC)]
    assert date(2026, 6, 22) not in second_model.apart(clear_sky_run().series["gre000h0"], part, LAT, LON, lambda when: when.date())


def test_what_it_says() -> None:
    assert [second_model.confidence(value) for value in (None, 0.0, 0.06, 0.1599, 0.16, 0.9)] == [None, "high", "medium", "medium", "low", "low"]


async def test_the_sensor(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer) -> None:
    freezer.move_to(NOW)
    for share, word in ((1.0, "high"), (0.4, "low")):
        with patch(FETCH_SECOND, return_value=(_day(share), 5000)):
            entry = _entry(options={"second_model": True})
            await _setup(hass, entry)
        state = hass.states.get(PREFIX + "confidence_tomorrow")
        assert state.state == word and state.attributes["options"] == ["high", "medium", "low"]
        assert state.attributes["today"] == word and (state.attributes["models_apart"] == 0) == (word == "high")
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()


async def test_only_with_two_models(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer) -> None:
    freezer.move_to(NOW)
    await _setup(hass, _entry())
    assert hass.states.get(PREFIX + "confidence_tomorrow") is None


async def test_unknown_without_an_answer(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer) -> None:
    freezer.move_to(NOW)
    with patch(FETCH_SECOND, side_effect=second_model.SecondModelError("gone")):
        await _setup(hass, _entry(options={"second_model": True}))
    state = hass.states.get(PREFIX + "confidence_tomorrow")
    assert state.state == "unknown" and state.attributes["models_apart"] is None

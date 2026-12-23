"""The second weather model: what its answer is read as, how it is mixed
in, and what the coordinator does with it and without it."""
from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.swiss_solar_forecast import second_model
from custom_components.swiss_solar_forecast.diagnostics import async_get_config_entry_diagnostics
from custom_components.swiss_solar_forecast.second_model import SecondModelError

from .conftest import RUN, clear_sky_run
from .test_init import NOW, PREFIX, STORE_KEY, _entry, _full_hour, _setup

LAT, LON = 46.9480, 7.4474  # Bern
SUMMER = datetime(2026, 6, 21, 12, tzinfo=UTC)
WINTER = datetime(2026, 12, 21, 12, tzinfo=UTC)
FETCH_SECOND = "custom_components.swiss_solar_forecast.second_model.async_fetch"


def _answer(**hourly) -> bytes:
    start = int(SUMMER.timestamp())
    return json.dumps({"hourly": {"time": [start, start + 3600], "shortwave_radiation": [500.0, 400], "diffuse_radiation": [100.0, None], **hourly}}).encode()


def _half() -> second_model.Radiation:
    """Half the light MeteoSwiss forecasts, hour by hour."""
    return {end: (value / 2, value / 4) for end, value in clear_sky_run().series["gre000h0"]}


def test_an_answer_is_read() -> None:
    assert second_model.parse(_answer()) == {SUMMER: (500.0, 100.0), SUMMER + timedelta(hours=1): (400.0, None)}
    # an hour without a sound number is left out
    assert second_model.parse(_answer(shortwave_radiation=[None, 400])) == {SUMMER + timedelta(hours=1): (400.0, None)}
    assert second_model.parse(_answer(shortwave_radiation=[9999, -1])) == {SUMMER + timedelta(hours=1): (0.0, None)}


@pytest.mark.parametrize("body", [b"", b"<html>", b"[]", b"{}", _answer(time=["x", 1]), _answer(shortwave_radiation=[1.0]), _answer(shortwave_radiation=[None, "5"])])
def test_an_answer_that_makes_no_sense(body: bytes) -> None:
    with pytest.raises(SecondModelError):
        second_model.parse(body)


def test_the_share_follows_the_season() -> None:
    assert second_model.share(SUMMER, LAT) == 0.25 and second_model.share(WINTER, LAT) == 0.75
    assert 0.3 < second_model.share(datetime(2026, 3, 20, 12, tzinfo=UTC), LAT) < 0.7


def test_two_models_mixed() -> None:
    hours = [WINTER + timedelta(hours=index) for index in range(5)]
    ghi = {hours[0]: 200.0, hours[1]: 200.0, hours[2]: 200.0, hours[3]: None, hours[4]: 0.0}
    dhi = {hours[0]: 80.0, hours[1]: 80.0, hours[4]: 0.0}
    other = {hours[0]: (100.0, 100.0), hours[1]: (40.0, None), hours[3]: (90.0, 90.0), hours[4]: (0.0, None)}
    new_ghi, new_dhi = second_model.mixed(ghi, dhi, other, LAT)
    assert new_ghi == {hours[0]: 125.0, hours[1]: 80.0, hours[2]: 200.0, hours[3]: None, hours[4]: 0.0}
    assert new_dhi == {hours[0]: 95.0, hours[1]: 32.0, hours[4]: 0.0}
    assert ghi[hours[0]] == 200.0  # what came from MeteoSwiss is not touched


async def test_the_request(hass: HomeAssistant, aioclient_mock) -> None:
    session = async_get_clientsession(hass)
    aioclient_mock.get(second_model.URL, content=_answer())
    found, nbytes = await second_model.async_fetch(session, LAT, LON)
    assert len(found) == 2 and nbytes == len(_answer())
    query = aioclient_mock.mock_calls[0][1].query
    assert query["latitude"] == "46.95" and query["longitude"] == "7.45" and query["models"] == "icon_eu"
    for broken in ({"status": 429}, {"exc": aiohttp.ClientError("gone")}, {"exc": TimeoutError()}, {"content": b" " * 300_000}):
        aioclient_mock.clear_requests()
        aioclient_mock.get(second_model.URL, **broken)
        with pytest.raises(SecondModelError):
            await second_model.async_fetch(session, LAT, LON)


async def test_off_unless_asked_for(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer) -> None:
    freezer.move_to(NOW)
    with patch(FETCH_SECOND) as fetch:
        entry = _entry()
        await _setup(hass, entry)
        assert not fetch.called
    state = hass.states.get(PREFIX + "energy_tomorrow")
    assert "Open-Meteo" not in state.attributes["attribution"]
    assert hass.states.get(PREFIX + "energy_today").attributes["second_model"] is None
    assert (await async_get_config_entry_diagnostics(hass, entry))["second_model"]["enabled"] is False


async def test_mixed_into_the_forecast(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer, hass_storage) -> None:
    def tomorrow() -> float:
        return float(hass.states.get(PREFIX + "energy_tomorrow").state)

    freezer.move_to(NOW)
    with patch(FETCH_SECOND, side_effect=SecondModelError("gone")) as fetch:
        entry = _entry(options={"second_model": True})
        await _setup(hass, entry)
        alone = tomorrow()  # no answer: MeteoSwiss alone
        assert hass.states.get(PREFIX + "energy_today").attributes["second_model"] is None
        # asked again after half an hour, and mixed in although there is no new run
        fetch.side_effect, fetch.return_value = None, (_half(), 5000)
        await _full_hour(hass, freezer, NOW + timedelta(minutes=16))
        assert fetch.call_count == 1
        await _full_hour(hass, freezer, NOW + timedelta(minutes=32))
        assert fetch.call_count == 2
        both = tomorrow()
        assert 0.82 * alone < both < 0.92 * alone  # an eighth of the light less
        state = hass.states.get(PREFIX + "energy_today")
        assert state.attributes["second_model"] == second_model.NAME and "Open-Meteo" in state.attributes["attribution"]
        told = await async_get_config_entry_diagnostics(hass, entry)
        assert told["second_model"]["read"] and told["station_correction"]["enabled"]
        # three hours of rest, then no answer: the last one serves
        await _full_hour(hass, freezer, NOW + timedelta(hours=3))
        assert fetch.call_count == 2
        fetch.side_effect = SecondModelError("gone")
        await _full_hour(hass, freezer, NOW + timedelta(hours=4))
        assert fetch.call_count == 3 and tomorrow() == both
    await hass.config_entries.async_unload(entry.entry_id)
    assert hass_storage[STORE_KEY]["data"]["sky_source"] == "icon_eu"


async def test_an_old_answer_is_dropped(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer) -> None:
    freezer.move_to(NOW)
    with patch(FETCH_SECOND, return_value=(_half(), 5000)) as fetch:
        entry = _entry(options={"second_model": True})
        await _setup(hass, entry)
        coordinator = entry.runtime_data
        noon = RUN.replace(hour=12) + timedelta(days=1)
        assert coordinator._radiation()[0][noon] < dict(clear_sky_run().series["gre000h0"])[noon]
        fetch.side_effect = SecondModelError("gone")
        freezer.move_to(NOW + second_model.MAX_AGE + timedelta(minutes=5))
        assert await coordinator._async_read_second_model() is True
        assert coordinator.second_model_read is None and coordinator._radiation()[0][noon] == dict(clear_sky_run().series["gre000h0"])[noon]


async def test_what_one_mix_taught_is_not_carried_to_another(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer, hass_storage) -> None:
    freezer.move_to(NOW)
    taught = {"at": [47.377, 8.542], "sums": {"clear": [900.0, 1000.0, 20.0]}, "log": {}, "done": "", "samples": 20, "last_sample": ""}
    with patch(FETCH_SECOND, return_value=(_half(), 5000)):
        for options, samples in (({}, 20), ({"second_model": True}, 0)):
            hass_storage[STORE_KEY] = {"version": 1, "minor_version": 1, "key": STORE_KEY, "data": {"sky": taught}}
            entry = _entry(options=options)
            await _setup(hass, entry)
            assert entry.runtime_data.sky.samples == samples
            await hass.config_entries.async_remove(entry.entry_id)
            await hass.async_block_till_done()

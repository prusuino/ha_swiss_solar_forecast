"""Which model run is read and when: a run caught while MeteoSwiss was
still uploading it is completed on the next wakes, the catalogue is only a
fallback that may fail in any way, a run is never replaced by an older
one, and no run counts as a forecast beyond its age."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from custom_components.swiss_solar_forecast.const import HOURLY_PARAMS
from custom_components.swiss_solar_forecast.coordinator import _MISSING_RETRIES
from custom_components.swiss_solar_forecast.ogd import OgdError, OgdUnavailable

from .conftest import RUN, WINTER_RUN, clear_sky_run, snow_run
from .test_init import CATALOGUE, FETCH, FIND, NOW, WINTER, _entry, _setup

HOUR = timedelta(hours=1)
DIFFUSE, PRECIPITATION, TEMPERATURE = "ods000h0", "rre150h0", "tre200h0"


class Reads:
    """Stands in for the read of a run: every file but the `unreadable` ones."""

    def __init__(self, *unreadable: str) -> None:
        self.unreadable = set(unreadable)
        self.asked: list[tuple[datetime, tuple[str, ...]]] = []
        self.error: Exception | None = None

    async def read(self, session, run, point, params):
        self.asked.append((run, params))
        if self.error is not None:
            raise self.error
        data = snow_run(run)
        data.series = {p: s for p, s in data.series.items() if p in params and p not in self.unreadable}
        data.missing = [p for p in params if p in self.unreadable]
        data.stats.requests, data.stats.bytes = 10 * len(params), 1000 * len(params)
        if not data.series:
            raise OgdUnavailable("no forecast file could be read")
        return data


async def _wake(hass: HomeAssistant, entry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


# --- a run that was read while it was still being uploaded -------------------------


async def test_what_a_run_lacked_is_read_on_the_next_wake(hass: HomeAssistant, enable_custom_integrations, freezer) -> None:
    freezer.move_to(WINTER)
    reads = Reads(DIFFUSE, PRECIPITATION)
    entry = _entry()
    with patch(FIND, return_value=WINTER_RUN), patch(FETCH, side_effect=reads.read):
        await _setup(hass, entry)
        coordinator = entry.runtime_data
        assert reads.asked == [(WINTER_RUN, HOURLY_PARAMS)]
        assert coordinator.data.missing == [DIFFUSE, PRECIPITATION]
        assert not coordinator.data.diffuse_forecast and not coordinator.data.snow_known
        fetched, requests, last = coordinator.data.fetched, coordinator.data.requests_today, coordinator.data.last_requests

        # one of the two files is out a quarter of an hour later: only the two are asked for
        reads.unreadable = {PRECIPITATION}
        freezer.tick(timedelta(minutes=15))
        await _wake(hass, entry)
        assert reads.asked[-1] == (WINTER_RUN, (DIFFUSE, PRECIPITATION))
        assert coordinator.data.missing == [PRECIPITATION]
        assert coordinator.data.diffuse_forecast and not coordinator.data.snow_known
        assert coordinator.series_runs[DIFFUSE] == WINTER_RUN and PRECIPITATION not in coordinator.series_runs
        # the same run, read at the same time; what the second read cost is counted
        assert coordinator.data.run == WINTER_RUN and coordinator.data.fetched == fetched
        assert coordinator.data.requests_today >= requests + 20
        assert coordinator.data.last_requests == last + 20

        # then the other one
        reads.unreadable = set()
        freezer.tick(timedelta(minutes=15))
        await _wake(hass, entry)
        assert reads.asked[-1] == (WINTER_RUN, (PRECIPITATION,))
        assert coordinator.data.missing == [] and coordinator.data.snow_known
        assert coordinator.series_runs == {param: WINTER_RUN for param in HOURLY_PARAMS}

        # a complete run is left alone
        await _wake(hass, entry)
        assert len(reads.asked) == 3


async def test_a_file_that_never_comes_is_asked_for_a_few_times_only(hass: HomeAssistant, enable_custom_integrations, freezer) -> None:
    freezer.move_to(WINTER)
    reads = Reads(DIFFUSE)
    entry = _entry()
    with patch(FIND, return_value=WINTER_RUN) as find, patch(FETCH, side_effect=reads.read):
        await _setup(hass, entry)
        coordinator = entry.runtime_data
        for _ in range(_MISSING_RETRIES + 3):
            await _wake(hass, entry)
            assert coordinator.last_update_success and coordinator.data.missing == [DIFFUSE]
        assert reads.asked == [(WINTER_RUN, HOURLY_PARAMS)] + [(WINTER_RUN, (DIFFUSE,))] * _MISSING_RETRIES

        # the next run asks for the file with the others as always, but a file
        # that was given up is not run after again
        find.return_value = WINTER_RUN + HOUR
        freezer.move_to(WINTER + HOUR)
        await _wake(hass, entry)
        assert reads.asked[-1][0] == WINTER_RUN + HOUR and DIFFUSE in reads.asked[-1][1]
        count = len(reads.asked)
        await _wake(hass, entry)
        assert len(reads.asked) == count and coordinator.data.missing == [DIFFUSE]

        # once it could be read, a later gap is followed up again
        reads.unreadable = set()
        find.return_value = WINTER_RUN + 2 * HOUR
        freezer.move_to(WINTER + 2 * HOUR)
        await _wake(hass, entry)
        assert coordinator.data.missing == []
        reads.unreadable = {DIFFUSE}
        find.return_value = WINTER_RUN + 3 * HOUR
        freezer.move_to(WINTER + 3 * HOUR)
        await _wake(hass, entry)
        count = len(reads.asked)
        await _wake(hass, entry)
        assert reads.asked[count:] == [(WINTER_RUN + 3 * HOUR, (DIFFUSE,))]


@pytest.mark.parametrize("error", [OgdUnavailable("HTTP 503"), OgdError("point not in file")])
async def test_a_failed_second_read_keeps_what_there_is(hass: HomeAssistant, enable_custom_integrations, freezer, error) -> None:
    freezer.move_to(WINTER)
    reads = Reads(DIFFUSE)
    entry = _entry()
    with patch(FIND, return_value=WINTER_RUN), patch(FETCH, side_effect=reads.read):
        await _setup(hass, entry)
        coordinator = entry.runtime_data
        hours = len(coordinator.data.plant.hours)
        reads.error = error
        await _wake(hass, entry)
        assert coordinator.last_update_success
        assert coordinator.data.run == WINTER_RUN and coordinator.data.missing == [DIFFUSE] and len(coordinator.data.plant.hours) == hours


async def test_a_kept_series_that_serves_is_not_asked_for_again(hass: HomeAssistant, enable_custom_integrations, freezer) -> None:
    """The temperature file costs many times the others: while the series
    of an earlier run serves, a file that could not be read is not missing."""
    freezer.move_to(WINTER)
    reads = Reads()
    entry = _entry()
    with patch(FIND, return_value=WINTER_RUN) as find, patch(FETCH, side_effect=reads.read):
        await _setup(hass, entry)
        reads.unreadable = {TEMPERATURE}
        find.return_value = WINTER_RUN + 7 * HOUR  # the temperature is due again, and cannot be read
        freezer.move_to(WINTER + 7 * HOUR)
        await _wake(hass, entry)
        assert TEMPERATURE in reads.asked[-1][1] and entry.runtime_data.data.missing == []
        count = len(reads.asked)
        await _wake(hass, entry)
        assert len(reads.asked) == count


# --- the catalogue as a fallback, and the age of a run -----------------------------


async def test_the_catalogue_cannot_keep_an_old_run_alive(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer) -> None:
    freezer.move_to(NOW)
    entry = _entry()
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    with patch(FIND, return_value=None), patch(CATALOGUE, return_value=RUN), patch(FETCH) as fetch:
        # no newer run: the one there is serves for as long as a forecast counts as one
        freezer.move_to(RUN + timedelta(hours=11, minutes=45))
        await _wake(hass, entry)
        assert coordinator.last_update_success and coordinator.data.run == RUN
        # and not a minute longer, whatever the catalogue names
        freezer.move_to(RUN + timedelta(hours=12, minutes=15))
        await _wake(hass, entry)
        assert not coordinator.last_update_success
        assert coordinator.last_exception.translation_key == "no_forecast_run"
        fetch.assert_not_called()


@pytest.mark.parametrize("from_catalogue", [False, True])
async def test_an_older_run_never_replaces_a_newer_one(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer, from_catalogue: bool) -> None:
    freezer.move_to(NOW)
    entry = _entry()
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    older = RUN - 2 * HOUR
    found = patch(FIND, return_value=None if from_catalogue else older)
    with found, patch(CATALOGUE, return_value=older), patch(FETCH, return_value=clear_sky_run(older)) as fetch:
        await _wake(hass, entry)
        assert coordinator.last_update_success and coordinator.data.run == RUN
        fetch.assert_not_called()


@pytest.mark.parametrize("error", [OgdError("STAC answer is not what was expected"), OgdUnavailable("HTTP 502")])
async def test_a_catalogue_that_fails_means_no_run(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer, error) -> None:
    freezer.move_to(NOW)
    entry = _entry()
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    with patch(FIND, return_value=None), patch(CATALOGUE, side_effect=error):
        await _wake(hass, entry)
        assert coordinator.last_update_success and coordinator.data.run == RUN
        freezer.move_to(RUN + timedelta(hours=13))
        await _wake(hass, entry)
        assert not coordinator.last_update_success
        assert coordinator.last_exception.translation_key == "no_forecast_run"


async def test_a_run_too_old_to_be_a_forecast_is_not_read(hass: HomeAssistant, enable_custom_integrations, freezer) -> None:
    freezer.move_to(RUN + timedelta(hours=30))
    entry = _entry()
    entry.add_to_hass(hass)
    with patch(FIND, return_value=None), patch(CATALOGUE, return_value=RUN), patch(FETCH, return_value=clear_sky_run()) as fetch:
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY
    fetch.assert_not_called()


async def test_a_newer_run_from_the_catalogue_is_read(hass: HomeAssistant, enable_custom_integrations, fake_forecast, freezer) -> None:
    freezer.move_to(NOW)
    entry = _entry()
    await _setup(hass, entry)
    newer = RUN + 3 * HOUR
    with patch(FIND, return_value=None), patch(CATALOGUE, return_value=newer), patch(FETCH, return_value=clear_sky_run(newer)) as fetch:
        await _wake(hass, entry)
    assert entry.runtime_data.data.run == newer and fetch.call_count == 1

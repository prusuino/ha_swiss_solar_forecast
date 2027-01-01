"""What the sensors owe the clock: the day turns at local midnight, not at
the next five-minute tick, and the day's traffic counters say since when
they count."""
from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .conftest import clear_sky_run
from .test_init import FETCH, FIND, PREFIX, _entry, _setup

EVENING_RUN = datetime(2026, 6, 21, 20, 0, tzinfo=UTC)


def _days(state) -> set[date]:
    return {datetime.fromisoformat(point["start"]).date() for point in state.attributes["forecast"]}


async def test_the_day_turns_at_local_midnight(hass: HomeAssistant, enable_custom_integrations, freezer) -> None:
    await hass.config.async_set_time_zone("Europe/Zurich")
    freezer.move_to(datetime(2026, 6, 21, 21, 58, tzinfo=UTC))  # 23:58 in Zurich
    entry = _entry()
    with patch(FIND, return_value=EVENING_RUN), patch(FETCH, return_value=clear_sky_run(EVENING_RUN)):
        await _setup(hass, entry)
        today, tomorrow = hass.states.get(PREFIX + "energy_today"), hass.states.get(PREFIX + "energy_tomorrow")
        assert _days(today) == {date(2026, 6, 21)} and _days(tomorrow) == {date(2026, 6, 22)}
        assert len(today.attributes["forecast"]) == 22  # the run's data start at 02:00 local time

        # two seconds into the new day: long before the next tick (00:03) and the next wake (00:13)
        freezer.move_to(datetime(2026, 6, 21, 22, 0, 2, tzinfo=UTC))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        today, tomorrow = hass.states.get(PREFIX + "energy_today"), hass.states.get(PREFIX + "energy_tomorrow")
        assert _days(today) == {date(2026, 6, 22)} and _days(tomorrow) == {date(2026, 6, 23)}
        assert len(today.attributes["forecast"]) == 24
        assert set(today.attributes["forecast"][0]) == {"start", "end", "value"}
        assert today.attributes["forecast"][0]["start"] == "2026-06-22T00:00:00+02:00"
        assert hass.states.get(PREFIX + "energy_remaining_today").state == today.state


async def test_the_traffic_counters_say_since_when_they_count(hass: HomeAssistant, enable_custom_integrations, freezer) -> None:
    await hass.config.async_set_time_zone("Europe/Zurich")
    freezer.move_to(datetime(2026, 6, 21, 21, 58, tzinfo=UTC))
    entry = _entry()
    registry = er.async_get(hass)
    for key in ("requests_today", "bytes_today"):  # disabled by default: enabled before the setup
        registry.async_get_or_create("sensor", "swiss_solar_forecast", f"{entry.entry_id}_{key}", suggested_object_id=f"swiss_solar_forecast_1234_{key}", disabled_by=None)
    data = clear_sky_run(EVENING_RUN)
    data.stats.requests, data.stats.bytes = 30, 50_000
    with patch(FIND, return_value=EVENING_RUN), patch(FETCH, return_value=data):
        await _setup(hass, entry)
        for key in ("requests_today", "bytes_today"):
            state = hass.states.get(PREFIX + key)
            assert state.attributes["state_class"] == "total"
            assert state.attributes["last_reset"] == "2026-06-21T00:00:00+02:00"
        assert int(hass.states.get(PREFIX + "bytes_today").state) >= 50_000
        before = int(hass.states.get(PREFIX + "requests_today").state)

        # the first wake of the new day starts the count again, and says so
        freezer.move_to(datetime(2026, 6, 21, 22, 13, tzinfo=UTC))
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
        for key in ("requests_today", "bytes_today"):
            assert hass.states.get(PREFIX + key).attributes["last_reset"] == "2026-06-22T00:00:00+02:00"
        assert int(hass.states.get(PREFIX + "requests_today").state) < before
        assert dt_util.start_of_local_day() == entry.runtime_data.data.traffic_day
        # the other sensors carry no such attribute
        assert "last_reset" not in hass.states.get(PREFIX + "energy_today").attributes

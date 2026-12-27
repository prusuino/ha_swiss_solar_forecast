"""The tool for a voice assistant with a language model: the yield of the next
days and the best hours, for the plants of which a sensor is exposed.
Everything goes through Home Assistant's Assist API, where a conversation
agent finds the tools."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from freezegun import freeze_time
from homeassistant.components.homeassistant.exposed_entities import async_expose_entity
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import llm
from homeassistant.setup import async_setup_component

from custom_components.swiss_solar_forecast.const import DOMAIN
from custom_components.swiss_solar_forecast.coordinator import Series

from .test_init import _entry, _setup

TOOL = f"{DOMAIN}__get_solar_forecast"
NOON = datetime(2026, 6, 21, 10, 15, tzinfo=UTC)  # 12:15 in Zurich


@pytest.fixture
async def entry(hass: HomeAssistant, enable_custom_integrations, fake_forecast):
    await hass.config.async_set_time_zone("Europe/Zurich")
    for component in ("homeassistant", "llm"):
        assert await async_setup_component(hass, component, {})
    with freeze_time(NOON):
        plant = _entry()
        await _setup(hass, plant)
        _expose(hass, plant, True)
        yield plant


def _expose(hass: HomeAssistant, entry, exposed: bool) -> None:
    for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        async_expose_entity(hass, "conversation", entity.entity_id, exposed)


async def _instance(hass: HomeAssistant, assistant: str | None = "conversation") -> llm.APIInstance:
    context = llm.LLMContext(platform="test", context=Context(), language="de", assistant=assistant, device_id=None)
    return await llm.async_get_api(hass, llm.LLM_API_ASSIST, context)


async def _call(hass: HomeAssistant, **args) -> llm.ToolResult:
    instance = await _instance(hass)
    chosen = next(tool for tool in instance.tools if tool.name == TOOL)
    return await chosen.async_call(hass, llm.ToolInput(TOOL, args), instance.llm_context)


async def test_only_for_a_plant_that_is_exposed(hass: HomeAssistant, entry) -> None:
    tools = [tool for tool in (await _instance(hass)).tools if tool.name.startswith(DOMAIN)]
    assert [tool.name for tool in tools] == [TOOL] and tools[0].annotations.read_only
    assert "swiss_solar_forecast tool" in (await _instance(hass)).api_prompt
    assert not [tool for tool in (await _instance(hass, assistant=None)).tools if tool.name.startswith(DOMAIN)]
    _expose(hass, entry, False)
    assert not [tool for tool in (await _instance(hass)).tools if tool.name.startswith(DOMAIN)]


async def test_the_days_and_their_best_hours(hass: HomeAssistant, entry) -> None:
    result = await _call(hass)
    assert not result.error
    [plant] = result.data["plants"]
    assert (plant["plant"], plant["kwp"]) == ("Our roof", 15.0)
    today, tomorrow = plant["today"], plant["tomorrow"]
    assert (today["date"], today["weekday"]) == ("2026-06-21", "Sunday")
    state = hass.states.get("sensor.swiss_solar_forecast_1234_energy_today")
    assert today["energy_kwh"] == round(float(state.state), 1)
    assert 0 < today["still_to_come_kwh"] < today["energy_kwh"]
    # of today only what is still to come: the running hour at the earliest
    assert today["best_hours"]["from"] >= "12:00"
    assert "still_to_come_kwh" not in tomorrow and "likely_between_kwh" not in tomorrow
    start, end = (datetime.strptime(tomorrow["best_hours"][key], "%H:%M") for key in ("from", "to"))
    assert end - start == timedelta(hours=3)
    assert 0 < tomorrow["best_hours"]["energy_kwh"] < tomorrow["energy_kwh"]
    assert "mean_kw_by_hour" not in tomorrow


async def test_one_day_by_the_hour_and_another_length(hass: HomeAssistant, entry) -> None:
    [plant] = (await _call(hass, day="tomorrow", hours=1, by_hour=True)).data["plants"]
    assert "today" not in plant
    hours = plant["tomorrow"]["mean_kw_by_hour"]
    assert max(hours.values()) == plant["tomorrow"]["peak"]["kw"] and "00:00" not in hours
    assert plant["tomorrow"]["best_hours"]["from"] == plant["tomorrow"]["peak"]["hour"]


async def test_the_likely_range_and_several_plants(hass: HomeAssistant, entry) -> None:
    class Accuracy:
        def spread(self, _today):
            return 0.5, 1.5, 20

    with patch.object(entry.runtime_data, "accuracy", Accuracy()):
        [plant] = (await _call(hass, day="tomorrow", plant="our ROOF")).data["plants"]
    low, high = plant["tomorrow"]["likely_between_kwh"]
    assert low < plant["tomorrow"]["energy_kwh"] < high
    result = await _call(hass, plant="Barn")
    assert result.error and "No such" in result.data["error"]
    with patch("custom_components.swiss_solar_forecast.llm._plants", return_value=[entry, entry]):
        assert "The user's plants: Our roof; Our roof." in (await _instance(hass)).api_prompt


async def test_without_a_forecast(hass: HomeAssistant, entry, monkeypatch) -> None:
    monkeypatch.setattr(entry.runtime_data.data, "plant", Series())
    result = await _call(hass, day="tomorrow")
    assert result.error and "no forecast" in result.data["error"]

"""Questions about the solar yield for a voice assistant that uses a language model.

Home Assistant (2026.10 and newer) asks this platform for its tools when a
conversation agent with access to Assist handles a request. The model can
then answer "when does the sun shine most on the roof tomorrow?" or "should I
run the washing machine today or tomorrow?". The tool only reads what the
coordinator holds; nothing is requested.

It is there only for a plant of which a sensor is exposed to the assistant.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, override

import probatio

from homeassistant.components.homeassistant import async_should_expose
from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from homeassistant.util import dt as dt_util

from . import SolarForecastConfigEntry
from .const import DOMAIN
from .coordinator import Series, SolarForecastCoordinator

DAYS = ("today", "tomorrow", "day_after_tomorrow")
DEFAULT_HOURS = 3

PROMPT = (
    "For questions about the yield of the user's solar plant, or when to run something on solar power, use the "
    "swiss_solar_forecast tool. It is a forecast; round the figures, and give times of day, not only energy."
)


@callback
def _plants(hass: HomeAssistant, assistant: str | None) -> list[SolarForecastConfigEntry]:
    """The plants of which the assistant may see a sensor."""
    if assistant is None:
        return []
    registry = er.async_get(hass)
    entries: list[SolarForecastConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    return [
        entry
        for entry in entries
        if any(
            entity.domain == "sensor" and async_should_expose(hass, assistant, entity.entity_id)
            for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
        )
    ]


def _kwh(wh: float) -> float:
    return round(wh / 1000, 1)


def _clock(when: datetime) -> str:
    return dt_util.as_local(when).strftime("%H:%M")


def _from_now(series: Series, now: datetime) -> Series:
    """The hours that are not over yet."""
    return Series(hours=[hour for hour in series.hours if hour.start + timedelta(hours=1) > now])


def _day(coordinator: SolarForecastCoordinator, day: date, length: int, hourly: bool) -> dict[str, Any] | None:
    """What an answer needs of a day; None where the run does not reach it."""
    plant = coordinator.data.plant
    energy = plant.day_energy_wh(day)
    if energy is None:
        return None
    now = dt_util.utcnow()
    today = dt_util.now().date()
    record: dict[str, Any] = {"date": day.isoformat(), "weekday": day.strftime("%A"), "energy_kwh": _kwh(energy)}
    ahead = plant
    if day == today:
        remaining = plant.remaining_today_wh(now)
        if remaining is not None:
            record["still_to_come_kwh"] = _kwh(remaining)
        ahead = _from_now(plant, now)
    elif coordinator.accuracy is not None and (spread := coordinator.accuracy.spread(today)) is not None:
        record["likely_between_kwh"] = [_kwh(energy * spread[0]), _kwh(energy * spread[1])]
    if (typical := coordinator.typical_day_wh(day)) is not None and typical > 0:
        record["percent_of_a_typical_day"] = round(energy / typical * 100)
    if (peak := plant.peak(day)) is not None and peak.power_kw > 0:
        record["peak"] = {"hour": _clock(peak.start), "kw": round(peak.power_kw, 1)}
    if (best := ahead.best_window(day, length)) is not None:
        record["best_hours"] = {
            "from": _clock(best[0]),
            "to": _clock(best[0] + timedelta(hours=length)),
            "energy_kwh": _kwh(best[1]),
        }
    if hourly:
        record["mean_kw_by_hour"] = {
            _clock(hour.start): round(hour.power_kw, 1)
            for hour in ahead.hours
            if dt_util.as_local(hour.start).date() == day and hour.power_kw >= 0.05
        }
    return record


class SolarForecastTool(Tool):
    """The yield of the next days, and the best hours."""

    name = f"{DOMAIN}__get_solar_forecast"
    title = "Get the solar forecast"
    description = (
        "Get the forecast yield of the user's own solar plant for today, tomorrow and the day after: energy, peak, "
        "and the stretch of hours with the most sun, for example to run the washing machine or charge the car. "
        "Of today only the hours still to come are offered as the best ones."
    )
    annotations = ToolAnnotations(read_only=True, destructive=False, idempotent=True, open_world=False)
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional("day", description="Leave out for all three days"): probatio.In(list(DAYS)),
            probatio.Optional(
                "hours", default=DEFAULT_HOURS, description="Length of the best stretch of hours"
            ): probatio.All(probatio.Coerce(int), probatio.Range(min=1, max=8)),
            probatio.Optional("by_hour", default=False, description="Also the mean power of every hour"): bool,
            probatio.Optional("plant", description="Name of the plant, if there are several"): str,
        }
    )

    @override
    async def async_call(self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext) -> ToolResult:
        """Read the forecast."""
        args = self.parameters(tool_input.tool_args)
        plants = _plants(hass, llm_context.assistant)
        if wanted := (args.get("plant") or "").strip().casefold():
            plants = [entry for entry in plants if entry.title.casefold() == wanted]
        if not plants:
            return ToolResult(data={"error": "No such solar plant is known here"}, error=True)
        today = dt_util.now().date()
        chosen = [args["day"]] if args.get("day") else list(DAYS)
        found: list[Any] = []
        for entry in plants:
            coordinator = entry.runtime_data
            days = {
                name: record
                for name in chosen
                if (record := _day(coordinator, today + timedelta(days=DAYS.index(name)), args["hours"], args["by_hour"]))
            }
            if days:
                found.append({"plant": entry.title, "kwp": round(coordinator.total_kwp, 1), **days})
        if not found:
            return ToolResult(data={"error": "There is no forecast for that day right now"}, error=True)
        return ToolResult(data={"plants": found, "source": "MeteoSwiss"})


@callback
def async_get_tools(hass: HomeAssistant, llm_context: LLMContext, api_id: str) -> LLMTools | None:
    """The forecast tool, for Assist."""
    if api_id != LLM_API_ASSIST:
        return None
    plants = _plants(hass, llm_context.assistant)
    if not plants:
        return None
    prompt = PROMPT
    if len(plants) > 1:
        prompt += f" The user's plants: {'; '.join(entry.title for entry in plants)}."
    return LLMTools(tools=[SolarForecastTool()], prompt=prompt)

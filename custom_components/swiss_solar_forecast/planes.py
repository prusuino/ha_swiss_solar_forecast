"""The identity of a plane. Every plane of a plant carries an id of its own
in the entry, given once and kept through Configure and Reconfigure: the
plane's sensors and what is kept per plane hang on that id, not on the
plane's place in the list, so removing one plane leaves the others what
they were. Up to 1.4.0 the sensors were numbered by position
(`plane1_…`); such sensors move to the id of the plane that stands at
that position, with their entity ids, names, history and statistics."""
from __future__ import annotations

import re
from typing import Any
from uuid import uuid4

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import CONF_PLANE_ID, CONF_PLANES, DOMAIN

_ID = re.compile(r"[0-9a-f]{8}")
# what follows the entry id in the unique id of a sensor numbered by position
_BY_POSITION = re.compile(r"plane(\d+)_(.+)")


def plane_prefix(plane_id: str) -> str:
    """What stands before the key in the unique id of a plane's sensor."""
    return f"plane_{plane_id}_"


def with_plane_ids(planes: list[Any]) -> tuple[list[Any], bool]:
    """The planes, each with an id of its own, and whether one was given.
    A plane keeps the id it has; a plane without one, or with the id of a
    plane before it in the list, gets a new one."""
    taken = {raw[CONF_PLANE_ID] for raw in planes if isinstance(raw, dict) and _valid(raw.get(CONF_PLANE_ID))}
    seen: set[str] = set()
    out: list[Any] = []
    changed = False
    for raw in planes:
        if isinstance(raw, dict):
            stored = raw.get(CONF_PLANE_ID)
            if isinstance(stored, str) and _valid(stored) and stored not in seen:
                plane_id = stored
            else:
                plane_id = uuid4().hex[:8]
                while plane_id in taken:
                    plane_id = uuid4().hex[:8]
                taken.add(plane_id)
                raw = {**raw, CONF_PLANE_ID: plane_id}
                changed = True
            seen.add(plane_id)
        out.append(raw)
    return out, changed


def _valid(plane_id: Any) -> bool:
    return isinstance(plane_id, str) and _ID.fullmatch(plane_id) is not None


@callback
def async_migrate_plane_ids(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Give every plane of the entry its id, and move the sensors that are
    still numbered by position to the plane at that position. Runs before
    every setup and before a Reconfigure; once done it finds nothing to do."""
    in_options = bool(entry.options.get(CONF_PLANES))
    source = entry.options if in_options else entry.data
    planes, changed = with_plane_ids(list(source.get(CONF_PLANES) or []))
    if changed:
        # before the update listener is there: this change reloads nothing
        if in_options:
            hass.config_entries.async_update_entry(entry, options={**entry.options, CONF_PLANES: planes})
        else:
            hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_PLANES: planes})
    registry = er.async_get(hass)
    start = f"{entry.entry_id}_"
    for known in er.async_entries_for_config_entry(registry, entry.entry_id):
        if known.domain != "sensor" or known.platform != DOMAIN or not known.unique_id.startswith(start):
            continue
        match = _BY_POSITION.fullmatch(known.unique_id[len(start) :])
        if match is None:
            continue
        position = int(match[1]) - 1
        if not 0 <= position < len(planes) or not isinstance(planes[position], dict):
            continue  # no plane stands there: the setup removes what is left over
        unique_id = f"{start}{plane_prefix(planes[position][CONF_PLANE_ID])}{match[2]}"
        if registry.async_get_entity_id("sensor", DOMAIN, unique_id) is None:
            registry.async_update_entity(known.entity_id, new_unique_id=unique_id)

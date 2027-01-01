"""Every plane has an id of its own: its sensors hang on that id and not
on the plane's place in the list. Sensors numbered by position (up to
1.4.0) move to the plane at that position and keep their entity ids,
names and history; after that, removing, adding or reordering planes
leaves the sensors of the other planes alone."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest
from freezegun import freeze_time
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.swiss_solar_forecast.const import DOMAIN
from custom_components.swiss_solar_forecast.planes import async_migrate_plane_ids, with_plane_ids
from custom_components.swiss_solar_forecast.snow import rearranged

from .test_init import ENTRY_DATA, PLANES, PREFIX, _change_planes, _entry, _setup

WEST = {**PLANES[1], "label": "West", "azimuth": 270.0}
THREE = [*PLANES, WEST]
AZIMUTH = {"South": 180.0, "East": 90.0, "West": 270.0, "North": 0.0}
OLD_KEYS = ("energy_today", "energy_tomorrow", "power_now", "peak_power_today")
FROZEN = freeze_time(datetime(2026, 6, 21, 10, 15, tzinfo=UTC))


def _old_rows(hass: HomeAssistant, entry: MockConfigEntry, count: int) -> None:
    """The registry as 1.4.0 left it: the planes' sensors numbered by position."""
    registry = er.async_get(hass)
    for number in range(1, count + 1):
        for key in OLD_KEYS:
            registry.async_get_or_create(
                "sensor", DOMAIN, f"{entry.entry_id}_plane{number}_{key}", config_entry=entry, suggested_object_id=f"{DOMAIN}_{entry.entry_id[-4:]}_plane{number}_{key}"
            )


def _rows(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    """entity id -> unique id of what the entry has in the registry."""
    registry = er.async_get(hass)
    return {known.entity_id: known.unique_id for known in er.async_entries_for_config_entry(registry, entry.entry_id)}


def _plane_rows(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, str]:
    return {entity_id: unique_id for entity_id, unique_id in _rows(hass, entry).items() if "_plane" in unique_id}


def _planes(entry: MockConfigEntry) -> list[dict]:
    return list(entry.options.get("planes") or entry.data["planes"])


def _ids(entry: MockConfigEntry) -> list[str]:
    return [plane["plane_id"] for plane in _planes(entry)]


def _azimuth(hass: HomeAssistant, number: int) -> float:
    """Which plane the sensors with this number in their entity id stand for."""
    return hass.states.get(f"{PREFIX}plane{number}_energy_today").attributes["azimuth"]


def test_ids_are_given_once_and_differ() -> None:
    twin = dict(PLANES[0])  # the same roof, the same figures
    planes, changed = with_plane_ids([PLANES[0], twin, PLANES[1]])
    ids = [plane["plane_id"] for plane in planes]
    assert changed and len(set(ids)) == 3
    assert "plane_id" not in PLANES[0]  # the list handed in is left as it was
    again, changed = with_plane_ids(planes)
    assert not changed and again == planes
    # a plane that carries the id of one before it gets its own, the first keeps its
    copied, changed = with_plane_ids([planes[0], dict(planes[0])])
    assert changed and copied[0]["plane_id"] == ids[0] and copied[1]["plane_id"] not in ids
    # a new plane among the kept ones does not disturb them
    grown, changed = with_plane_ids([planes[2], {"label": "Carport"}, planes[0]])
    assert changed and [grown[0]["plane_id"], grown[2]["plane_id"]] == [ids[2], ids[0]] and grown[1]["plane_id"] not in ids


@FROZEN
@pytest.mark.parametrize("count", [1, 2, 3])
async def test_sensors_numbered_by_position_move_to_their_plane(hass: HomeAssistant, enable_custom_integrations, fake_forecast, count: int) -> None:
    """An installation of 1.4.0: after the update every sensor is the same
    registry row, with its entity id and the name the user gave it."""
    entry = _entry(THREE[:count])
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    plant = registry.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_energy_today", config_entry=entry, suggested_object_id="my_solar_today")
    registry.async_update_entity(plant.entity_id, name="Solar today")
    # a plant with one plane has no sensors per plane
    _old_rows(hass, entry, count if count > 1 else 0)
    renamed = None
    if count > 1:
        last = f"{PREFIX}plane{count}_energy_today"
        renamed = registry.async_update_entity(last, name="Garage today", new_entity_id="sensor.garage_today")
    before = {known.id: (known.entity_id, known.name) for known in er.async_entries_for_config_entry(registry, entry.entry_id)}

    await _setup(hass, entry)
    ids = _ids(entry)
    assert len(set(ids)) == count
    after = {known.id: (known.entity_id, known.name) for known in er.async_entries_for_config_entry(registry, entry.entry_id)}
    assert before.items() <= after.items()  # every row as it was
    assert registry.async_get(plant.entity_id).unique_id == f"{entry.entry_id}_energy_today"
    plane_rows = _plane_rows(hass, entry)
    assert not any(entity_id.endswith("_2") for entity_id in _rows(hass, entry))
    if count == 1:
        assert plane_rows == {}
        return
    for number in range(1, count + 1):
        entity_id = "sensor.garage_today" if number == count else f"{PREFIX}plane{number}_energy_today"
        assert plane_rows[entity_id] == f"{entry.entry_id}_plane_{ids[number - 1]}_energy_today"
        assert hass.states.get(entity_id).attributes["azimuth"] == AZIMUTH[THREE[number - 1]["label"]]
    assert registry.async_get("sensor.garage_today").id == renamed.id
    assert registry.async_get("sensor.garage_today").name == "Garage today"
    assert not any(unique_id.startswith(f"{entry.entry_id}_plane{n}_") for unique_id in plane_rows.values() for n in (1, 2, 3))


@FROZEN
async def test_the_move_happens_once(hass: HomeAssistant, enable_custom_integrations, fake_forecast) -> None:
    entry = _entry(THREE)
    entry.add_to_hass(hass)
    _old_rows(hass, entry, 3)
    await _setup(hass, entry)
    planes, rows = _planes(entry), _rows(hass, entry)
    assert len(_plane_rows(hass, entry)) == 6 + 4 + 4  # the roof of the cadastre has its yardstick too

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (_planes(entry), _rows(hass, entry)) == (planes, rows)
    async_migrate_plane_ids(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert (_planes(entry), _rows(hass, entry)) == (planes, rows)


@FROZEN
async def test_planes_kept_in_the_options_get_their_ids_there(hass: HomeAssistant, enable_custom_integrations, fake_forecast) -> None:
    """Configure wrote the planes to the options: that list is the one in use."""
    changed = [{**PLANES[0], "damping": 0.9}, PLANES[1]]
    entry = _entry(options={"planes": changed})
    entry.add_to_hass(hass)
    _old_rows(hass, entry, 2)
    await _setup(hass, entry)
    ids = [plane["plane_id"] for plane in entry.options["planes"]]
    assert len(set(ids)) == 2 and entry.data["planes"] == PLANES
    assert _rows(hass, entry)[f"{PREFIX}plane2_power_now"] == f"{entry.entry_id}_plane_{ids[1]}_power_now"


@FROZEN
async def test_another_entry_is_left_alone(hass: HomeAssistant, enable_custom_integrations, fake_forecast) -> None:
    entry = _entry(THREE)
    entry.add_to_hass(hass)
    _old_rows(hass, entry, 3)
    other = MockConfigEntry(domain=DOMAIN, unique_id="46.9480,7.4474", title="Barn", data={**ENTRY_DATA, "name": "Barn", "planes": THREE}, entry_id="barn5678")
    other.add_to_hass(hass)
    _old_rows(hass, other, 3)
    before = _rows(hass, other)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    # Home Assistant sets the other entry up with the first: each moves its own sensors to its own planes
    own, their_ids = _ids(entry), _ids(other)
    assert len(set(own) | set(their_ids)) == 6
    theirs = _rows(hass, other)
    assert before.keys() <= theirs.keys()  # every sensor it had, under its entity id
    assert all(unique_id.startswith("barn5678_") for unique_id in theirs.values())
    for number in (1, 2, 3):
        assert theirs[f"sensor.{DOMAIN}_5678_plane{number}_power_now"] == f"barn5678_plane_{their_ids[number - 1]}_power_now"
        assert _rows(hass, entry)[f"{PREFIX}plane{number}_power_now"] == f"{entry.entry_id}_plane_{own[number - 1]}_power_now"


async def test_the_move_touches_only_its_entry(hass: HomeAssistant) -> None:
    """The same without a setup: the rows of an entry that is not asked stay numbered by position."""
    entry = _entry(THREE)
    entry.add_to_hass(hass)
    _old_rows(hass, entry, 3)
    other = MockConfigEntry(domain=DOMAIN, unique_id="46.9480,7.4474", title="Barn", data={**ENTRY_DATA, "name": "Barn", "planes": THREE}, entry_id="barn5678")
    other.add_to_hass(hass)
    _old_rows(hass, other, 3)
    before = _rows(hass, other)

    async_migrate_plane_ids(hass, entry)
    assert _rows(hass, other) == before and other.data["planes"] == THREE
    ids = _ids(entry)
    assert _rows(hass, entry) == {
        f"{PREFIX}plane{number}_{key}": f"{entry.entry_id}_plane_{ids[number - 1]}_{key}" for number in (1, 2, 3) for key in OLD_KEYS
    }
    # a row numbered past the planes there are is no plane's: it stays for the setup to remove
    registry = er.async_get(hass)
    registry.async_get_or_create("sensor", DOMAIN, f"{entry.entry_id}_plane4_power_now", config_entry=entry)
    async_migrate_plane_ids(hass, entry)
    assert f"{entry.entry_id}_plane4_power_now" in _rows(hass, entry).values()


@FROZEN
@pytest.mark.parametrize("removed", [0, 1, 2])
async def test_removing_a_plane_removes_its_sensors_only(hass: HomeAssistant, enable_custom_integrations, fake_forecast, removed: int) -> None:
    """The first, the middle or the last of three planes goes: its sensors
    go with it, the other two planes keep theirs, entity ids included."""
    entry = _entry(THREE)
    entry.add_to_hass(hass)
    _old_rows(hass, entry, 3)
    await _setup(hass, entry)
    planes, before = _planes(entry), _plane_rows(hass, entry)
    gone = f"_plane_{planes[removed]['plane_id']}_"

    await _change_planes(hass, entry, [plane for place, plane in enumerate(planes) if place != removed])
    after = _plane_rows(hass, entry)
    assert after == {entity_id: unique_id for entity_id, unique_id in before.items() if gone not in unique_id}
    assert len(before) - len(after) == (6 if removed == 0 else 4)
    for number in (1, 2, 3):
        state = hass.states.get(f"{PREFIX}plane{number}_energy_today")
        if number == removed + 1:
            assert state is None
        else:  # the sensor still stands for the plane it stood for
            assert state.attributes["azimuth"] == AZIMUTH[THREE[number - 1]["label"]]
            assert float(state.state) > 0


@FROZEN
async def test_a_plane_added_gets_new_sensors(hass: HomeAssistant, enable_custom_integrations, fake_forecast) -> None:
    entry = _entry()
    await _setup(hass, entry)
    before = _plane_rows(hass, entry)

    await _change_planes(hass, entry, with_plane_ids([*_planes(entry), WEST])[0])
    after = _plane_rows(hass, entry)
    assert before.items() <= after.items()
    assert {entity_id.removeprefix(PREFIX) for entity_id in set(after) - set(before)} == {f"plane3_{key}" for key in OLD_KEYS}
    assert (_azimuth(hass, 1), _azimuth(hass, 2), _azimuth(hass, 3)) == (180.0, 90.0, 270.0)


@FROZEN
async def test_a_plane_added_after_the_first_was_removed(hass: HomeAssistant, enable_custom_integrations, fake_forecast) -> None:
    """East and West stay plane 2 and 3 in their entity ids; the new plane
    is the third of the list and takes the next free number, not the
    number of a plane that is there."""
    entry = _entry(THREE)
    await _setup(hass, entry)
    planes = _planes(entry)
    north = {**PLANES[1], "label": "North", "azimuth": 0.0}

    await _change_planes(hass, entry, with_plane_ids([planes[1], planes[2], north])[0])
    kept = _plane_rows(hass, entry)
    assert (_azimuth(hass, 2), _azimuth(hass, 3), _azimuth(hass, 4)) == (90.0, 270.0, 0.0)
    assert hass.states.get(f"{PREFIX}plane1_energy_today") is None
    assert not any(entity_id.endswith("_2") for entity_id in kept)
    # the plant's sum names the planes by their labels
    assert set(hass.states.get(f"{PREFIX}energy_today").attributes["planes"]) == {"East", "West", "North"}
    # East becomes a roof of the cadastre: the sensor it gains sits beside its others
    roof = {key: value for key, value in PLANES[0].items() if key.startswith("roof_")}
    now = _planes(entry)
    await _change_planes(hass, entry, [{**now[0], **roof}, *now[1:]])
    grown = _plane_rows(hass, entry)
    assert kept.items() <= grown.items()
    assert grown[f"{PREFIX}plane2_typical_day_energy"] == f"{entry.entry_id}_plane_{now[0]['plane_id']}_typical_day_energy"


@FROZEN
async def test_planes_in_another_order_keep_their_sensors(hass: HomeAssistant, enable_custom_integrations, fake_forecast) -> None:
    """No form reorders the planes, but the sensors would not mind."""
    entry = _entry(THREE)
    await _setup(hass, entry)
    before = _plane_rows(hass, entry)

    await _change_planes(hass, entry, list(reversed(_planes(entry))))
    assert _plane_rows(hass, entry) == before
    assert (_azimuth(hass, 1), _azimuth(hass, 2), _azimuth(hass, 3)) == (180.0, 90.0, 270.0)


def test_the_snow_follows_its_plane() -> None:
    """The snow is kept per plane by position, with the planes' ids beside it."""
    kept = {"time": "2026-01-15T08:00:00+00:00", "ground": 6.0, "planes": [[1.0, 0.1], [2.0, 0.2], [3.0, 0.3]], "history": {"2026-01-15T07:00:00+00:00": [5.0, 0.1, 0.2, 0.3]}}
    # kept by 1.4.0 (no ids), or for the planes as they stand: as it is
    assert rearranged(kept, None, ["a", "b", "c"]) is kept
    assert rearranged(kept, ["a", "b", "c"], ["a", "b", "c"]) is kept
    # the first plane removed and a new one added: the count is the same, the planes are not
    moved = rearranged(kept, ["a", "b", "c"], ["b", "c", "d"])
    assert moved["planes"] == [[2.0, 0.2], [3.0, 0.3], [0.0, 0.0]]
    assert moved["history"] == {"2026-01-15T07:00:00+00:00": [5.0, 0.2, 0.3, 0.0]}
    assert (moved["time"], moved["ground"]) == (kept["time"], kept["ground"])
    # one plane removed
    assert rearranged(kept, ["a", "b", "c"], ["a", "c"])["planes"] == [[1.0, 0.1], [3.0, 0.3]]
    # what does not fit its ids is left to the count check of the snow itself
    assert rearranged(kept, ["a", "b"], ["a", "b", "c"]) is kept
    assert rearranged(None, ["a"], ["a"]) is None

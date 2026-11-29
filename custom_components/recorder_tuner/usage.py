"""Find which automations, scripts and dashboards mention each entity.

This is a best-effort, read-only lookup. It combines Home Assistant's own
``referenced_entities`` with a text scan of each config, so entity ids written
inside templates are found too. Ids that are only built at run time (wildcards,
auto-generated or strategy dashboards, ``expand()`` of a group) can't be seen.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Iterator
from typing import Any

_LOGGER = logging.getLogger(__name__)

KINDS = ("automations", "scripts", "dashboards")

# states.sensor.kitchen (template attribute access)
_STATES_ATTR_RE = re.compile(r"\bstates\.([a-z0-9_]+)\.([a-z0-9_]+)")
# sensor.kitchen, but not the tail of a longer dotted path such as a.b.c
_ENTITY_RE = re.compile(r"(?<![a-z0-9_.])[a-z0-9_]+\.[a-z0-9_]+(?![a-z0-9_])")
# Entity registry ids, used instead of entity ids by device triggers/actions.
_REGISTRY_ID_RE = re.compile(r"[0-9a-f]{32}")


def _strings(node: Any) -> Iterator[str]:
    """Every string (keys included) in a nested config, without recursion limits."""
    stack = [node]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            stack.extend(item)


def find_references(node: Any, resolve_registry_id: Callable[[str], str | None]) -> set[str]:
    """Candidate entity ids mentioned anywhere in a config.

    The result can contain look-alikes (service names, for example); callers only
    ever look up real entity ids in it, so those are harmless.
    """
    found: set[str] = set()
    for value in _strings(node):
        if _REGISTRY_ID_RE.fullmatch(value):
            if entity_id := resolve_registry_id(value):
                found.add(entity_id)
            continue
        if "." not in value:
            continue
        found.update(_ENTITY_RE.findall(value))
        found.update(f"{d}.{o}" for d, o in _STATES_ATTR_RE.findall(value))
    return found


class UsageIndex:
    """entity_id -> names of the automations/scripts/dashboards that mention it."""

    def __init__(self) -> None:
        self._index: dict[str, dict[str, set[str]]] = {}
        # Sources that could not be read, so "not used" may be wrong.
        self.errors: list[str] = []

    def add(self, kind: str, name: str, entity_ids: Iterable[str]) -> None:
        for entity_id in entity_ids:
            self._index.setdefault(entity_id, {}).setdefault(kind, set()).add(name)

    def get(self, entity_id: str) -> dict[str, list[str]]:
        hit = self._index.get(entity_id, {})
        return {kind: sorted(hit.get(kind, ())) for kind in KINDS}


def _scan_component(hass: Any, domain: str, kind: str, index: UsageIndex, resolve) -> None:
    """Add every automation or script entity to the index."""
    component = hass.data.get(domain)
    if component is None:  # integration not loaded, so nothing can use anything
        return
    failed = False
    for entity in list(getattr(component, "entities", ())):
        try:
            refs = find_references(getattr(entity, "raw_config", None), resolve)
            for ref in getattr(entity, "referenced_entities", ()):
                refs.add(resolve(ref) or ref)
            index.add(kind, str(entity.name or entity.entity_id), refs)
        except Exception:  # noqa: BLE001 - one odd config must not break the page
            _LOGGER.debug("Could not inspect %s", getattr(entity, "entity_id", domain), exc_info=True)
            failed = True
    if failed or not hasattr(component, "entities"):
        index.errors.append(kind)


async def _scan_dashboards(hass: Any, index: UsageIndex, resolve) -> None:
    """Add every stored or YAML dashboard to the index."""
    from homeassistant.components.lovelace.dashboard import ConfigNotFound

    lovelace = hass.data.get("lovelace")
    if lovelace is None:
        return
    # A dataclass on current releases, a plain dict on older ones.
    dashboards = (
        lovelace.get("dashboards") if isinstance(lovelace, dict) else getattr(lovelace, "dashboards", None)
    )
    if dashboards is None:
        index.errors.append("dashboards")
        return
    for url_path, dashboard in list(dashboards.items()):
        meta = dashboard.config or {}
        name = str(meta.get("title") or url_path or "Overview")
        try:
            config = await dashboard.async_load(False)
        except ConfigNotFound:  # auto-generated: there is no saved config to read
            continue
        except Exception:  # noqa: BLE001 - e.g. a broken YAML dashboard
            _LOGGER.warning("Could not read dashboard %s", name, exc_info=True)
            index.errors.append(f"dashboard {name}")
            continue
        index.add("dashboards", name, find_references(config, resolve))


async def async_build(hass: Any) -> UsageIndex:
    """Build the index. Reads configs only; never changes them."""
    from homeassistant.helpers import entity_registry as er

    registry = er.async_get(hass)

    def resolve(registry_id: str) -> str | None:
        entry = registry.entities.get_entry(registry_id)
        return entry.entity_id if entry else None

    index = UsageIndex()
    _scan_component(hass, "automation", "automations", index, resolve)
    _scan_component(hass, "script", "scripts", index, resolve)
    try:
        await _scan_dashboards(hass, index, resolve)
    except Exception:  # noqa: BLE001 - internal API changed
        _LOGGER.warning("Could not inspect dashboards", exc_info=True)
        index.errors.append("dashboards")
    return index

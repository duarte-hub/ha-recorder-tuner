"""Estimate how much of the recorder database each entity occupies.

No database engine reports per-entity sizes, so this counts each entity's rows
over all retained history and adds up the text stored with them. The per-row
constants are approximations of a row plus its index entries.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

STATE_ROW_BYTES = 200
STATISTICS_ROW_BYTES = 120

_STATES = (
    "SELECT sm.entity_id, COUNT(*), SUM(COALESCE(LENGTH(s.state), 0)) "
    "FROM states s JOIN states_meta sm ON s.metadata_id = sm.metadata_id "
    "GROUP BY sm.entity_id"
)
# Attributes are stored once and shared by many state rows, so count each
# distinct set once per entity.
_ATTRIBUTES = (
    "SELECT sm.entity_id, SUM(LENGTH(a.shared_attrs)) "
    "FROM (SELECT DISTINCT metadata_id, attributes_id FROM states) x "
    "JOIN state_attributes a ON a.attributes_id = x.attributes_id "
    "JOIN states_meta sm ON sm.metadata_id = x.metadata_id "
    "GROUP BY sm.entity_id"
)
_STATISTICS = tuple(
    f"SELECT m.statistic_id, COUNT(*) FROM {table} s "
    "JOIN statistics_meta m ON s.metadata_id = m.id "
    "GROUP BY m.statistic_id"
    for table in ("statistics", "statistics_short_term")
)


def estimate(run: Callable[[str], Iterable]) -> dict[str, dict[str, int]]:
    """Return {entity_id: {"history": bytes, "statistics": bytes}}.

    `run` executes one SQL statement and returns its rows.
    """
    out: dict[str, dict[str, int]] = {}

    def add(entity_id: str, kind: str, size: int) -> None:
        out.setdefault(entity_id, {"history": 0, "statistics": 0})[kind] += size

    for entity_id, rows, state_bytes in run(_STATES):
        add(entity_id, "history", int(rows) * STATE_ROW_BYTES + int(state_bytes or 0))
    for entity_id, attr_bytes in run(_ATTRIBUTES):
        add(entity_id, "history", int(attr_bytes or 0))
    for query in _STATISTICS:
        for statistic_id, rows in run(query):
            # External statistics ("source:name") don't belong to an entity.
            if "." in statistic_id and ":" not in statistic_id:
                add(statistic_id, "statistics", int(rows) * STATISTICS_ROW_BYTES)
    return out

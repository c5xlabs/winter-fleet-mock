"""Compose the ``accountable_facts`` row the hub writes beside every chunk it mints: the person the chunk answers to."""

from __future__ import annotations

from datetime import datetime

from blizzard_mock.mock_data.domain.seeding import ACCOUNTABLE_FACTS_TABLE, FactRow

#: The person a seeded chunk answers to when its composer names none, as on a hub without sign-in.
OPERATOR = "operator"


def accountable_row(
    chunk_id: str, *, at: datetime, project_id: str | None = None, user_id: str = OPERATOR, cause: str = "ingested"
) -> FactRow:
    """``chunk_id`` answering to ``user_id`` since ``at``; without ``project_id`` the store's own project is stamped."""
    values = {"subject_kind": "chunk", "subject_id": chunk_id, "user_id": user_id, "cause": cause, "set_at": at}
    return FactRow(ACCOUNTABLE_FACTS_TABLE, values if project_id is None else {**values, "project_id": project_id})

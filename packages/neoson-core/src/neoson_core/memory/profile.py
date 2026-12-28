"""Perfil do dono em SQLite: privado, sem eventos nem exportação para o vault."""

import asyncio
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import cast, get_args
from uuid import UUID

from neoson_core.engine.profile import (
    MAX_ITEMS,
    SECTION_TITLES,
    ProfileFull,
    ProfileItem,
    Section,
)
from neoson_core.infrastructure.db import connect, migrate, now_iso, transaction


class SqliteOwnerProfile:
    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(connect(path)) as connection:
            migrate(connection)

    async def add(
        self,
        section: Section,
        content: str,
        session_id: UUID | None,
        run_id: UUID | None,
        replaces: int | None = None,
    ) -> ProfileItem:
        return await asyncio.to_thread(
            self._add, section, content, session_id, run_id, replaces
        )

    async def remove(self, item_id: int) -> bool:
        return await asyncio.to_thread(self._remove, item_id)

    async def items(self) -> Sequence[ProfileItem]:
        return await asyncio.to_thread(self._items)

    def _add(
        self,
        section: Section,
        content: str,
        session_id: UUID | None,
        run_id: UUID | None,
        replaces: int | None,
    ) -> ProfileItem:
        if section not in get_args(Section):
            raise ValueError("Seção de perfil inválida.")
        text = " ".join(content.split())
        if not text:
            raise ValueError("Item de perfil vazio.")
        created = now_iso()
        with closing(connect(self._path)) as connection, transaction(connection):
            if replaces is not None:
                _remove(connection, replaces)
            active = connection.execute(
                "SELECT COUNT(*) FROM owner_profile WHERE status = 'active'"
            ).fetchone()[0]
            if active >= MAX_ITEMS:
                raise ProfileFull(f"O perfil já tem {MAX_ITEMS} itens.")
            cursor = connection.execute(
                "INSERT INTO owner_profile (section, content, source_session_id,"
                " source_run_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (section, text, _text(session_id), _text(run_id), created),
            )
            item_id = int(cursor.lastrowid or 0)
        return ProfileItem(
            item_id, section, text, datetime.fromisoformat(created), session_id, run_id
        )

    def _remove(self, item_id: int) -> bool:
        with closing(connect(self._path)) as connection, transaction(connection):
            return _remove(connection, item_id)

    def _items(self) -> list[ProfileItem]:
        with closing(connect(self._path)) as connection:
            rows = connection.execute(
                "SELECT * FROM owner_profile WHERE status = 'active' ORDER BY id"
            ).fetchall()
        order = list(SECTION_TITLES)
        items = [_item(row) for row in rows]
        return sorted(items, key=lambda item: (order.index(item.section), item.id))


def _remove(connection: sqlite3.Connection, item_id: int) -> bool:
    cursor = connection.execute(
        "UPDATE owner_profile SET status = 'removed', removed_at = ?"
        " WHERE id = ? AND status = 'active'",
        (now_iso(), item_id),
    )
    return cursor.rowcount == 1


def _item(row: sqlite3.Row) -> ProfileItem:
    return ProfileItem(
        id=row["id"],
        section=cast(Section, row["section"]),
        content=row["content"],
        created_at=datetime.fromisoformat(row["created_at"]),
        source_session_id=_uuid(row["source_session_id"]),
        source_run_id=_uuid(row["source_run_id"]),
    )


def _text(value: UUID | None) -> str | None:
    return None if value is None else str(value)


def _uuid(value: str | None) -> UUID | None:
    return None if value is None else UUID(value)

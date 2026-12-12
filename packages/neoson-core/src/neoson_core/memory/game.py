"""Jogo pessoal em SQLite: missões, catálogo e extrato; horários por `outbox.iso()`."""

import asyncio
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID

from neoson_core.engine.game import (
    LEARN_WINDOW,
    USUAL_WEEKS,
    GameError,
    Item,
    Logged,
    Mission,
    MissionDay,
    MissionKind,
    ReminderMode,
    Spent,
    name_key,
    week_of,
)
from neoson_core.infrastructure.db import connect, migrate, transaction
from neoson_core.infrastructure.outbox import iso

_BALANCE = "SELECT COALESCE(SUM(amount), 0) FROM game_entries"
_CREDITS = "kind = 'mission' AND reversed_by IS NULL"


class SqliteGameStore:
    def __init__(self, path: Path) -> None:
        self._path = path
        with closing(connect(path)) as connection:
            migrate(connection)

    async def missions(self) -> Sequence[Mission]:
        return await asyncio.to_thread(self._missions)

    async def items(self) -> Sequence[Item]:
        return await asyncio.to_thread(self._items)

    async def save_mission(self, mission: Mission, now: datetime) -> Mission:
        return await asyncio.to_thread(self._save_mission, mission, now)

    async def save_item(self, item: Item, now: datetime) -> Item:
        return await asyncio.to_thread(self._save_item, item, now)

    async def log_mission(
        self,
        mission_id: int,
        day: date,
        minute: int | None,
        session_id: UUID | None,
        run_id: UUID | None,
        now: datetime,
    ) -> Logged:
        return await asyncio.to_thread(
            self._log_mission, mission_id, day, minute, session_id, run_id, now
        )

    async def skip(self, mission_id: int, day: date) -> None:
        await asyncio.to_thread(self._skip, mission_id, day)

    async def consume(
        self,
        item_id: int,
        quantity: int,
        day: date,
        session_id: UUID | None,
        run_id: UUID | None,
        now: datetime,
    ) -> Spent:
        return await asyncio.to_thread(
            self._consume, item_id, quantity, day, session_id, run_id, now
        )

    async def withdraw(
        self,
        reais: int,
        coins_per_real: int,
        day: date,
        session_id: UUID | None,
        run_id: UUID | None,
        now: datetime,
    ) -> Spent:
        return await asyncio.to_thread(
            self._withdraw, reais, coins_per_real, day, session_id, run_id, now
        )

    async def reverse(self, entry_id: int, now: datetime) -> Spent:
        return await asyncio.to_thread(self._reverse, entry_id, now)

    async def day_states(self, today: date) -> Sequence[MissionDay]:
        return await asyncio.to_thread(self._day_states, today)

    async def mark_reminded(
        self, day: date, mission_ids: Sequence[int], now: datetime
    ) -> tuple[int, ...]:
        return await asyncio.to_thread(self._mark_reminded, day, mission_ids, now)

    def _missions(self) -> list[Mission]:
        with closing(connect(self._path)) as connection:
            rows = connection.execute("SELECT * FROM game_missions ORDER BY id")
            return [_mission(row) for row in rows.fetchall()]

    def _items(self) -> list[Item]:
        with closing(connect(self._path)) as connection:
            rows = connection.execute("SELECT * FROM game_items ORDER BY id")
            return [_item(row) for row in rows.fetchall()]

    def _save_mission(self, mission: Mission, now: datetime) -> Mission:
        stamp, key = iso(now), name_key(mission.name)
        with closing(connect(self._path)) as connection, transaction(connection):
            _check_name(connection, "game_missions", mission.id, key, mission.name)
            values = (
                mission.name,
                key,
                mission.kind,
                mission.weekly_target,
                mission.coins,
                mission.reminder,
                int(mission.active),
            )
            if mission.id == 0:
                cursor = connection.execute(
                    "INSERT INTO game_missions (name, name_key, kind, weekly_target,"
                    " coins, reminder, active, created_at, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (*values, stamp, stamp),
                )
                return replace(mission, id=int(cursor.lastrowid or 0))
            cursor = connection.execute(
                "UPDATE game_missions SET name = ?, name_key = ?, kind = ?,"
                " weekly_target = ?, coins = ?, reminder = ?, active = ?,"
                " updated_at = ? WHERE id = ?",
                (*values, stamp, mission.id),
            )
            if cursor.rowcount != 1:
                raise GameError(f"Missão {mission.id} não existe.")
            return mission

    def _save_item(self, item: Item, now: datetime) -> Item:
        stamp, key = iso(now), name_key(item.name)
        with closing(connect(self._path)) as connection, transaction(connection):
            _check_name(connection, "game_items", item.id, key, item.name)
            values = (item.name, key, item.price, int(item.active))
            if item.id == 0:
                cursor = connection.execute(
                    "INSERT INTO game_items (name, name_key, price, active,"
                    " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (*values, stamp, stamp),
                )
                return replace(item, id=int(cursor.lastrowid or 0))
            cursor = connection.execute(
                "UPDATE game_items SET name = ?, name_key = ?, price = ?,"
                " active = ?, updated_at = ? WHERE id = ?",
                (*values, stamp, item.id),
            )
            if cursor.rowcount != 1:
                raise GameError(f"Item {item.id} não existe.")
            return item

    def _log_mission(
        self,
        mission_id: int,
        day: date,
        minute: int | None,
        session_id: UUID | None,
        run_id: UUID | None,
        now: datetime,
    ) -> Logged:
        week = week_of(day)
        with closing(connect(self._path)) as connection, transaction(connection):
            row = connection.execute(
                "SELECT * FROM game_missions WHERE id = ?", (mission_id,)
            ).fetchone()
            if row is None or not row["active"]:
                raise GameError(f"Missão {mission_id} não existe ou está desativada.")
            existing = connection.execute(
                f"SELECT id FROM game_entries WHERE {_CREDITS}"
                " AND mission_id = ? AND day = ?",
                (mission_id, day.isoformat()),
            ).fetchone()
            if existing is not None:  # reentrega do mesmo registro
                entry_id, amount, duplicate = existing["id"], 0, True
            else:
                paid = connection.execute(
                    f"SELECT COUNT(*) FROM game_entries WHERE {_CREDITS}"
                    " AND amount > 0 AND mission_id = ? AND week = ?",
                    (mission_id, week),
                ).fetchone()[0]
                amount = row["coins"] if paid < row["weekly_target"] else 0
                cursor = connection.execute(
                    "INSERT INTO game_entries (kind, day, week, amount, mission_id,"
                    " minute, session_id, run_id, created_at)"
                    " VALUES ('mission', ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        day.isoformat(),
                        week,
                        amount,
                        mission_id,
                        minute,
                        None if session_id is None else str(session_id),
                        None if run_id is None else str(run_id),
                        iso(now),
                    ),
                )
                entry_id, duplicate = int(cursor.lastrowid or 0), False
            done = connection.execute(
                f"SELECT COUNT(*) FROM game_entries WHERE {_CREDITS}"
                " AND mission_id = ? AND week = ?",
                (mission_id, week),
            ).fetchone()[0]
            balance = connection.execute(_BALANCE).fetchone()[0]
        return Logged(entry_id, amount, duplicate, done, balance)

    def _skip(self, mission_id: int, day: date) -> None:
        with closing(connect(self._path)) as connection, transaction(connection):
            connection.execute(
                "INSERT OR IGNORE INTO game_skips (day, mission_id) VALUES (?, ?)",
                (day.isoformat(), mission_id),
            )

    def _consume(
        self,
        item_id: int,
        quantity: int,
        day: date,
        session_id: UUID | None,
        run_id: UUID | None,
        now: datetime,
    ) -> Spent:
        if quantity < 1:
            raise GameError("A quantidade precisa ser pelo menos 1.")
        with closing(connect(self._path)) as connection, transaction(connection):
            row = connection.execute(
                "SELECT price, active FROM game_items WHERE id = ?", (item_id,)
            ).fetchone()
            if row is None or not row["active"]:
                raise GameError(f"Item {item_id} não existe ou está desativado.")
            return _spend(
                connection,
                "consume",
                -row["price"] * quantity,
                day,
                now,
                session_id,
                run_id,
                item_id=item_id,
                quantity=quantity,
            )

    def _withdraw(
        self,
        reais: int,
        coins_per_real: int,
        day: date,
        session_id: UUID | None,
        run_id: UUID | None,
        now: datetime,
    ) -> Spent:
        if reais < 1:
            raise GameError("O valor do saque precisa ser pelo menos R$ 1.")
        cost = reais * coins_per_real
        with closing(connect(self._path)) as connection, transaction(connection):
            balance = connection.execute(_BALANCE).fetchone()[0]
            if balance < cost:
                raise GameError(
                    f"Saldo insuficiente para R$ {reais}: precisa de {cost} moedas"
                    f" e há {balance}."
                )
            return _spend(
                connection,
                "withdraw",
                -cost,
                day,
                now,
                session_id,
                run_id,
                reais=reais,
            )

    def _reverse(self, entry_id: int, now: datetime) -> Spent:
        with closing(connect(self._path)) as connection, transaction(connection):
            row = connection.execute(
                "SELECT * FROM game_entries WHERE id = ?", (entry_id,)
            ).fetchone()
            if row is None or row["kind"] not in ("mission", "consume", "withdraw"):
                raise GameError(f"O lançamento {entry_id} não pode ser estornado.")
            if row["reversed_by"] is not None:
                raise GameError(f"O lançamento {entry_id} já foi estornado.")
            # shortcut: estorno não recalcula lançamentos sem moedas posteriores da
            # mesma semana; rever se o dono estornar com a meta já batida.
            cursor = connection.execute(
                "INSERT INTO game_entries (kind, day, week, amount, mission_id,"
                " item_id, quantity, reais, reverses, created_at)"
                " VALUES ('reversal', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row["day"],
                    row["week"],
                    -row["amount"],
                    row["mission_id"],
                    row["item_id"],
                    row["quantity"],
                    row["reais"],
                    entry_id,
                    iso(now),
                ),
            )
            new_id = int(cursor.lastrowid or 0)
            connection.execute(
                "UPDATE game_entries SET reversed_by = ? WHERE id = ?",
                (new_id, entry_id),
            )
            balance = connection.execute(_BALANCE).fetchone()[0]
        return Spent(new_id, -row["amount"], balance)

    def _day_states(self, today: date) -> list[MissionDay]:
        day = today.isoformat()
        week = week_of(today)
        since = (today - timedelta(days=USUAL_WEEKS * 7)).isoformat()
        states = []
        with closing(connect(self._path)) as connection:
            for row in connection.execute(
                "SELECT * FROM game_missions WHERE active = 1 ORDER BY id"
            ).fetchall():
                mid = row["id"]

                def one(sql: str, *args: object, _mid: int = mid) -> object:
                    return connection.execute(sql, (_mid, *args)).fetchone()

                done_today = one(
                    f"SELECT 1 FROM game_entries WHERE {_CREDITS}"
                    " AND mission_id = ? AND day = ?",
                    day,
                )
                skipped = one(
                    "SELECT 1 FROM game_skips WHERE mission_id = ? AND day = ?", day
                )
                reminded = one(
                    "SELECT 1 FROM game_reminders WHERE mission_id = ? AND day = ?",
                    day,
                )
                week_done = connection.execute(
                    f"SELECT COUNT(*) FROM game_entries WHERE {_CREDITS}"
                    " AND mission_id = ? AND week = ?",
                    (mid, week),
                ).fetchone()[0]
                minutes = connection.execute(
                    f"SELECT minute FROM game_entries WHERE {_CREDITS}"
                    " AND mission_id = ? AND minute IS NOT NULL"
                    " ORDER BY day DESC, id DESC LIMIT ?",
                    (mid, LEARN_WINDOW),
                ).fetchall()
                days = connection.execute(
                    f"SELECT day FROM game_entries WHERE {_CREDITS}"
                    " AND mission_id = ? AND day >= ? AND day < ? ORDER BY day",
                    (mid, since, day),
                ).fetchall()
                states.append(
                    MissionDay(
                        mission=_mission(row),
                        done_today=done_today is not None,
                        skipped_today=skipped is not None,
                        reminded_today=reminded is not None,
                        week_done=week_done,
                        minutes=tuple(r["minute"] for r in minutes),
                        done_days=tuple(date.fromisoformat(r["day"]) for r in days),
                    )
                )
        return states

    def _mark_reminded(
        self, day: date, mission_ids: Sequence[int], now: datetime
    ) -> tuple[int, ...]:
        fresh = []
        with closing(connect(self._path)) as connection, transaction(connection):
            for mission_id in mission_ids:
                cursor = connection.execute(
                    "INSERT OR IGNORE INTO game_reminders (day, mission_id, sent_at)"
                    " VALUES (?, ?, ?)",
                    (day.isoformat(), mission_id, iso(now)),
                )
                if cursor.rowcount == 1:
                    fresh.append(mission_id)
        return tuple(fresh)


def _spend(
    connection: sqlite3.Connection,
    kind: str,
    amount: int,
    day: date,
    now: datetime,
    session_id: UUID | None,
    run_id: UUID | None,
    *,
    item_id: int | None = None,
    quantity: int | None = None,
    reais: int | None = None,
) -> Spent:
    cursor = connection.execute(
        "INSERT INTO game_entries (kind, day, week, amount, item_id, quantity,"
        " reais, session_id, run_id, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            kind,
            day.isoformat(),
            week_of(day),
            amount,
            item_id,
            quantity,
            reais,
            None if session_id is None else str(session_id),
            None if run_id is None else str(run_id),
            iso(now),
        ),
    )
    balance = connection.execute(_BALANCE).fetchone()[0]
    return Spent(int(cursor.lastrowid or 0), amount, balance)


def _check_name(
    connection: sqlite3.Connection, table: str, record_id: int, key: str, name: str
) -> None:
    clash = connection.execute(
        f"SELECT 1 FROM {table} WHERE name_key = ? AND id != ?", (key, record_id)
    ).fetchone()
    if clash is not None:
        raise GameError(f"Já existe '{name}'.")


def _mission(row: sqlite3.Row) -> Mission:
    return Mission(
        id=row["id"],
        name=row["name"],
        kind=cast(MissionKind, row["kind"]),
        weekly_target=row["weekly_target"],
        coins=row["coins"],
        reminder=cast(ReminderMode, row["reminder"]),
        active=bool(row["active"]),
    )


def _item(row: sqlite3.Row) -> Item:
    return Item(
        id=row["id"],
        name=row["name"],
        price=row["price"],
        active=bool(row["active"]),
    )

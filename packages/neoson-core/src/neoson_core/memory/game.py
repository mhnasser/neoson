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
    Bucket,
    Closing,
    EntryKind,
    EntryLine,
    GameError,
    GrowthLine,
    Item,
    Logged,
    Mission,
    MissionDay,
    MissionKind,
    ReminderMode,
    Report,
    ReportQuery,
    Spent,
    WeekLine,
    interest_for,
    name_key,
    week_of,
    week_start,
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

    async def report(
        self, query: ReportQuery, today: date, interest_pct: int
    ) -> Report:
        return await asyncio.to_thread(self._report, query, today, interest_pct)

    async def closed(self, week: str) -> bool:
        return await asyncio.to_thread(self._closed, week)

    async def close_week(
        self, week: str, interest_pct: int, now: datetime
    ) -> Closing | None:
        return await asyncio.to_thread(self._close_week, week, interest_pct, now)

    async def day_states(self, today: date) -> Sequence[MissionDay]:
        return await asyncio.to_thread(self._day_states, today)

    async def mark_reminded(
        self, day: date, mission_ids: Sequence[int], now: datetime
    ) -> tuple[int, ...]:
        return await asyncio.to_thread(self._mark_reminded, day, mission_ids, now)

    def _report(self, query: ReportQuery, today: date, interest_pct: int) -> Report:
        with closing(connect(self._path)) as connection:
            return report_view(connection, query, today, interest_pct)

    def _closed(self, week: str) -> bool:
        with closing(connect(self._path)) as connection:
            row = connection.execute(
                "SELECT 1 FROM game_closes WHERE week = ?", (week,)
            ).fetchone()
        return row is not None

    def _close_week(
        self, week: str, interest_pct: int, now: datetime
    ) -> Closing | None:
        try:
            sunday = date.fromisocalendar(int(week[:4]), int(week[6:]), 7)
        except ValueError:
            raise GameError(f"Semana inválida: {week}.") from None
        with closing(connect(self._path)) as connection, transaction(connection):
            if connection.execute(
                "SELECT 1 FROM game_closes WHERE week = ?", (week,)
            ).fetchone():
                return None
            # saldo até o fim da semana fechada, mesmo se o fechamento rodar atrasado
            interest = interest_for(
                connection.execute(f"{_BALANCE} WHERE week <= ?", (week,)).fetchone()[
                    0
                ],
                interest_pct,
            )
            if interest > 0:
                connection.execute(
                    "INSERT INTO game_entries (kind, day, week, amount, created_at)"
                    " VALUES ('interest', ?, ?, ?, ?)",
                    (sunday.isoformat(), week, -interest, iso(now)),
                )
            balance = connection.execute(
                f"{_BALANCE} WHERE week <= ?", (week,)
            ).fetchone()[0]
            connection.execute(
                "INSERT INTO game_closes (week, closed_at, interest, balance)"
                " VALUES (?, ?, ?, ?)",
                (week, iso(now), interest, balance),
            )
            rows = connection.execute(
                "SELECT * FROM game_entries WHERE week = ?", (week,)
            ).fetchall()
            lines = _week_lines(connection, week)
        total = _sums(rows)
        return Closing(week, lines, total[0], total[1], total[2], balance, len(rows))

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
            label = _entry_line(connection, row).label
        return Spent(new_id, -row["amount"], balance, label)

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


def report_view(
    connection: sqlite3.Connection,
    query: ReportQuery,
    today: date,
    interest_pct: int,
) -> Report:
    """Relatório único: a conversa e o painel mostram os mesmos totais."""
    connection.execute("BEGIN")  # leitura única: saldo e extrato do mesmo instante
    try:
        return _report(connection, query, today, interest_pct)
    finally:
        connection.execute("ROLLBACK")  # só leitura: nada a gravar


def _report(
    connection: sqlite3.Connection,
    query: ReportQuery,
    today: date,
    interest_pct: int,
) -> Report:
    start, end = query.start.isoformat(), query.end.isoformat()
    if query.start > query.end or (query.end - query.start).days > 400:
        raise GameError("Período inválido: use até 400 dias, com início antes do fim.")
    args: list[str | int] = [start, end]
    mission_sql = ""
    if query.mission_id is not None:
        mission_sql, args = " AND mission_id = ?", [*args, query.mission_id]
    period = f"SELECT * FROM game_entries WHERE day BETWEEN ? AND ?{mission_sql}"
    groups: dict[date, list[sqlite3.Row]] = {}
    for row in connection.execute(period, args).fetchall():
        when = date.fromisoformat(row["day"])
        key = {
            "day": when,
            "week": week_start(when),
            "month": when.replace(day=1),
        }[query.group]
        groups.setdefault(key, []).append(row)
    history = tuple(
        Bucket(key, *_sums(rows)[:3], sum(r["amount"] for r in rows))
        for key, rows in sorted(groups.items())
    )
    # shortcut: meta atual, não a da época; guardar a meta no lançamento se o dono
    # mudar metas com frequência.
    growth = tuple(
        GrowthLine(r["week"], r["name"], r["done"], r["weekly_target"])
        for r in connection.execute(
            "SELECT e.week, m.name, m.weekly_target, COUNT(*) AS done"
            " FROM game_entries e JOIN game_missions m ON m.id = e.mission_id"
            " WHERE e.kind = 'mission' AND e.reversed_by IS NULL AND m.active = 1"
            f" AND e.day BETWEEN ? AND ?{mission_sql.replace('mission_id', 'm.id')}"
            " GROUP BY e.week, m.id ORDER BY e.week, m.id",
            args,
        )
    )
    kind_sql, kind_args = (
        ("", []) if query.kind is None else (" AND kind = ?", [query.kind])
    )
    entries = tuple(
        _entry_line(connection, row)
        for row in connection.execute(
            f"{period}{kind_sql} ORDER BY id DESC LIMIT ?",
            [*args, *kind_args, query.entries_limit],
        )
    )
    balance = connection.execute(_BALANCE).fetchone()[0]
    return Report(
        balance=balance,
        debt=max(-balance, 0),
        next_interest=interest_for(balance, interest_pct),
        week=_week_lines(connection, week_of(today)),
        history=history,
        growth=growth,
        entries=entries,
    )


def _sums(rows: Sequence[sqlite3.Row]) -> tuple[int, int, int]:
    """Ganho, gasto e juros por coluna, para estornos se anularem sozinhos."""
    earned = sum(r["amount"] for r in rows if r["mission_id"] is not None)
    spent = -sum(
        r["amount"] for r in rows if r["item_id"] is not None or r["reais"] is not None
    )
    interest = -sum(r["amount"] for r in rows if r["kind"] == "interest")
    return earned, spent, interest


def _week_lines(connection: sqlite3.Connection, week: str) -> tuple[WeekLine, ...]:
    lines = []
    for row in connection.execute(
        "SELECT * FROM game_missions WHERE active = 1 ORDER BY id"
    ).fetchall():
        done, earned = connection.execute(
            "SELECT COALESCE(SUM(kind = 'mission' AND reversed_by IS NULL), 0),"
            " COALESCE(SUM(amount), 0) FROM game_entries"
            " WHERE mission_id = ? AND week = ?",
            (row["id"], week),
        ).fetchone()
        lines.append(
            WeekLine(row["name"], row["kind"], done, row["weekly_target"], earned)
        )
    return tuple(lines)


def _entry_line(connection: sqlite3.Connection, row: sqlite3.Row) -> EntryLine:
    if row["kind"] == "reversal":
        label = f"Estorno de #{row['reverses']}"
    elif row["kind"] == "interest":
        label = "Juros"
    elif row["reais"] is not None:
        label = f"Saque R$ {row['reais']}"
    elif row["item_id"] is not None:
        name = connection.execute(
            "SELECT name FROM game_items WHERE id = ?", (row["item_id"],)
        ).fetchone()["name"]
        label = f"{row['quantity']}× {name}"
    else:
        label = connection.execute(
            "SELECT name FROM game_missions WHERE id = ?", (row["mission_id"],)
        ).fetchone()["name"]
    return EntryLine(
        row["id"],
        date.fromisoformat(row["day"]),
        cast(EntryKind, row["kind"]),
        label,
        row["quantity"],
        row["amount"],
        row["reversed_by"] is not None,
    )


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

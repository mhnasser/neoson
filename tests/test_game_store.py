import asyncio
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from neoson_core.engine.game import GameError, Item, Logged, Mission, Spent
from neoson_core.memory.game import SqliteGameStore

ZONE = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 12, 12, 18, 0, tzinfo=ZONE)
TODAY = date(2026, 12, 12)
run = asyncio.run


@pytest.fixture
def store(tmp_path: Path) -> SqliteGameStore:
    game = SqliteGameStore(tmp_path / "neoson.db")
    run(game.save_mission(Mission(0, "Caminhar", "main", 4, 30), NOW))
    run(game.save_mission(Mission(0, "Beber água", "main", 7, 10), NOW))
    run(game.save_mission(Mission(0, "Meditar", "side", 7, 20), NOW))
    run(game.save_item(Item(0, "Pastel", 80), NOW))
    return game


def mission(store: SqliteGameStore, name: str) -> Mission:
    return next(m for m in run(store.missions()) if m.name == name)


def item(store: SqliteGameStore, name: str) -> Item:
    return next(i for i in run(store.items()) if i.name == name)


def test_mission_credits_once_per_day_and_caps_at_weekly_target(
    store: SqliteGameStore,
) -> None:
    walk = mission(store, "Caminhar")
    days = [date(2026, 12, d) for d in (7, 8, 9, 10, 11)]
    results = [run(store.log_mission(walk.id, d, None, None, None, NOW)) for d in days]
    assert [r.amount for r in results] == [30, 30, 30, 30, 0]
    assert results[-1].week_done == 5 and results[-1].balance == 120


def test_repeated_log_is_a_duplicate_not_a_second_credit(
    store: SqliteGameStore,
) -> None:
    walk = mission(store, "Caminhar")

    async def both() -> list[Logged]:
        return list(
            await asyncio.gather(
                store.log_mission(walk.id, TODAY, None, None, None, NOW),
                store.log_mission(walk.id, TODAY, None, None, None, NOW),
            )
        )

    first, second = run(both())
    assert {first.duplicate, second.duplicate} == {False, True}
    assert first.entry_id == second.entry_id and second.balance == 30


def test_reopening_after_restart_keeps_one_credit(tmp_path: Path) -> None:
    path = tmp_path / "neoson.db"
    first = SqliteGameStore(path)
    walk = run(first.save_mission(Mission(0, "Caminhar", "main", 4, 30), NOW))
    run(first.log_mission(walk.id, TODAY, None, None, None, NOW))
    again = run(
        SqliteGameStore(path).log_mission(walk.id, TODAY, None, None, None, NOW)
    )
    assert again.duplicate and again.balance == 30


def test_reversal_keeps_history_and_frees_the_day(store: SqliteGameStore) -> None:
    walk = mission(store, "Caminhar")
    logged = run(store.log_mission(walk.id, TODAY, None, None, None, NOW))
    undone = run(store.reverse(logged.entry_id, NOW))
    assert undone.amount == -30 and undone.balance == 0
    with pytest.raises(GameError):
        run(store.reverse(logged.entry_id, NOW))
    again = run(store.log_mission(walk.id, TODAY, None, None, None, NOW))
    assert not again.duplicate and again.balance == 30


def test_consumption_may_go_negative_but_withdrawal_may_not(
    store: SqliteGameStore,
) -> None:
    pastel = item(store, "Pastel")
    assert run(store.consume(pastel.id, 2, TODAY, None, None, NOW)).balance == -160
    with pytest.raises(GameError, match="Saldo insuficiente"):
        run(store.withdraw(1, 13, TODAY, None, None, NOW))


def test_parallel_withdrawals_debit_once(store: SqliteGameStore) -> None:
    walk, calm = mission(store, "Caminhar"), mission(store, "Meditar")
    for d in (7, 8, 9, 10):
        run(store.log_mission(walk.id, date(2026, 12, d), None, None, None, NOW))
    for d in (7, 8, 9, 10, 11, 12, 13):
        run(store.log_mission(calm.id, date(2026, 12, d), None, None, None, NOW))
    # saldo 260; cada saque custa 260
    results = run(_two_withdrawals(store))
    assert sum(isinstance(r, Spent) for r in results) == 1
    assert sum(isinstance(r, GameError) for r in results) == 1


async def _two_withdrawals(store: SqliteGameStore) -> list[object]:
    return list(
        await asyncio.gather(
            store.withdraw(20, 13, TODAY, None, None, NOW),
            store.withdraw(20, 13, TODAY, None, None, NOW),
            return_exceptions=True,
        )
    )


def test_midnight_splits_days(store: SqliteGameStore) -> None:
    water = mission(store, "Beber água")
    late = datetime(2026, 12, 12, 23, 59, tzinfo=ZONE)
    early = datetime(2026, 12, 13, 0, 1, tzinfo=ZONE)
    a = run(store.log_mission(water.id, late.date(), None, None, None, late))
    b = run(store.log_mission(water.id, early.date(), None, None, None, early))
    assert not a.duplicate and not b.duplicate and b.balance == 20


def test_names_are_unique_ignoring_case_and_accents(store: SqliteGameStore) -> None:
    with pytest.raises(GameError):
        run(store.save_mission(Mission(0, "beber agua", "main", 7, 10), NOW))


def test_day_states_reflect_today(store: SqliteGameStore) -> None:
    walk, calm, water = (
        mission(store, n) for n in ("Caminhar", "Meditar", "Beber água")
    )
    run(store.log_mission(walk.id, TODAY, 420, None, None, NOW))
    run(store.log_mission(walk.id, date(2026, 12, 10), None, None, None, NOW))
    run(store.skip(calm.id, TODAY))
    run(store.mark_reminded(TODAY, [water.id], NOW))
    states = {s.mission.name: s for s in run(store.day_states(TODAY))}
    assert states["Caminhar"].done_today and states["Caminhar"].minutes[0] == 420
    assert states["Caminhar"].week_done == 2
    assert states["Caminhar"].done_days == (date(2026, 12, 10),)
    assert states["Meditar"].skipped_today and states["Beber água"].reminded_today


def test_mark_reminded_returns_only_new_rows(store: SqliteGameStore) -> None:
    assert run(store.mark_reminded(TODAY, [1, 2], NOW)) == (1, 2)
    assert run(store.mark_reminded(TODAY, [2, 3], NOW)) == (3,)

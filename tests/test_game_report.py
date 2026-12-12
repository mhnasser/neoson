import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from neoson_core.engine.game import Bucket, GameError, Item, Mission, ReportQuery
from neoson_core.memory.game import SqliteGameStore

ZONE = ZoneInfo("America/Sao_Paulo")
NOW = datetime(2026, 12, 12, 18, 0, tzinfo=ZONE)
MON = date(2026, 12, 7)
SUN = date(2026, 12, 13)
SUNDAY_2130 = datetime(2026, 12, 13, 21, 30, tzinfo=ZONE)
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


def day(n: int) -> date:
    return MON + timedelta(days=n)


def full_week(store: SqliteGameStore) -> int:
    """Semana 2026-W50 do brief; devolve o id do Caminhar de quarta, estornado."""
    water, walk = mission(store, "Beber água"), mission(store, "Caminhar")
    pastel = next(i for i in run(store.items()) if i.name == "Pastel")
    for n in range(7):
        run(store.log_mission(water.id, day(n), None, None, None, NOW))
    wed = 0
    for n in range(3):
        wed = run(store.log_mission(walk.id, day(n), None, None, None, NOW)).entry_id
    run(store.reverse(wed, NOW))
    run(store.consume(pastel.id, 1, day(3), None, None, NOW))
    run(store.withdraw(2, 13, day(4), None, None, NOW))
    run(store.consume(pastel.id, 1, day(5), None, None, NOW))
    run(store.close_week("2026-W50", 10, SUNDAY_2130))
    return wed


def test_report_matches_the_ledger_in_a_week_with_everything(
    store: SqliteGameStore,
) -> None:
    full_week(store)
    report = run(store.report(ReportQuery(MON, SUN), SUN, 10))
    assert (report.balance, report.debt, report.next_interest) == (-62, 62, 7)
    assert report.history == (Bucket(MON, 130, 186, 6, -62),)
    assert sum(e.amount for e in report.entries) == report.balance
    walk = next(w for w in report.week if w.mission == "Caminhar")
    assert (walk.done, walk.target, walk.earned) == (2, 4, 60)


def test_growth_counts_done_against_target_per_week(store: SqliteGameStore) -> None:
    walk = mission(store, "Caminhar")
    for d in (date(2026, 11, 30), date(2026, 12, 1), *(day(n) for n in range(4))):
        run(store.log_mission(walk.id, d, None, None, None, NOW))
    report = run(store.report(ReportQuery(date(2026, 11, 30), SUN), SUN, 10))
    rows = [g for g in report.growth if g.mission == "Caminhar"]
    assert [(g.week, g.done, g.target) for g in rows] == [
        ("2026-W49", 2, 4),
        ("2026-W50", 4, 4),
    ]


def test_filters_and_grouping(store: SqliteGameStore) -> None:
    wed_entry = full_week(store)
    walk = mission(store, "Caminhar")
    by_mission = run(store.report(ReportQuery(MON, SUN, mission_id=walk.id), SUN, 10))
    assert {e.label for e in by_mission.entries} <= {
        "Caminhar",
        f"Estorno de #{wed_entry}",
    }
    assert by_mission.history == (Bucket(MON, 60, 0, 0, 60),)
    by_day = run(store.report(ReportQuery(MON, SUN, group="day"), SUN, 10))
    assert [b.start for b in by_day.history] == [day(i) for i in range(7)]
    by_month = run(store.report(ReportQuery(MON, SUN, group="month"), SUN, 10))
    assert [b.start for b in by_month.history] == [date(2026, 12, 1)]
    consumed = run(store.report(ReportQuery(MON, SUN, kind="consume"), SUN, 10))
    assert {e.kind for e in consumed.entries} == {"consume"}
    assert [e.label for e in consumed.entries] == ["1× Pastel", "1× Pastel"]


def test_close_week_charges_interest_once(store: SqliteGameStore) -> None:
    pastel = next(i for i in run(store.items()) if i.name == "Pastel")
    run(store.consume(pastel.id, 1, date(2026, 12, 12), None, None, NOW))
    first = run(store.close_week("2026-W50", 10, SUNDAY_2130))
    assert first is not None and first.interest == 8 and first.balance == -88
    assert run(store.close_week("2026-W50", 10, SUNDAY_2130)) is None
    assert run(store.closed("2026-W50"))
    assert not run(store.closed("2026-W49"))


def test_late_close_charges_interest_on_the_closed_weeks_balance(
    store: SqliteGameStore,
) -> None:
    pastel = next(i for i in run(store.items()) if i.name == "Pastel")
    run(store.consume(pastel.id, 1, date(2026, 12, 12), None, None, NOW))
    run(store.consume(pastel.id, 2, date(2026, 12, 15), None, None, NOW))  # W51
    late = run(store.close_week("2026-W50", 10, SUNDAY_2130 + timedelta(days=3)))
    assert late is not None and late.interest == 8 and late.balance == -248


@pytest.mark.parametrize(
    "start,end",
    [
        (date(2026, 12, 13), date(2026, 12, 7)),
        (date(2025, 1, 1), date(2026, 12, 13)),
    ],
)
def test_bad_periods_are_refused(
    store: SqliteGameStore, start: date, end: date
) -> None:
    with pytest.raises(GameError):
        run(store.report(ReportQuery(start, end), date(2026, 12, 13), 10))

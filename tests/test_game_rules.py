from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from neoson_core.engine.game import (
    DEFAULT_AWAKE,
    Mission,
    MissionDay,
    activity_day,
    awake,
    interest_for,
    jitter,
    last_close,
    name_key,
    plan_reminder,
    teaching_minute,
    typical_minute,
    week_of,
    week_start,
)
from neoson_core.engine.notifications import Quiet

ZONE = ZoneInfo("America/Sao_Paulo")


def test_week_is_iso_and_local() -> None:
    assert week_of(date(2026, 12, 12)) == "2026-W50"  # sábado
    assert week_of(date(2026, 12, 13)) == "2026-W50"  # domingo
    assert week_of(date(2026, 12, 14)) == "2026-W51"  # segunda
    assert week_start(date(2026, 12, 12)) == date(2026, 12, 7)


def test_yesterday_on_monday_counts_for_the_previous_week() -> None:
    day = activity_day("ontem", date(2026, 12, 14))
    assert day == date(2026, 12, 13) and week_of(day) == "2026-W50"


@pytest.mark.parametrize(
    "balance,expected", [(-340, 34), (-169, 17), (-1, 1), (0, 0), (500, 0)]
)
def test_interest_rounds_up_only_on_debt(balance: int, expected: int) -> None:
    assert interest_for(balance, 10) == expected


def test_teaching_minute() -> None:
    now = datetime(2026, 12, 12, 18, 45, tzinfo=ZONE)
    today, yesterday = date(2026, 12, 12), date(2026, 12, 11)
    assert teaching_minute(today, now, time(7, 0), reminded=True) == 420
    assert teaching_minute(today, now, None, reminded=False) == 1125
    assert teaching_minute(today, now, None, reminded=True) is None
    assert teaching_minute(yesterday, now, None, reminded=False) is None


def test_name_key_ignores_case_spaces_and_accents() -> None:
    assert name_key("  Beber   ÁGUA ") == name_key("beber agua") == "beber agua"


QUIET = Quiet(time(22), time(7))
WED = date(2026, 12, 9)
WALK = Mission(1, "Caminhar", "main", 4, 30)
WATER = Mission(2, "Beber água", "main", 7, 10)
DIET_LIKE = Mission(3, "Dieta", "side", 7, 20, reminder="evening")


def state(mission: Mission, **change: object) -> MissionDay:
    base: dict[str, object] = {
        "done_today": False,
        "skipped_today": False,
        "reminded_today": False,
        "week_done": 0,
        "minutes": (),
        "done_days": (),
    }
    return MissionDay(mission, **{**base, **change})  # type: ignore[arg-type]


def test_typical_minute_needs_five_and_uses_the_newest_ten() -> None:
    assert typical_minute([600] * 4) is None
    assert typical_minute([600, 610, 620, 630, 640]) == 620
    assert typical_minute([700] * 10 + [100] * 5) == 700  # mais novos primeiro


def test_jitter_is_stable_and_bounded() -> None:
    assert jitter(date(2026, 12, 9), 3, 30, 60) == jitter(date(2026, 12, 9), 3, 30, 60)
    assert all(30 <= jitter(date(2026, 12, 9), i, 30, 60) <= 60 for i in range(1, 51))


def test_awake_window_comes_from_quiet_hours() -> None:
    assert awake(QUIET) == (time(7), time(22))
    assert awake(Quiet(time(0), time(0))) == DEFAULT_AWAKE


@pytest.mark.parametrize(
    "change",
    [
        {"done_today": True},
        {"skipped_today": True},
        {"reminded_today": True},
        {"week_done": 4},
    ],
)
def test_no_reminder_when_done_skipped_reminded_or_week_met(
    change: dict[str, object],
) -> None:
    assert plan_reminder(state(WALK, **change), WED, QUIET, ZONE) is None


def test_evening_mission_is_asked_one_hour_before_quiet() -> None:
    assert plan_reminder(state(DIET_LIKE), WED, QUIET, ZONE) == datetime(
        2026, 12, 9, 21, 0, tzinfo=ZONE
    )


def test_learning_phase_picks_a_stable_time_while_awake() -> None:
    at = plan_reminder(state(WATER, minutes=(600,) * 4), WED, QUIET, ZONE)
    assert at is not None and time(7) <= at.time() < time(21)
    assert at == plan_reminder(state(WATER, minutes=(600,) * 4), WED, QUIET, ZONE)


def test_learned_time_plus_thirty_to_sixty_minutes() -> None:
    at = plan_reminder(state(WATER, minutes=(600,) * 5), WED, QUIET, ZONE)
    assert at is not None and time(10, 30) <= at.time() <= time(11, 0)


def test_learned_time_never_passes_quiet() -> None:
    at = plan_reminder(state(WATER, minutes=(1310,) * 5), WED, QUIET, ZONE)  # 21:50
    assert at == datetime(2026, 12, 9, 21, 59, tzinfo=ZONE)


def test_weekly_mission_skips_unusual_days_unless_the_week_needs_them() -> None:
    usual = tuple(
        date(2026, 12, 7) - timedelta(days=d)
        for d in range(1, 29)
        if (date(2026, 12, 7) - timedelta(days=d)).weekday() in (0, 2, 4)
    )
    assert len(usual) == 12
    walk = state(WALK, week_done=1, done_days=usual, minutes=(420,) * 5)
    assert plan_reminder(walk, date(2026, 12, 8), QUIET, ZONE) is None  # terça
    assert plan_reminder(walk, date(2026, 12, 12), QUIET, ZONE) is not None  # sábado
    assert plan_reminder(walk, date(2026, 12, 11), QUIET, ZONE) is not None  # sexta


def test_last_close() -> None:
    assert last_close(datetime(2026, 12, 13, 21, 29, tzinfo=ZONE), time(21, 30)) == (
        "2026-W49",
        datetime(2026, 12, 6, 21, 30, tzinfo=ZONE),
    )
    assert last_close(datetime(2026, 12, 13, 21, 30, tzinfo=ZONE), time(21, 30)) == (
        "2026-W50",
        datetime(2026, 12, 13, 21, 30, tzinfo=ZONE),
    )
    assert (
        last_close(datetime(2026, 12, 14, 8, 0, tzinfo=ZONE), time(21, 30))[0]
        == "2026-W50"
    )

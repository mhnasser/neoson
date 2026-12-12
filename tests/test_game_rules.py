from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from neoson_core.engine.game import (
    activity_day,
    interest_for,
    name_key,
    teaching_minute,
    week_of,
    week_start,
)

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

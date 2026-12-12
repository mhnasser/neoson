from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest

from neoson_core.engine.tasks import describe, next_run, parse_local, parse_rule

SP = ZoneInfo("America/Sao_Paulo")
NY = ZoneInfo("America/New_York")


def at(text: str, zone: ZoneInfo = SP) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=zone)


@pytest.mark.parametrize(
    ("text", "canonical"),
    [
        ("once 2026-12-12 15:00", "once 2026-12-12 15:00"),
        ("Daily 9:05", "daily 09:05"),
        ("  weekdays   08:30 ", "weekdays 08:30"),
        ("weekly THU,mon,thu 07:00", "weekly mon,thu 07:00"),
        ("every 30m", "every 30m"),
    ],
)
def test_rules_are_normalized(text: str, canonical: str) -> None:
    rule = parse_rule(text)
    assert str(rule) == canonical
    assert parse_rule(canonical) == rule


@pytest.mark.parametrize(
    "text",
    [
        "",
        "monthly 09:00",
        "daily 24:00",
        "daily 9h",
        "weekly 09:00",
        "weekly xyz 09:00",
        "once 2026-02-30 10:00",
        "every 4m",
        "every 1441m",
        "every 30",
        "daily 09:00 extra",
    ],
)
def test_invalid_rules_explain_the_format(text: str) -> None:
    with pytest.raises(ValueError, match="Regra inválida"):
        parse_rule(text)


def test_daily_runs_today_or_tomorrow() -> None:
    rule = parse_rule("daily 09:00")
    assert next_run(rule, at("2026-12-11 08:59"), SP) == at("2026-12-11 09:00")
    assert next_run(rule, at("2026-12-11 09:00"), SP) == at("2026-12-12 09:00")


def test_month_and_year_rollover() -> None:
    rule = parse_rule("daily 06:00")
    assert next_run(rule, at("2026-01-31 22:00"), SP) == at("2026-02-01 06:00")
    assert next_run(rule, at("2026-12-31 07:00"), SP) == at("2027-01-01 06:00")
    every = parse_rule("every 90m")
    assert next_run(every, at("2026-02-28 23:00"), SP) == at("2026-03-01 00:30")


def test_weekdays_skip_the_weekend() -> None:
    rule = parse_rule("weekdays 08:00")
    friday = at("2026-12-11 09:00")
    assert friday.weekday() == 4
    assert next_run(rule, friday, SP) == at("2026-12-14 08:00")
    assert next_run(rule, at("2026-12-13 12:00"), SP) == at("2026-12-14 08:00")


def test_weekly_picks_the_next_listed_day() -> None:
    rule = parse_rule("weekly mon,thu 10:00")
    thursday = at("2026-12-10 10:30")
    assert next_run(rule, thursday, SP) == at("2026-12-14 10:00")
    assert next_run(rule, at("2026-12-14 09:00"), SP) == at("2026-12-14 10:00")
    sunday = parse_rule("weekly sun 10:00")
    assert next_run(sunday, at("2026-12-13 10:00"), SP) == at("2026-12-20 10:00")


def test_once_only_in_the_future() -> None:
    rule = parse_rule("once 2026-12-12 15:00")
    assert next_run(rule, at("2026-12-11 20:00"), SP) == at("2026-12-12 15:00")
    assert next_run(rule, at("2026-12-12 15:00"), SP) is None


def test_local_time_follows_the_zone() -> None:
    rule = parse_rule("daily 09:00")
    after = datetime(2026, 7, 1, tzinfo=UTC)
    assert next_run(rule, after, SP) == datetime(2026, 7, 1, 12, tzinfo=UTC)
    assert next_run(rule, after, NY) == datetime(2026, 7, 1, 13, tzinfo=UTC)
    winter = datetime(2026, 1, 15, tzinfo=UTC)
    assert next_run(rule, winter, NY) == datetime(2026, 1, 15, 14, tzinfo=UTC)


def test_daylight_saving_changes() -> None:
    # 08/03/2026: Nova York pula de 02:00 para 03:00; 02:30 não existe, cai no dia.
    rule = parse_rule("daily 02:30")
    moment = next_run(rule, at("2026-03-08 00:00", NY), NY)
    assert moment is not None
    assert moment.astimezone(UTC) == datetime(2026, 3, 8, 7, 30, tzinfo=UTC)
    every = parse_rule("every 30m")
    before = datetime(2026, 3, 8, 6, 45, tzinfo=UTC).astimezone(NY)
    assert next_run(every, before, NY) == datetime(2026, 3, 8, 7, 15, tzinfo=UTC)


def test_descriptions_in_portuguese() -> None:
    assert (
        describe(parse_rule("once 2026-12-12 15:00"))
        == "uma vez, em 12/12/2026 às 15:00"
    )
    assert describe(parse_rule("daily 09:00")) == "todo dia às 09:00"
    assert describe(parse_rule("weekdays 08:30")) == "de segunda a sexta às 08:30"
    assert describe(parse_rule("weekly thu,mon 07:00")) == "toda seg e qui às 07:00"
    assert describe(parse_rule("every 30m")) == "a cada 30 min"


def test_parse_local() -> None:
    assert parse_local("2026-12-12 15:00", SP) == at("2026-12-12 15:00")
    assert parse_local("2026-12-12 7:05", SP).time() == time(7, 5)
    with pytest.raises(ValueError):
        parse_local("12/12/2026 15:00", SP)

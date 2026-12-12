import asyncio
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from neoson_core.engine.game import Item, Mission, plan_reminder
from neoson_core.engine.game_clock import GameClock
from neoson_core.engine.notifications import Quiet
from neoson_core.infrastructure.db import connect
from neoson_core.memory.game import SqliteGameStore
from neoson_core.memory.notifications import SqliteNotificationStore

ZONE = ZoneInfo("America/Sao_Paulo")
QUIET = Quiet(time(22), time(7))
SAT = date(2026, 12, 12)
run = asyncio.run


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=ZONE)


class Env:
    def __init__(self, tmp_path: Path, now: str = "2026-12-12 09:00") -> None:
        self.db = tmp_path / "neoson.db"
        self.store = SqliteGameStore(self.db)
        self.now = at(now)
        self.clock = GameClock(
            self.store,
            SqliteNotificationStore(self.db, ZONE, QUIET, 10),
            lambda: self.now,
            QUIET,
            time(21, 30),
            10,
        )
        self.setup = at("2026-12-01 08:00")

    def mission(self, name: str, kind: str, target: int, coins: int) -> Mission:
        return run(
            self.store.save_mission(
                Mission(0, name, kind, target, coins),  # type: ignore[arg-type]
                self.setup,
            )
        )

    def log(self, mission: Mission, day: str, minute: int | None = None) -> None:
        run(
            self.store.log_mission(
                mission.id, date.fromisoformat(day), minute, None, None, self.setup
            )
        )

    def learn(self, mission: Mission) -> None:
        for day in range(5, 10):
            self.log(mission, f"2026-12-{day:02d}", 600)

    def consume(self, name: str, price: int, day: str) -> None:
        item = run(self.store.save_item(Item(0, name, price), self.setup))
        run(
            self.store.consume(
                item.id, 1, date.fromisoformat(day), None, None, self.setup
            )
        )

    def tick(self) -> None:
        run(self.clock.tick())

    def sent(self, like: str = "%") -> list[tuple[str, str, str]]:
        with closing(connect(self.db)) as connection:
            rows = connection.execute(
                "SELECT channel, urgency, text FROM notifications"
                " WHERE text LIKE ? ORDER BY created_at",
                (like,),
            ).fetchall()
        return [tuple(row) for row in rows]

    def due_at(self, *missions: Mission) -> datetime:
        states = run(self.store.day_states(SAT))
        plans = [
            plan_reminder(s, SAT, QUIET, ZONE)
            for s in states
            if s.mission.id in {m.id for m in missions}
        ]
        return min(p for p in plans if p is not None)


def test_due_reminders_are_grouped_in_one_message(tmp_path: Path) -> None:
    env = Env(tmp_path)
    water = env.mission("Beber água", "main", 7, 10)
    calm = env.mission("Meditar", "side", 7, 20)
    env.learn(water)
    env.learn(calm)
    first = env.due_at(water, calm)
    env.now = first - timedelta(minutes=1)
    env.tick()
    assert env.sent("%Faltam%") == []  # ainda não venceu
    env.now = first
    env.tick()
    assert env.sent("%Faltam%") == [
        ("whatsapp", "normal", "🎮 Faltam hoje: Beber água, Meditar. Fez?")
    ]
    assert all(s.reminded_today for s in run(env.store.day_states(SAT)))
    env.tick()
    assert len(env.sent("%Faltam%")) == 1


def test_logged_mission_is_not_reminded(tmp_path: Path) -> None:
    env = Env(tmp_path)
    water = env.mission("Beber água", "main", 7, 10)
    env.learn(water)
    planned = env.due_at(water)
    env.log(water, "2026-12-12", 480)
    env.now = planned
    env.tick()
    assert env.sent("%Faltam%") == []


def test_sunday_close_sends_summary_and_charges_interest_once(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path, "2026-12-13 21:30")
    walk = env.mission("Caminhar", "main", 4, 30)
    env.log(walk, "2026-12-08")
    env.log(walk, "2026-12-09")
    env.consume("Pastel", 80, "2026-12-10")
    env.consume("Pizza", 60, "2026-12-10")
    env.tick()
    (_, urgency, text), *rest = env.sent("%Fechamento%")
    assert not rest and urgency == "normal"
    assert "🎮 Fechamento da semana de 07/12 a 13/12" in text
    assert "Caminhar: 2/4, +60" in text
    assert "Juros: 8" in text and "Saldo: -88" in text
    with closing(connect(env.db)) as connection:
        keys = [r[0] for r in connection.execute("SELECT dedup_key FROM notifications")]
    assert "game:close:2026-W50" in keys
    env.tick()
    assert len(env.sent("%Fechamento%")) == 1
    assert run(env.store.closed("2026-W50"))


def test_close_runs_late_once_after_downtime(tmp_path: Path) -> None:
    env = Env(tmp_path, "2026-12-14 08:00")
    walk = env.mission("Caminhar", "main", 4, 30)
    env.log(walk, "2026-12-08")
    env.log(walk, "2026-12-09")
    env.consume("Pastel", 80, "2026-12-10")
    env.consume("Pizza", 60, "2026-12-10")
    env.consume("Sorvete", 160, "2026-12-14")  # semana seguinte: fora dos juros da W50
    env.tick()
    (_, _, text), *rest = env.sent("%Fechamento%")
    assert not rest and text.startswith("(atrasado) ")
    assert "Juros: 8" in text and "Saldo: -88" in text
    assert "semana de 07/12 a 13/12" in text
    env.tick()
    assert len(env.sent("%Fechamento%")) == 1


def test_quiet_week_without_entries_sends_nothing(tmp_path: Path) -> None:
    env = Env(tmp_path, "2026-12-13 21:30")
    env.tick()
    assert env.sent("%Fechamento%") == []
    assert run(env.store.closed("2026-W50"))


def test_full_daily_limit_drops_the_reminder_instead_of_postponing_it(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path)
    notes = SqliteNotificationStore(env.db, ZONE, QUIET, 1)
    env.clock = GameClock(env.store, notes, lambda: env.now, QUIET, time(21, 30), 10)
    water = env.mission("Beber água", "main", 7, 10)
    env.learn(water)
    run(notes.create("whatsapp", "outra", "normal", at("2026-12-12 08:00")))
    env.now = env.due_at(water)
    env.tick()
    assert env.sent("%Faltam%") == []


def test_first_run_with_only_current_week_activity_sends_no_close(
    tmp_path: Path,
) -> None:
    env = Env(tmp_path, "2026-12-12 15:00")
    walk = env.mission("Caminhar", "main", 4, 30)
    env.log(walk, "2026-12-12")
    env.tick()
    assert env.sent("%Fechamento%") == []
    assert run(env.store.closed("2026-W49"))

from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import mysql.connector

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import database, economy_daily
from core.economy_daily import compute_claim, reward_for

TODAY = date(2026, 12, 22)


def test_streak_grows_daily_resets_after_a_gap_and_caps_the_bonus():
    assert compute_claim(None, 0, TODAY, base=10, bonus=5, max_days=3) == (1, 10)
    assert compute_claim(TODAY - timedelta(days=1), 1, TODAY, base=10, bonus=5, max_days=3) == (2, 15)
    assert compute_claim(TODAY - timedelta(days=1), 2, TODAY, base=10, bonus=5, max_days=3) == (3, 20)
    assert compute_claim(TODAY - timedelta(days=1), 9, TODAY, base=10, bonus=5, max_days=3) == (10, 20)
    assert compute_claim(TODAY - timedelta(days=2), 9, TODAY, base=10, bonus=5, max_days=3) == (1, 10)
    assert compute_claim(TODAY, 4, TODAY, base=10, bonus=5, max_days=3) is None
    assert reward_for(1, base=10, bonus=0, max_days=7) == 10


class Cursor:
    def __init__(self, config, claim=None, insert_error=None):
        self.results = [config, claim]
        self.insert_error, self.calls = insert_error, []

    def execute(self, query, params=()):
        self.calls.append((" ".join(query.split()), params))
        if self.insert_error and query.strip().startswith("INSERT INTO economy_daily_claims"):
            raise self.insert_error

    def fetchone(self):
        return self.results.pop(0) if self.results else None


class Ctx:
    def __init__(self, cursor):
        self.cursor = cursor

    def __enter__(self):
        return self.cursor

    def __exit__(self, *exc):
        return False


def _run(monkeypatch, cursor):
    credited = []
    monkeypatch.setattr(database, "pooled_connection", lambda *a, **k: Ctx(cursor))
    monkeypatch.setattr(database, "includeUser", lambda member, guild_id: 99)
    monkeypatch.setattr(database, "_adjust_user_balance_by_user_id",
                        lambda cur, guild_id, user_id, delta: credited.append(delta) or delta)
    member = SimpleNamespace(id=555)
    return economy_daily.claim_daily(1, member, TODAY), credited


CONFIG = {"daily_reward_coins": 10, "daily_streak_bonus": 5, "daily_streak_max_days": 7}


def test_first_claim_inserts_and_credits_once(monkeypatch):
    cursor = Cursor(CONFIG, None)
    outcome, credited = _run(monkeypatch, cursor)
    assert outcome.status == "claimed" and outcome.reward == 10 and outcome.streak == 1 and outcome.next_reward == 15
    assert credited == [10]
    assert any(q.startswith("SELECT last_claim_date") and q.endswith("FOR UPDATE") for q, _ in cursor.calls)


def test_consecutive_day_updates_the_streak(monkeypatch):
    cursor = Cursor(CONFIG, {"last_claim_date": TODAY - timedelta(days=1), "streak_days": 3,
                             "best_streak_days": 5, "total_claims": 8})
    outcome, credited = _run(monkeypatch, cursor)
    assert (outcome.status, outcome.reward, outcome.streak, outcome.best_streak) == ("claimed", 25, 4, 5)
    assert credited == [25]


def test_second_claim_same_day_pays_nothing(monkeypatch):
    cursor = Cursor(CONFIG, {"last_claim_date": TODAY, "streak_days": 2, "best_streak_days": 2, "total_claims": 2})
    outcome, credited = _run(monkeypatch, cursor)
    assert outcome.status == "already" and outcome.next_reward == 20
    assert credited == []


def test_simultaneous_first_claim_loses_on_primary_key_before_paying(monkeypatch):
    cursor = Cursor(CONFIG, None, insert_error=mysql.connector.IntegrityError(msg="Duplicate entry", errno=1062))
    outcome, credited = _run(monkeypatch, cursor)
    assert outcome.status == "already" and credited == []


def test_disabled_and_before_migration(monkeypatch):
    outcome, credited = _run(monkeypatch, Cursor({"daily_reward_coins": 0}))
    assert outcome.status == "disabled" and credited == []

    class Missing(Cursor):
        def execute(self, query, params=()):
            raise mysql.connector.ProgrammingError(msg="Unknown column 'daily_reward_coins'", errno=1054)

    outcome, credited = _run(monkeypatch, Missing(None))
    assert outcome.status == "unavailable"

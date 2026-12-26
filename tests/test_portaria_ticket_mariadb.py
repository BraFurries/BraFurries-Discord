"""Portaria ticket queries against the Database-owned schema on a disposable MariaDB (CI only)."""
import os

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("BRF_LEVEL_REWARDS_MARIADB") != "true",
                                reason="requires the disposable MariaDB of the CI job")
GUILD, OTHER_GUILD, USER, STAFF, BOT, CHANNEL = 880000000000000002, 880000000000000003, 777, 9, 1, 555
REASON = "Saiu do servidor antes do fim da análise."


@pytest.fixture
def db():
    from core.database import pooled_connection

    def run(sql, params=()):
        with pooled_connection() as cursor:
            cursor.execute(sql, params)
            return cursor.fetchall() if cursor.with_rows else cursor.lastrowid

    for table in ("portaria_clarification_tickets", "form_decisions", "form_submissions"):
        run(f"DELETE FROM {table}")
    for guild in (GUILD, OTHER_GUILD):
        if not run("SELECT guild_id FROM community_discord WHERE guild_id = %s", (guild,)):
            community = run("INSERT INTO communities (name) VALUES ('Synthetic portaria')")
            run("INSERT INTO community_discord (community_id, guild_id, name, active) VALUES (%s, %s, 'g', 1)",
                (community, guild))
    return run


@pytest.fixture
def form(db):
    flow = db("INSERT INTO form_flows (name, type, target_channel_id) VALUES ('Portaria', 'portaria', 99)")

    def create(guild=GUILD):
        return db("INSERT INTO form_submissions (flow_id, user_id, guild_id, channel_id, message_id) "
                  "VALUES (%s, %s, %s, 99, 44)", (flow, USER, guild))
    return create


def ticket(db, submission, status, channel=CHANNEL, age="0 MINUTE"):
    return db(
        "INSERT INTO portaria_clarification_tickets (community_id, guild_id, submission_id, applicant_discord_user_id,"
        " requested_by_discord_user_id, reason, status, discord_channel_id, opening_attempted_at) "
        "SELECT community_id, guild_id, %s, %s, %s, 'Motivo suficiente', %s, %s, "
        f"UTC_TIMESTAMP(6) - INTERVAL {age} FROM community_discord WHERE guild_id = %s",
        (submission, USER, STAFF, status, channel, GUILD))


def test_departure_closes_the_ticket_and_frees_the_decision(db, form):
    from core import database, portaria_clarification_store as store

    submission, elsewhere = form(), form(OTHER_GUILD)
    opened = ticket(db, submission, "OPEN")
    assert [item["id"] for item in store.list_pending_forms(GUILD, USER)] == [submission]
    assert store.form_ticket(submission, GUILD)["status"] == "OPEN"
    assert store.form_ticket(submission, OTHER_GUILD) is None
    assert store.form_ticket(elsewhere, OTHER_GUILD) is None
    assert store.ticket_by_channel(GUILD, CHANNEL)["id"] == opened
    assert store.ticket_by_channel(OTHER_GUILD, CHANNEL) is None
    with pytest.raises(ValueError, match="Encerre o ticket"):
        database.record_form_decision(submission, "rejected", BOT)

    assert not store.claim_automatic_close(opened, OTHER_GUILD, BOT, REASON)
    assert store.claim_automatic_close(opened, GUILD, BOT, REASON)
    assert not store.claim_automatic_close(opened, GUILD, BOT, REASON)  # Already leased.
    assert store.mark_closed(opened, GUILD, BOT, REASON)
    closed = store.form_ticket(submission, GUILD)
    assert (closed["status"], closed["closed_by_discord_user_id"]) == ("CLOSED", BOT)

    database.record_form_decision(submission, "rejected", BOT)
    assert store.list_pending_forms(GUILD, USER) == []
    assert [item["id"] for item in store.list_pending_forms(OTHER_GUILD, USER)] == [elsewhere]


@pytest.mark.parametrize("status,age,released", [
    ("REQUESTED", "0 MINUTE", True), ("OPENING", "1 MINUTE", False), ("OPENING", "11 MINUTE", True)])
def test_request_without_a_channel_only_waits_for_a_creation_in_progress(db, form, status, age, released):
    from core import portaria_clarification_store as store

    submission = form()
    ticket(db, submission, status, channel=None, age=age)
    store.release_unopened_ticket(GUILD, USER)
    assert store.has_active_ticket(submission, GUILD) is not released


def test_unfinished_ticket_comes_before_an_older_closed_one(db, form):
    from core import portaria_clarification_store as store

    submission = form()
    first = ticket(db, submission, "OPEN")
    store.claim_automatic_close(first, GUILD, BOT, REASON)
    store.mark_closed(first, GUILD, BOT, REASON)
    second = ticket(db, submission, "FAILED", channel=556)
    assert store.form_ticket(submission, GUILD)["id"] == second
    assert store.claim_automatic_close(second, GUILD, BOT, REASON)

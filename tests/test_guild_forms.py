"""Configurable forms: Discord and database doubles only."""
import asyncio
import importlib
import json
import logging
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import pytest
from aiohttp.test_utils import make_mocked_request

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import guild_forms
    from core.guild_forms import FormRefusal
    from cogs.guild_forms import GuildFormsCog
    from message_services.bot_status_api import BotStatusApi

QUESTIONS = [
    {"id": "q1", "type": "SHORT", "label": "Nome", "required": True},
    {"id": "q2", "type": "LONG", "label": "Conte mais", "hint": "Sem pressa", "required": False},
    {"id": "q3", "type": "CHOICE", "label": "Dias", "required": True, "options": ["Sábado", "Domingo", "Segunda"], "maxChoices": 2},
]


def form(**overrides):
    return {
        "id": 5, "guild_id": 555, "title": "Inscrição", "description": None, "button_label": "Responder", "channel_id": 777,
        "message_id": 888, "responses_channel_id": 779, "review": 1, "required_role_id": None, "submit_limit": "NONE",
        "cooldown_hours": None, "closes_at": None, "status": "OPEN", "archived_at": None, "ended": 0, **overrides,
    }


def response(**overrides):
    return {
        "id": 9, "title": "Inscrição", "status": "PENDING", "discord_user_id": 42, "decided_by_discord_id": None,
        "answers_json": json.dumps({"q1": ["Bia"], "q2": [], "q3": ["Sábado", "Domingo"]}), "questions_json": json.dumps(QUESTIONS),
        "decision_reason": None, "created_at": datetime(2026, 12, 22, 18), "community_id": 3, "responses_channel_id": 779,
        "approved_role_id": 66, "posted_channel_id": None, "posted_message_id": None, **overrides,
    }


def sent(q1="Bia", q3=("0",)):
    return [
        {"type": 18, "id": 1, "component": {"type": 4, "custom_id": "q1", "value": q1}},
        {"type": 18, "id": 3, "component": {"type": 4, "custom_id": "q2", "value": ""}},
        {"type": 18, "id": 5, "component": {"type": 3, "custom_id": "q3", "values": list(q3)}},
    ]


def member(*role_ids):
    return SimpleNamespace(id=42, roles=[SimpleNamespace(id=item) for item in role_ids])


class Cursor:
    lastrowid = 9

    def __init__(self, *rows):
        self.rows = list(rows)
        self.executed = []

    def execute(self, query, params=None):
        self.executed.append((" ".join(query.split()), params))

    def fetchone(self):
        return self.rows.pop(0)

    def ran(self, text):
        return [params for query, params in self.executed if text in query]


@contextmanager
def db(cursor):
    @contextmanager
    def connection(*_):
        yield cursor

    # Other suites reload core.database: always patch the module an import finds now.
    with patch("mysql.connector.pooling.MySQLConnectionPool"):
        database = importlib.import_module("core.database")
    with patch.object(database, "pooled_connection", connection), patch.object(database, "includeUser", return_value=7):
        yield


def version():
    return {"id": 31, "questions_json": json.dumps(QUESTIONS)}


def test_modal_wraps_texts_and_lists_in_labels():
    with db(Cursor(form(), version())):
        modal = guild_forms.open_form(555, 5, member())
    payload = modal.to_dict()
    assert payload["custom_id"] == "guild-form:send:31"
    assert modal.is_finished()  # discord.py must not keep it in memory
    short, long, choice = payload["components"]
    assert (short["type"], short["label"], short["component"]["style"]) == (18, "Nome", 1)
    assert (long["description"], long["component"]["style"], long["component"]["required"]) == ("Sem pressa", 2, False)
    assert choice["component"]["type"] == 3
    assert (choice["component"]["min_values"], choice["component"]["max_values"]) == (1, 2)
    assert choice["component"]["options"][1] == {"label": "Domingo", "value": "1"}


@pytest.mark.parametrize("state", [
    None, form(status="CLOSED"), form(status="DRAFT"), form(ended=1), form(archived_at=datetime(2026, 1, 1))])
def test_closed_form_neither_opens_nor_records(state):
    with db(Cursor(state)), pytest.raises(FormRefusal, match="não está recebendo"):
        guild_forms.open_form(555, 5, member())
    cursor = Cursor(state)
    with db(cursor), pytest.raises(FormRefusal):
        guild_forms.submit_form(555, 31, member(), 1000, sent())
    assert not cursor.ran("INSERT INTO guild_form_responses")


def test_submission_locks_the_form_of_this_guild_and_records_the_answers():
    cursor = Cursor(form(), None, version())
    with db(cursor):
        assert guild_forms.submit_form(555, 31, member(), 1000, sent(" Bia ", ("0", "2"))) == 9
    query, params = cursor.executed[0]
    assert "FOR UPDATE" in query and "f.guild_id=%s" in query and params == (555, 31)
    saved = cursor.ran("INSERT INTO guild_form_responses")[0]
    assert saved[:5] == (5, 31, 7, 42, 1000)
    assert json.loads(saved[5]) == {"q1": ["Bia"], "q2": [], "q3": ["Sábado", "Segunda"]}
    assert saved[6] == "PENDING"


def test_repeated_interaction_returns_the_same_response():
    cursor = Cursor(form(), {"id": 4})
    with db(cursor):
        assert guild_forms.submit_form(555, 31, member(), 1000, sent()) == 4
    assert not cursor.ran("INSERT INTO guild_form_responses")


@pytest.mark.parametrize("rules,row,text", [
    ({"required_role_id": 12}, None, "ter o cargo"),
    ({"submit_limit": "ONCE"}, {"last_at": datetime(2026, 1, 1), "next_at": datetime(2026, 1, 1), "waiting": 0}, "já respondeu"),
    ({"submit_limit": "COOLDOWN", "cooldown_hours": 24},
     {"last_at": datetime(2026, 1, 1), "next_at": datetime(2026, 1, 2), "waiting": 1}, "responder de novo"),
])
def test_rules_are_checked_before_writing_and_again_when_sending(rules, row, text):
    with db(Cursor(form(**rules), row)), pytest.raises(FormRefusal, match=text):
        guild_forms.open_form(555, 5, member())
    with db(Cursor(form(**rules), None, row)), pytest.raises(FormRefusal, match=text):
        guild_forms.submit_form(555, 31, member(), 1000, sent())


def test_finished_cooldown_and_required_role_let_the_person_in():
    row = {"last_at": datetime(2026, 1, 1), "next_at": datetime(2026, 1, 2), "waiting": 0}
    with db(Cursor(form(required_role_id=12, submit_limit="COOLDOWN", cooldown_hours=24), row, version())):
        assert guild_forms.open_form(555, 5, member(12))


@pytest.mark.parametrize("components", [sent("   "), sent(q3=()), sent(q3=("7",)), sent(q3=("0", "1", "2")), None, ["x"]])
def test_invalid_answers_are_refused(components):
    with pytest.raises(FormRefusal):
        guild_forms.read_answers(QUESTIONS, components)


def test_longest_response_fits_in_discord():
    questions = [{"id": f"q{i}", "type": "LONG", "label": "P" * 45, "required": True} for i in range(5)]
    answers = {question["id"]: ["x" * 2000] for question in questions}

    async def render():
        return guild_forms.render_response(555, response(
            title="T" * 45, questions_json=json.dumps(questions), answers_json=json.dumps(answers), decision_reason="m" * 500,
            status="REJECTED", decided_by_discord_id=1))
    embed, view = asyncio.run(render())
    assert len(embed) <= 6000
    assert all(len(field.value) <= 1024 for field in embed.fields)
    assert view.children[0].url == "https://coddy.brafurries.com.br/servidores/3/555/forms"


def channel():
    message = Mock(edit=AsyncMock(), delete=AsyncMock())
    item = Mock(id=779, type=discord.ChannelType.text, send=AsyncMock(return_value=SimpleNamespace(id=999)))
    item.permissions_for.return_value = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
    item.get_partial_message.return_value = message
    return item, message


def guild(target=None, person=None, role=None):
    result = Mock(id=555, me=object())
    result.name = "Servidor"
    result.get_channel.return_value = target
    result.get_member.return_value = person
    result.get_role.return_value = role
    return result


def not_found():
    return discord.NotFound(Mock(status=404, reason="x"), "x")


def test_publishing_again_updates_the_message_or_replaces_a_deleted_one():
    target, message = channel()
    with db(Cursor(form(status="PUBLISHING"))):
        assert asyncio.run(guild_forms.publish_form(guild(target, object()), 42, 5)) == {"messageId": "888"}
    target.send.assert_not_awaited()
    message.edit.side_effect = not_found()
    with db(Cursor(form(status="PUBLISHING"))):
        assert asyncio.run(guild_forms.publish_form(guild(target, object()), 42, 5)) == {"messageId": "999"}


def test_withdrawing_a_message_already_gone_is_success():
    target, message = channel()
    message.delete.side_effect = not_found()
    with db(Cursor(form())):
        asyncio.run(guild_forms.withdraw_form(guild(target), 5))


def test_new_response_is_posted_once_without_mentions():
    target, _ = channel()
    cursor = Cursor(response())
    with db(cursor):
        assert asyncio.run(guild_forms.post_response(guild(target), 9))
    assert target.send.await_args.kwargs["allowed_mentions"].to_dict() == {"parse": []}
    assert cursor.ran("UPDATE guild_form_responses") == [(779, 999, 9)]
    with db(Cursor(response(posted_message_id=1))):
        assert not asyncio.run(guild_forms.post_response(guild(target), 9))


def test_role_is_given_only_when_approved_and_still_safe():
    role = object()
    person = Mock(roles=[], add_roles=AsyncMock())
    server = guild(person=person, role=role)
    with patch.object(guild_forms, "validate_role_for_auto_join", return_value=None) as check:
        with db(Cursor(response(status="APPROVED"))):
            assert asyncio.run(guild_forms.grant_response_role(server, 9)) == {"granted": True}
        person.add_roles.assert_awaited_once()
        with db(Cursor(response())), pytest.raises(ValueError):
            asyncio.run(guild_forms.grant_response_role(server, 9))
        check.return_value = "sensitive_permissions"
        with db(Cursor(response(status="APPROVED"))), pytest.raises(LookupError, match="role_not_grantable"):
            asyncio.run(guild_forms.grant_response_role(server, 9))
    person.add_roles.assert_awaited_once()


def test_closed_dm_is_reported():
    person = Mock(send=AsyncMock(side_effect=discord.Forbidden(Mock(status=403, reason="x"), "x")))
    with db(Cursor(response(status="REJECTED"))), pytest.raises(LookupError, match="dm_closed"):
        asyncio.run(guild_forms.notify_decision(guild(person=person), 9))


def interaction(kind, custom_id, **data):
    return SimpleNamespace(
        id=1000, type=kind, data={"custom_id": custom_id, **data}, guild=SimpleNamespace(id=555), user=Mock(spec=discord.Member),
        response=Mock(send_modal=AsyncMock(), send_message=AsyncMock(), defer=AsyncMock()), followup=Mock(send=AsyncMock()))


def test_clicks_of_other_features_are_ignored():
    cog = GuildFormsCog(Mock())
    for custom_id in ("form_flow:5", "raffle:join:5", "guild-form:open:x", "guild-form:send:5"):
        click = interaction(discord.InteractionType.component, custom_id)
        asyncio.run(cog.on_interaction(click))
        click.response.send_modal.assert_not_awaited()
        click.response.defer.assert_not_awaited()


def test_response_is_confirmed_even_when_the_channel_fails():
    click = interaction(discord.InteractionType.modal_submit, "guild-form:send:31", components=sent())
    with patch("cogs.guild_forms.submit_form", return_value=9) as submit, \
            patch("cogs.guild_forms.post_response", AsyncMock(side_effect=PermissionError("bot_cannot_send"))):
        asyncio.run(GuildFormsCog(Mock()).on_interaction(click))
    assert submit.call_args.args[1] == 31
    assert "Resposta enviada" in click.followup.send.await_args.args[0]


def test_failures_never_log_answers(caplog):
    click = interaction(discord.InteractionType.modal_submit, "guild-form:send:31", components=sent("segredo"))
    with caplog.at_level(logging.DEBUG), patch("cogs.guild_forms.submit_form", side_effect=RuntimeError("segredo")):
        asyncio.run(GuildFormsCog(Mock()).on_interaction(click))
    assert "segredo" not in caplog.text
    assert "Não consegui salvar" in click.followup.send.await_args.args[0]


@pytest.mark.parametrize("token,failure,status,code", [
    ("t", LookupError("dm_closed"), 404, "dm_closed"), ("t", None, 200, None),
    ("", None, 503, "operation_auth_not_configured")])
def test_effect_route(token, failure, status, code):
    bot = Mock()
    bot.is_ready.return_value = True
    api = BotStatusApi(bot, "127.0.0.1", 8080, token=token, initialized_getter=lambda: True)
    request = make_mocked_request(
        "POST", "/x", match_info={"guild_id": "555", "response_id": "9", "effect": "notice"})
    with patch("message_services.bot_status_api.notify_decision", AsyncMock(return_value={"notified": True}, side_effect=failure)):
        result = asyncio.run(api._handle_form_response_effect(request))
    assert result.status == status
    if code:
        assert json.loads(result.body)["error"] == code


def test_library_delivers_submissions_with_lists_to_the_cog():
    """discord.py 2.3 does not know labels; it must still dispatch the raw data."""
    async def receive():
        client = discord.Client(intents=discord.Intents.none())
        received = []
        client._connection.dispatch = lambda name, *args: received.append((name, *args))
        client._connection.parse_interaction_create({
            "id": "1000", "application_id": "1", "type": 5, "token": "x", "version": 1, "guild_id": "555", "channel_id": "777",
            "channel": {"id": "777", "type": 0, "name": "geral", "position": 0}, "user": {"id": "42", "username": "bia", "discriminator": "0", "avatar": None},
            "data": {"custom_id": "guild-form:send:31", "components": sent()}})
        return received
    (name, item), = asyncio.run(receive())
    assert name == "interaction" and item.type is discord.InteractionType.modal_submit
    assert guild_forms.read_answers(QUESTIONS, item.data["components"])["q3"] == ["Sábado"]

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pytest

with patch("mysql.connector.pooling.MySQLConnectionPool"):
    from core import role_panels


def _panel(style="BUTTONS", max_choices=None, **extra):
    return {
        "id": 7, "guild_id": 9, "channel_id": 5, "message_id": None, "title": "Cores", "description": "Para o seu perfil",
        "style": style, "max_choices": max_choices, "required_role_id": None, "required_min_level": None,
        "desired_revision": 3, "deleted_at": None,
        "options": [
            {"role_id": 10, "label": "Roxo", "description": None, "emoji": "🟣"},
            {"role_id": 11, "label": "Azul", "description": "Calmo", "emoji": None},
            {"role_id": 12, "label": "Verde", "description": None, "emoji": None},
        ],
        **extra,
    }


# ------------------------------------------------------------------ rules

def test_buttons_toggle_and_respect_the_limit():
    assert role_panels.plan_button(_panel(), set(), 10) == role_panels.Change([10], [])
    assert role_panels.plan_button(_panel(), {10}, 10) == role_panels.Change([], [10])
    # Only one: picking another swaps.
    assert role_panels.plan_button(_panel(max_choices=1), {10, 99}, 11) == role_panels.Change([11], [10])
    # Up to two: a third is refused until one is removed.
    full = role_panels.plan_button(_panel(max_choices=2), {10, 11}, 12)
    assert full.refused and "2 cargos" in full.refused
    assert role_panels.plan_button(_panel(), set(), 55).refused == "Esta opção não existe mais no painel."


def test_select_is_the_whole_choice_for_the_panel():
    # Roles outside the panel (99) are never touched.
    assert role_panels.plan_select(_panel(), {10, 99}, [11, 12]) == role_panels.Change([11, 12], [10])
    assert role_panels.plan_select(_panel(), {10, 11}, []) == role_panels.Change([], [10, 11])
    assert role_panels.plan_select(_panel(max_choices=1), set(), [10, 11]).refused == "Escolha no máximo 1."
    assert role_panels.plan_select(_panel(), set(), [55]) == role_panels.Change([], [])


def test_requirements():
    panel = _panel(required_role_id=50, required_min_level=5)
    assert role_panels.missing_requirements(panel, {50}, 5) == []
    assert role_panels.missing_requirements(panel, set(), 2) == ["ter o cargo <@&50>", "estar no nível 5 (você está no 2)"]


@pytest.mark.parametrize("custom_id, parsed", [
    ("rolepanel:7:10", (7, "10")),
    ("rolepanel:7:select", (7, "select")),
    ("rolepanel:x:10", None),
    ("rolepanel:7", None),
    ("form_open:7", None),
    ("", None),
])
def test_custom_ids(custom_id, parsed):
    assert role_panels.parse_custom_id(custom_id) == parsed


# ------------------------------------------------------------------ message

def _render(panel):
    """discord.ui.View needs a running loop (publish() always runs inside one)."""

    async def run():
        return role_panels.render(panel)

    return asyncio.run(run())


def test_buttons_message():
    embed, view = _render(_panel(max_choices=1, required_role_id=50, required_min_level=5))
    assert embed.title == "Cores"
    assert "Escolha um. Escolher outro troca o atual. Clique de novo para tirar." in embed.description
    assert embed.fields[0].value == "cargo <@&50> e nível 5"
    assert [item.custom_id for item in view.children] == ["rolepanel:7:10", "rolepanel:7:11", "rolepanel:7:12"]
    assert str(view.children[0].emoji) == "🟣"


def test_select_message_limits_the_menu():
    _, view = _render(_panel(style="SELECT", max_choices=2))
    menu = view.children[0]
    assert menu.custom_id == "rolepanel:7:select"
    assert (menu.min_values, menu.max_values) == (0, 2)
    assert [option.value for option in menu.options] == ["10", "11", "12"]
    _, view = _render(_panel(style="SELECT"))
    assert view.children[0].max_values == 3


def test_twenty_five_buttons_fit_in_five_rows():
    panel = _panel()
    panel["options"] = [{"role_id": 100 + i, "label": f"C{i}", "description": None, "emoji": None} for i in range(25)]
    _, view = _render(panel)
    assert len(view.children) == 25 and view.children[-1].row == 4


# ------------------------------------------------------------------ publishing

def _guild(channel):
    perms = SimpleNamespace(view_channel=True, send_messages=True, embed_links=True)
    channel.permissions_for = lambda member: perms
    return SimpleNamespace(me=object(), get_channel=lambda channel_id: channel)


class Channel(discord.TextChannel):
    """A TextChannel shell without a real Discord state."""

    def __init__(self, existing=None, missing=False):
        self.sent = []
        self.existing = existing
        self.missing = missing

    async def send(self, **kwargs):
        self.sent.append(kwargs)
        return SimpleNamespace(id=555)

    def get_partial_message(self, message_id):
        partial = MagicMock()
        if self.missing:
            partial.edit = AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason="x"), "x"))
        else:
            partial.edit = AsyncMock(return_value=SimpleNamespace(id=message_id))
        partial.delete = AsyncMock()
        self.existing = partial
        return partial


def _publish(monkeypatch, panel, channel):
    finished = []
    monkeypatch.setattr(role_panels, "load_panel", lambda panel_id: panel)
    monkeypatch.setattr(role_panels, "_finish", lambda p, message_id, error: finished.append((message_id, error)))
    bot = SimpleNamespace(get_guild=lambda guild_id: _guild(channel))
    asyncio.run(role_panels.publish(bot, 7))
    return finished


def test_publishes_a_new_panel(monkeypatch):
    channel = Channel()
    assert _publish(monkeypatch, _panel(), channel) == [(555, None)]
    assert channel.sent[0]["embed"].title == "Cores"


def test_edits_in_place_and_reposts_when_deleted_in_discord(monkeypatch):
    channel = Channel()
    assert _publish(monkeypatch, _panel(message_id=444), channel) == [(444, None)]
    assert not channel.sent
    channel = Channel(missing=True)
    assert _publish(monkeypatch, _panel(message_id=444), channel) == [(555, None)]


def test_removed_panel_deletes_only_its_message(monkeypatch):
    channel = Channel()
    assert _publish(monkeypatch, _panel(message_id=444, deleted_at="2026-12-23"), channel) == [(None, None)]
    channel.existing.delete.assert_awaited_once()
    assert not channel.sent


def test_missing_channel_or_permissions_are_reported(monkeypatch):
    finished = []
    monkeypatch.setattr(role_panels, "load_panel", lambda panel_id: _panel())
    monkeypatch.setattr(role_panels, "_finish", lambda p, message_id, error: finished.append(error))
    bot = SimpleNamespace(get_guild=lambda guild_id: SimpleNamespace(me=object(), get_channel=lambda channel_id: None))
    asyncio.run(role_panels.publish(bot, 7))
    assert finished == ["Canal não encontrado"]


# ------------------------------------------------------------------ clicks

class Role:
    def __init__(self, role_id, position=1):
        self.id = role_id
        self.position = position
        self.managed = False

    def __ge__(self, other):
        return self.position >= other.position


def _click(monkeypatch, panel, member_roles, target, values=None, level=0):
    monkeypatch.setattr(role_panels, "load_panel", lambda panel_id: panel)
    monkeypatch.setattr(role_panels, "_member_level", lambda guild_id, member: level)
    roles = {role_id: Role(role_id) for role_id in (10, 11, 12, 50)}
    me = SimpleNamespace(guild_permissions=SimpleNamespace(manage_roles=True), top_role=Role(0, position=10))
    guild = SimpleNamespace(id=9, me=me, get_role=lambda role_id: roles.get(role_id))
    member = MagicMock(spec=discord.Member)
    member.roles = [roles[role_id] for role_id in member_roles]
    member.add_roles = AsyncMock()
    member.remove_roles = AsyncMock()
    interaction = SimpleNamespace(
        guild=guild, user=member, data={"values": values or []},
        response=SimpleNamespace(defer=AsyncMock()), followup=SimpleNamespace(send=AsyncMock()),
    )
    asyncio.run(role_panels.handle(interaction, 7, target))
    return member, interaction.followup.send.await_args.args[0]


def test_click_swaps_in_a_one_choice_panel(monkeypatch):
    member, reply = _click(monkeypatch, _panel(max_choices=1), [10], "11")
    member.remove_roles.assert_awaited_once()
    member.add_roles.assert_awaited_once()
    assert reply == "Agora você tem <@&11>. Tirei <@&10>."


def test_click_respects_requirements(monkeypatch):
    member, reply = _click(monkeypatch, _panel(required_role_id=50, required_min_level=5), [], "10", level=2)
    member.add_roles.assert_not_awaited()
    assert reply.startswith("Para usar este painel, você precisa ter o cargo <@&50> e estar no nível 5")
    member, reply = _click(monkeypatch, _panel(required_role_id=50, required_min_level=5), [50], "10", level=6)
    assert reply == "Agora você tem <@&10>."


def test_select_applies_the_menu(monkeypatch):
    member, reply = _click(monkeypatch, _panel(style="SELECT"), [10], "select", values=["11", "12"])
    assert reply == "Agora você tem <@&11>, <@&12>. Tirei <@&10>."


def test_removed_panel_and_unusable_roles(monkeypatch):
    _, reply = _click(monkeypatch, _panel(deleted_at="x"), [], "10")
    assert reply == "Este painel não está mais ativo."
    panel = _panel()
    panel["options"].append({"role_id": 13, "label": "Sumiu", "description": None, "emoji": None})
    member, reply = _click(monkeypatch, panel, [], "13")
    member.add_roles.assert_not_awaited()
    assert "não consegue mexer" in reply

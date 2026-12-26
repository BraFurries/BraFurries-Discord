import asyncio
from types import SimpleNamespace

import discord
import pytest

from core import antispam
from core.antispam import Entry, Settings, Tracker

GUILD = 1000


def settings(**overrides) -> Settings:
    values = dict(guild_id=GUILD, flood=(5, 5), repeat=(3, 60), mentions_max=6, invites=True,
                  timeout_minutes=10, escalate=True)
    values.update(overrides)
    return Settings(**values)


def row(**overrides):
    values = dict(id=1, guild_id=GUILD, enabled=1, flood_enabled=1, flood_messages=6, flood_seconds=5,
                  repeat_enabled=1, repeat_messages=3, repeat_seconds=60, mentions_enabled=1, mentions_max=6,
                  invites_enabled=0, timeout_minutes=10, escalate=1)
    values.update(overrides)
    return values


def test_settings_from_row_reads_detections_and_exemptions():
    s = antispam.settings_from_row(row(), [
        {"kind": "ROLE", "value": "11"}, {"kind": "CHANNEL", "value": "22"}, {"kind": "INVITE", "value": "abc"},
    ], [33])
    assert s.flood == (6, 5) and s.repeat == (3, 60) and s.mentions_max == 6 and not s.invites
    assert s.exempt_roles == {11} and s.exempt_channels == {22} and s.allowed_invites == {"abc"}
    assert s.staff_roles == {33} and s.window == 60


def test_settings_off_when_disabled_or_without_detections():
    assert antispam.settings_from_row(row(enabled=0), [], []) is None
    assert antispam.settings_from_row(
        row(flood_enabled=0, repeat_enabled=0, mentions_enabled=0, invites_enabled=0), [], []) is None
    assert antispam.settings_from_row(None, [], []) is None


def test_settings_cache_reuses_until_ttl_and_keeps_last_value_on_error():
    clock = [0.0]
    calls = []

    def loader(guild):
        calls.append(guild)
        if len(calls) == 2:
            raise RuntimeError("db down")
        return "S"

    cache = antispam.SettingsCache(loader, ttl=60, clock=lambda: clock[0])
    assert cache.get(1) == "S" and cache.get(1) == "S" and len(calls) == 1
    clock[0] = 61
    assert cache.get(1) == "S" and len(calls) == 2  # failure keeps the previous state
    clock[0] = 200
    assert cache.get(1) == "S" and len(calls) == 3


def test_flood_triggers_at_count_within_seconds_and_returns_all_messages():
    tracker, s = Tracker(), settings(flood=(4, 5), repeat=None)
    for i in range(3):
        assert tracker.observe(s, 7, Entry(i * 1.0, 50 + i, 100 + i, None)) is None
    hit = tracker.observe(s, 7, Entry(3.0, 60, 200, None))
    assert hit.kind == "FLOOD"
    assert hit.messages == [(50, 100), (51, 101), (52, 102), (60, 200)]


def test_flood_ignores_slow_chat_and_other_people():
    tracker, s = Tracker(), settings(flood=(3, 5), repeat=None)
    for i in range(10):
        assert tracker.observe(s, 7, Entry(i * 3.0, 1, i, None)) is None
    assert tracker.observe(s, 8, Entry(30.0, 1, 99, None)) is None
    assert tracker.observe(s, 9, Entry(30.1, 1, 98, None)) is None


def test_repeat_detects_same_text_across_channels():
    tracker, s = Tracker(), settings(flood=None, repeat=(3, 60))
    key = antispam.repeat_key("Ganhe Nitro grátis https://x.y", [])
    other = antispam.repeat_key("outra conversa qualquer", [])
    assert tracker.observe(s, 7, Entry(0, 1, 1, key)) is None
    assert tracker.observe(s, 7, Entry(10, 2, 2, other)) is None
    assert tracker.observe(s, 7, Entry(20, 2, 3, key)) is None
    hit = tracker.observe(s, 7, Entry(30, 3, 4, key))
    assert hit.kind == "REPEAT" and hit.messages == [(1, 1), (2, 3), (3, 4)]


def test_repeat_respects_window():
    tracker, s = Tracker(), settings(flood=None, repeat=(2, 10))
    key = antispam.repeat_key("mensagem repetida", [])
    assert tracker.observe(s, 7, Entry(0, 1, 1, key)) is None
    assert tracker.observe(s, 7, Entry(11, 1, 2, key)) is None


def test_repeat_key_normalizes_and_skips_short_chatter():
    assert antispam.repeat_key("oi", []) is None
    assert antispam.repeat_key("kkk", []) is None
    assert antispam.repeat_key("oi", [("a.png", 10)]) is not None
    assert antispam.repeat_key("https://a", []) is not None
    assert antispam.repeat_key("Olá   Mundo\u200b!", []) == antispam.repeat_key("olá mundo!", [])
    assert antispam.repeat_key("mesmo texto", [("a.png", 1)]) != antispam.repeat_key("mesmo texto", [])


def test_cooldown_and_prune():
    tracker, s = Tracker(), settings(flood=(2, 5), repeat=None)
    tracker.observe(s, 7, Entry(0, 1, 1, None))
    tracker.start_cooldown(GUILD, 7, 1.0)
    assert tracker.in_cooldown(GUILD, 7, 10.0)
    assert not tracker.in_cooldown(GUILD, 7, 1.0 + antispam.COOLDOWN + 0.1)
    assert (GUILD, 7) not in tracker.entries  # starts over after acting
    tracker.observe(s, 8, Entry(0, 1, 2, None))
    tracker.prune(10_000)
    assert tracker.entries == {} and tracker.cooldown == {}


def test_mention_count_ignores_self_and_duplicates():
    assert antispam.mention_count([1, 2, 2, 3, 9], [5, 5], author_id=9) == 4


def test_invite_codes():
    text = "entra lá discord.gg/abc-1 e https://discord.com/invite/XyZ e discordapp.com/invite/abc-1"
    assert antispam.invite_codes(text) == ["abc-1", "XyZ"]
    assert antispam.invite_codes("discord.com/channels/1/2") == []


def test_timeout_escalates_and_caps():
    s = settings(timeout_minutes=10)
    assert antispam.timeout_minutes(s, 0) == 10
    assert antispam.timeout_minutes(s, 1) == 20
    assert antispam.timeout_minutes(s, 3) == 80
    assert antispam.timeout_minutes(s, 50) == antispam.MAX_TIMEOUT
    assert antispam.timeout_minutes(settings(escalate=False), 5) == 10


def perms(**kwargs):
    base = dict(administrator=False, manage_guild=False, manage_messages=False)
    base.update(kwargs)
    return SimpleNamespace(**base)


def member(roles=(), bot=False, **perm):
    return SimpleNamespace(id=7, bot=bot, guild=SimpleNamespace(owner_id=1),
                           guild_permissions=perms(**perm), roles=[SimpleNamespace(id=r) for r in roles])


def test_exemptions():
    s = settings(exempt_roles=frozenset({20}), exempt_channels=frozenset({30, 40}), staff_roles=frozenset({21}))
    channel = SimpleNamespace(id=1, parent_id=None, category_id=None)
    assert not antispam.is_exempt(s, member(), channel)
    assert antispam.is_exempt(s, member(bot=True), channel)
    assert antispam.is_exempt(s, member(manage_messages=True), channel)
    assert antispam.is_exempt(s, member(administrator=True), channel)
    assert antispam.is_exempt(s, member(roles=[20]), channel)
    assert antispam.is_exempt(s, member(roles=[21]), channel)
    owner = member()
    owner.guild.owner_id = 7
    assert antispam.is_exempt(s, owner, channel)
    assert antispam.is_exempt(s, member(), SimpleNamespace(id=30, parent_id=None, category_id=None))
    assert antispam.is_exempt(s, member(), SimpleNamespace(id=2, parent_id=30, category_id=None))  # thread
    assert antispam.is_exempt(s, member(), SimpleNamespace(id=3, parent_id=None, category_id=40))  # category
    thread = SimpleNamespace(id=4, parent_id=5, category_id=None, parent=SimpleNamespace(category_id=40))
    assert antispam.is_exempt(s, member(), thread)


class FakeBot:
    def __init__(self, targets):
        self.targets = targets
        self.calls = 0

    async def fetch_invite(self, code, with_counts=False, with_expiration=False):
        self.calls += 1
        target = self.targets[code]
        if target == "missing":
            raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "Unknown Invite")
        if target == "error":
            raise discord.HTTPException(SimpleNamespace(status=500, reason="x"), "boom")
        return SimpleNamespace(guild=SimpleNamespace(id=target))


def test_invites_own_server_allowed_and_partners_by_code_or_server():
    bot = FakeBot({"own": GUILD, "partner": 2000, "partner-other": 2000, "evil": 3000, "gone": "missing"})
    s = settings(allowed_invites=frozenset({"partner"}))
    resolver = antispam.InviteResolver(clock=lambda: 0)

    async def run():
        assert not await resolver.is_outside(bot, s, "own")
        assert not await resolver.is_outside(bot, s, "partner")
        assert not await resolver.is_outside(bot, s, "partner-other")  # same partner server, other code
        assert await resolver.is_outside(bot, s, "evil")
        assert await resolver.is_outside(bot, s, "gone")
        calls = bot.calls
        assert await resolver.is_outside(bot, s, "evil")  # cached
        assert bot.calls <= calls + 1

    asyncio.run(run())


def test_invite_lookup_errors_propagate_so_nobody_is_punished_by_our_failure():
    bot = FakeBot({"down": "error"})
    resolver = antispam.InviteResolver(clock=lambda: 0)
    with pytest.raises(discord.HTTPException):
        asyncio.run(resolver.is_outside(bot, settings(), "down"))


def test_reason_text():
    text = antispam.reason_text("FLOOD", SimpleNamespace(name="geral"), 6, 20, 1)
    assert text == "Anti-spam: muitas mensagens em pouco tempo em #geral; 6 mensagem(ns) apagada(s); 2ª ocorrência em 24 h"


class _Cursor:
    """Minimal in-memory stand-in for the two anti-spam tables."""

    def __init__(self, configured=True, roles=()):
        self.configured, self.roles, self.log, self.rows = configured, list(roles), [], []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params):
        self.log.append(" ".join(sql.split()))
        if sql.startswith("SELECT id"):
            self.rows = [{"id": 7}] if self.configured else []
        elif sql.startswith("SELECT value"):
            self.rows = [{"value": value} for value in self.roles]
        elif sql.startswith("DELETE"):
            assert params[0] == 7
            self.roles.remove(params[1])
        elif sql.startswith("INSERT"):
            assert params[0] == 7
            self.roles.append(params[1])
        else:
            self.rows = []

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


def test_role_exemption_is_changed_under_the_same_lock_as_the_site(monkeypatch):
    cursor = _Cursor(roles=["11"])
    monkeypatch.setattr(antispam, "_connection", lambda: cursor)
    assert antispam.exempt_role_ids(GUILD) == {11}
    cursor.log.clear()
    antispam.set_role_exemption(GUILD, 22, True)
    antispam.set_role_exemption(GUILD, 22, True)
    assert cursor.roles == ["11", "22"]
    assert "FROM community_discord" in cursor.log[0] and cursor.log[0].endswith("FOR UPDATE")
    antispam.set_role_exemption(GUILD, 11, False)
    assert cursor.roles == ["22"]


def test_role_exemption_respects_the_limit_and_never_creates_settings(monkeypatch):
    full = _Cursor(roles=[str(n) for n in range(50)])
    monkeypatch.setattr(antispam, "_connection", lambda: full)
    with pytest.raises(antispam.ExemptionLimitError):
        antispam.set_role_exemption(GUILD, 99, True)
    monkeypatch.setattr(antispam, "_connection", lambda: _Cursor(configured=False))
    assert antispam.exempt_role_ids(GUILD) is None
    with pytest.raises(LookupError):
        antispam.set_role_exemption(GUILD, 99, True)

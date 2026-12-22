from core.discord_intents import build_intents


def test_requests_only_the_privileged_intents_in_use(monkeypatch):
    monkeypatch.delenv("CODDY_PRESENCE_INTENT", raising=False)
    intents = build_intents()
    assert intents.members and intents.message_content and intents.presences
    assert intents.guilds and intents.guild_messages and intents.voice_states and intents.guild_reactions
    assert not intents.typing


def test_presence_can_be_turned_off_without_touching_the_rest(monkeypatch):
    monkeypatch.setenv("CODDY_PRESENCE_INTENT", "false")
    intents = build_intents()
    assert not intents.presences
    assert intents.members and intents.message_content

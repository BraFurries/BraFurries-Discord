import ast
import asyncio
from pathlib import Path

from core import panel_links

MOVED = {
    "cogs/admin.py": {"set_birthday_channel", "bump_set_warn", "bump_set_reward", "bump_set_monthly",
                      "configure_auto_join_roles", "serverConfig", "changeMessages",
                      "hashtag_roles_enable", "hashtag_roles_set_channels", "hashtag_roles_set_author_role",
                      "hashtag_roles_clear_author_role", "hashtag_roles_map", "hashtag_roles_unmap",
                      "thread_owner_only_enable", "thread_owner_only_set_forums", "thread_owner_only_clear_forums"},
    "cogs/economy.py": {"admin_set_saldo", "admin_loja_adicionar", "admin_loja_editar"},
}
WRITERS = {"updateServerConfig", "setAutoJoinRolesConfig", "setBirthdayMessageChannelId", "setBumpWarningConfig",
           "setBumpMonthlyRewardConfig", "set_bump_reward_economy_config", "create_community_store_item",
           "set_user_economy_balance", "update_community_store_item", "setServerMessage",
           "setHashtagRoleMentionsConfig", "setThreadOwnerOnlyPostingConfig"}


def test_section_links_go_to_the_server_panel_or_the_list():
    assert panel_links.section_url(555, "economy", 7) == "https://coddy.brafurries.com.br/servidores/7/555/economy"
    assert panel_links.section_url(555, "economy", None) == "https://coddy.brafurries.com.br/servidores"
    assert panel_links.section_url(None, "economy") == "https://coddy.brafurries.com.br/servidores"


def test_message_explains_the_move_and_survives_an_unlinked_guild(monkeypatch):
    monkeypatch.setattr(panel_links, "_community_id", lambda guild_id: 7)
    text = asyncio.run(panel_links.moved_to_panel_message(555, "A loja", "economy"))
    assert "A loja" in text and "Atividade" in text and text.endswith("/servidores/7/555/economy")
    monkeypatch.setattr(panel_links, "_community_id", lambda guild_id: None)
    assert asyncio.run(panel_links.moved_to_panel_message(555, "A loja", "economy")).endswith("/servidores")


def test_moved_admin_commands_point_to_the_panel_and_never_write_settings():
    for path, names in MOVED.items():
        tree = ast.parse(Path(path).read_text(encoding="utf-8"))
        found = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.AsyncFunctionDef) and node.name in names:
                calls = {getattr(n.func, "id", None) or getattr(n.func, "attr", None)
                         for n in ast.walk(node) if isinstance(n, ast.Call)}
                found[node.name] = calls
        assert set(found) == names, path
        for name, calls in found.items():
            assert "moved_to_panel_message" in calls, name
            assert not calls & WRITERS, (name, calls & WRITERS)

"""Gateway intents the Coddy really needs (Discord verification, launch).

Privileged intents and why (same text goes to the Discord verification form):
* members: joins/leaves, role sync, Portaria, member reconciliation and logs.
* message_content: edit/delete logs, trigger words, prefix commands, Portaria
  checks and the AI context. Content is processed in memory, not stored.
* presences: game-time records and "jogos em alta" (opt-in per server).
  CODDY_PRESENCE_INTENT=false turns it off (e.g. if Discord denies it);
  those two features then simply stop receiving updates.

Typing events are not used and are turned off to save gateway traffic.
"""

from __future__ import annotations

import discord

from core.runtime_config import env_flag_enabled


def build_intents() -> discord.Intents:
    intents = discord.Intents.default()
    intents.members = True
    intents.message_content = True
    intents.presences = env_flag_enabled("CODDY_PRESENCE_INTENT", default=True)
    intents.typing = False
    return intents

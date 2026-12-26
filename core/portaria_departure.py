"""Automatic rejection of a Portaria form when the applicant leaves the guild.

The decision is recorded as the Coddy's, so the wait time after a staff rejection
does not apply: whoever comes back can send a new form right away.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace

import discord

from core.database import record_form_decision
from core.portaria_clarification import close_ticket_automatically
from core.portaria_clarification_store import form_ticket, list_pending_forms, release_unopened_ticket
from core.portaria_views import PortariaDecisionView, _build_portaria_decision_embeds

logger = logging.getLogger(__name__)

LEFT_REASON = "Saiu do servidor antes do fim da análise."
TICKET_NOTE = "A pessoa saiu do servidor. A ficha foi reprovada automaticamente e este atendimento foi encerrado."


async def reject_departed_applicant(bot: discord.Client, guild: discord.Guild, user_id: int) -> int:
    """Reject every pending Portaria form of this person; returns how many were rejected.

    Anything that cannot be finished now stays pending and is retried by the periodic sync.
    """
    forms = list_pending_forms(guild.id, user_id)
    if not forms:
        return 0
    # An open ticket blocks decisions, so it goes first.
    release_unopened_ticket(guild.id, user_id)
    ticket = form_ticket(int(forms[0]["id"]), guild.id)
    if ticket and ticket["status"] != "CLOSED" and ticket.get("discord_channel_id"):
        if not await close_ticket_automatically(bot, guild, ticket, LEFT_REASON, TICKET_NOTE):
            return 0

    rejected = 0
    for form in forms:
        try:
            record_form_decision(int(form["id"]), "rejected", bot.user.id)
        except ValueError as exc:  # Decided meanwhile, or a ticket is being created right now.
            logger.info("Portaria departure skipped guild=%s submission=%s: %s", guild.id, form["id"], exc)
            continue
        rejected += 1
        try:
            await _show_rejection(bot, guild, form)
        except discord.HTTPException:
            # The decision stands even if its message cannot be updated.
            logger.warning("Portaria departure could not update message guild=%s submission=%s",
                           guild.id, form["id"], exc_info=True)
    return rejected


async def _show_rejection(bot: discord.Client, guild: discord.Guild, form: dict) -> None:
    if not form.get("message_id"):
        return
    channel = guild.get_channel(int(form["channel_id"])) or await guild.fetch_channel(int(form["channel_id"]))
    message = await channel.fetch_message(int(form["message_id"]))
    routed = await PortariaDecisionView._route_submission_message(
        SimpleNamespace(guild=guild, user=bot.user), form, message, "rejected", LEFT_REASON,
        actor=bot.user, include_rejection_reason=True,
    )
    if not routed:
        # The rejected channel is unavailable: at least this form must stop looking pending.
        embeds = _build_portaria_decision_embeds(message, "rejected", bot.user, LEFT_REASON, True)
        await message.edit(embeds=embeds or message.embeds, view=None)

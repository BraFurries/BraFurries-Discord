"""Configurable forms of a guild: message, questions and submissions.

BraFurries-API manages the forms and decides responses; Coddy publishes, asks
and records. The Portaria engine (cogs/forms.py) is separate and untouched.
Answers are personal data: they are never logged.
"""
from __future__ import annotations

import json
from datetime import timezone
from typing import Any

import discord

from core.auto_join_roles import validate_role_for_auto_join

OPEN_PREFIX = "guild-form:open:"
SEND_PREFIX = "guild-form:send:"
CLOSED_TEXT = "Este formulário não está recebendo respostas."
SITE_URL = "https://coddy.brafurries.com.br"
TEXT_LIMITS = {"SHORT": 200, "LONG": 2000}
_CHANNEL_TYPES = (discord.ChannelType.text, discord.ChannelType.news)
_FIELD_LIMIT = 1024
_STATUS = {
    "PENDING": ("Aguardando análise", 0xD97706), "APPROVED": ("Aprovada", 0x047857), "REJECTED": ("Recusada", 0xB91C1C),
}


class FormRefusal(Exception):
    """A reason shown to the person who clicked."""


class FormModal:
    """Questions as Discord expects them.

    discord.py 2.3 has no selects in modals, but only needs a payload to send. Nothing is kept
    in memory: the submission is routed by custom_id, so it survives a restart.
    """

    def __init__(self, title: str, version_id: int, questions: list[dict]) -> None:
        self._payload = {
            "custom_id": f"{SEND_PREFIX}{version_id}", "title": title[:45],
            "components": [_question_component(question) for question in questions],
        }

    def to_dict(self) -> dict:
        return self._payload

    def is_finished(self) -> bool:
        return True


def _question_component(question: dict) -> dict:
    required = bool(question.get("required"))
    if question["type"] == "CHOICE":
        most = max(1, min(int(question.get("maxChoices") or 1), len(question["options"])))
        component = {
            "type": 3, "custom_id": question["id"], "required": required, "placeholder": "Escolha",
            "min_values": 1 if required else 0, "max_values": most,
            "options": [{"label": option, "value": str(index)} for index, option in enumerate(question["options"])],
        }
    else:
        component = {
            "type": 4, "custom_id": question["id"], "required": required,
            "style": 2 if question["type"] == "LONG" else 1, "max_length": TEXT_LIMITS[question["type"]],
        }
    label = {"type": 18, "label": question["label"], "component": component}
    if question.get("hint"):
        label["description"] = question["hint"]
    return label


def read_answers(questions: list[dict], components: Any) -> dict[str, list[str]]:
    """Answers by question id. Discord already validates, but its payload is still outside input."""
    received = {}
    for label in components if isinstance(components, list) else []:
        component = label.get("component") if isinstance(label, dict) else None
        if isinstance(component, dict):
            received[component.get("custom_id")] = component
    answers = {}
    for question in questions:
        component = received.get(question["id"]) or {}
        if question["type"] == "CHOICE":
            chosen = {str(value) for value in component.get("values") or []}
            values = [option for index, option in enumerate(question["options"]) if str(index) in chosen]
            if len(values) != len(chosen) or len(values) > max(1, int(question.get("maxChoices") or 1)):
                raise FormRefusal("Uma das opções escolhidas não existe mais. Abra o formulário de novo.")
        else:
            text = str(component.get("value") or "").strip()[:TEXT_LIMITS[question["type"]]]
            values = [text] if text else []
        if question.get("required") and not values:
            raise FormRefusal(f"Falta responder: {question['label']}")
        answers[question["id"]] = values
    return answers


_FORM_STATE = "f.*,COALESCE(f.closes_at<=UTC_TIMESTAMP(6),0) AS ended"


def _require_open(form: dict | None) -> dict:
    if not form or form["status"] != "OPEN" or form["archived_at"] is not None or form["ended"]:
        raise FormRefusal(CLOSED_TEXT)
    return form


def _require_allowed(cursor, form: dict, member: discord.Member) -> None:
    role_id = form.get("required_role_id")
    if role_id and all(role.id != int(role_id) for role in member.roles):
        raise FormRefusal(f"Para responder, você precisa ter o cargo <@&{role_id}>.")
    if form["submit_limit"] == "NONE":
        return
    cursor.execute(
        "SELECT MAX(created_at) AS last_at,"
        " MAX(created_at)+INTERVAL %s HOUR AS next_at,"
        " MAX(created_at)+INTERVAL %s HOUR>UTC_TIMESTAMP(6) AS waiting"
        " FROM guild_form_responses WHERE form_id=%s AND discord_user_id=%s",
        (form.get("cooldown_hours") or 0, form.get("cooldown_hours") or 0, form["id"], member.id),
    )
    row = cursor.fetchone() or {}
    if row.get("last_at") is None:
        return
    if form["submit_limit"] == "ONCE":
        raise FormRefusal("Você já respondeu este formulário.")
    if row["waiting"]:
        when = int(row["next_at"].replace(tzinfo=timezone.utc).timestamp())
        raise FormRefusal(f"Você já respondeu este formulário. Dá para responder de novo <t:{when}:R>.")


def open_form(guild_id: int, form_id: int, member: discord.Member) -> FormModal:
    """The questions to show, or a refusal before the person writes anything."""
    from core.database import pooled_connection

    with pooled_connection() as cursor:
        cursor.execute(f"SELECT {_FORM_STATE} FROM guild_forms f WHERE f.id=%s AND f.guild_id=%s", (form_id, guild_id))
        form = _require_open(cursor.fetchone())
        _require_allowed(cursor, form, member)
        cursor.execute(
            "SELECT id,questions_json FROM guild_form_versions WHERE form_id=%s ORDER BY number DESC LIMIT 1", (form_id,))
        version = cursor.fetchone()
        if not version:
            raise FormRefusal(CLOSED_TEXT)
    return FormModal(form["title"], int(version["id"]), json.loads(version["questions_json"]))


def submit_form(guild_id: int, version_id: int, member: discord.Member, interaction_id: int, components: Any) -> int:
    """Record one response. The same interaction never creates two."""
    from core.database import includeUser, pooled_connection

    user_id = includeUser(member, guild_id)
    with pooled_connection() as cursor:
        cursor.execute(
            f"""SELECT {_FORM_STATE} FROM guild_forms f
                WHERE f.guild_id=%s AND f.id=(SELECT v.form_id FROM guild_form_versions v WHERE v.id=%s) FOR UPDATE""",
            (guild_id, version_id),
        )
        form = _require_open(cursor.fetchone())
        cursor.execute("SELECT id FROM guild_form_responses WHERE interaction_id=%s", (interaction_id,))
        repeated = cursor.fetchone()
        if repeated:
            return int(repeated["id"])
        _require_allowed(cursor, form, member)
        cursor.execute(
            "SELECT questions_json FROM guild_form_versions WHERE id=%s AND form_id=%s", (version_id, form["id"]))
        answers = read_answers(json.loads(cursor.fetchone()["questions_json"]), components)
        cursor.execute(
            """INSERT INTO guild_form_responses
               (form_id,version_id,user_id,discord_user_id,interaction_id,answers_json,status,created_at,updated_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,UTC_TIMESTAMP(6),UTC_TIMESTAMP(6))""",
            (form["id"], version_id, user_id, member.id, interaction_id, json.dumps(answers, ensure_ascii=False),
             "PENDING" if form["review"] else "RECEIVED"),
        )
        return int(cursor.lastrowid)


# Form message


def _required_form(guild: discord.Guild, form_id: int) -> dict:
    from core.database import pooled_connection

    with pooled_connection() as cursor:
        cursor.execute(f"SELECT {_FORM_STATE} FROM guild_forms f WHERE f.id=%s AND f.guild_id=%s", (form_id, guild.id))
        form = cursor.fetchone()
    if not form:
        raise LookupError("form_not_found")
    return form


def render_form(form: dict) -> tuple[discord.Embed, discord.ui.View]:
    # A form being published already shows how it looks when open.
    is_open = form["status"] in ("PUBLISHING", "OPEN") and not form["ended"]
    embed = discord.Embed(
        title=form["title"], description=form.get("description") or None, color=0x8A3594 if is_open else 0x6B7280)
    if is_open and form.get("closes_at"):
        ends = int(form["closes_at"].replace(tzinfo=timezone.utc).timestamp())
        embed.add_field(name="Recebe respostas até", value=f"<t:{ends}:f> (<t:{ends}:R>)", inline=False)
    if is_open and form.get("required_role_id"):
        embed.add_field(name="Quem pode responder", value=f"<@&{form['required_role_id']}>", inline=False)
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(
        label=form["button_label"] if is_open else "Encerrado", disabled=not is_open,
        style=discord.ButtonStyle.primary if is_open else discord.ButtonStyle.secondary,
        custom_id=f"{OPEN_PREFIX}{form['id']}",
    ))
    view.stop()  # Clicks are routed by custom_id in cogs/guild_forms.py.
    return embed, view


def _writable_channel(guild: discord.Guild, channel_id: int, actor: discord.Member | None = None):
    channel = guild.get_channel(channel_id)
    if channel is None or channel.type not in _CHANNEL_TYPES:
        raise LookupError("channel_not_found")
    mine = channel.permissions_for(guild.me)
    if not (mine.view_channel and mine.send_messages and mine.embed_links):
        raise PermissionError("bot_cannot_send")
    if actor is not None:
        theirs = channel.permissions_for(actor)
        if not (theirs.view_channel and theirs.send_messages):
            raise PermissionError("actor_cannot_send")
    return channel


async def publish_form(guild: discord.Guild, actor_id: int, form_id: int) -> dict:
    form = _required_form(guild, form_id)
    if form["status"] != "PUBLISHING":
        raise ValueError("invalid_form_state")
    actor = guild.get_member(actor_id)
    if actor is None:
        raise PermissionError("guild_access_denied")
    channel = _writable_channel(guild, int(form["channel_id"]), actor)
    if form.get("responses_channel_id"):
        _writable_channel(guild, int(form["responses_channel_id"]))
    embed, view = render_form(form)
    if form.get("message_id"):
        try:
            await channel.get_partial_message(int(form["message_id"])).edit(embed=embed, view=view)
            return {"messageId": str(form["message_id"])}
        except discord.NotFound:
            pass  # Someone deleted it: publish a new one.
    message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    return {"messageId": str(message.id)}


def _form_message(guild: discord.Guild, form: dict):
    channel = guild.get_channel(int(form["channel_id"]))
    if channel is None or not form.get("message_id"):
        raise LookupError("message_not_found")
    return channel.get_partial_message(int(form["message_id"]))


async def refresh_form(guild: discord.Guild, form_id: int) -> dict:
    """Redraw the published message from the current state. Safe to repeat."""
    form = _required_form(guild, form_id)
    embed, view = render_form(form)
    await _form_message(guild, form).edit(embed=embed, view=view)
    return {"messageId": str(form["message_id"])}


async def withdraw_form(guild: discord.Guild, form_id: int) -> dict:
    """Delete the published message. Already gone is the result wanted."""
    form = _required_form(guild, form_id)
    try:
        await _form_message(guild, form).delete()
    except (LookupError, discord.NotFound):
        pass
    return {"messageId": str(form.get("message_id") or "")}


# Responses


def _required_response(guild: discord.Guild, response_id: int) -> dict:
    from core.database import pooled_connection

    with pooled_connection() as cursor:
        cursor.execute(
            """SELECT r.*,f.title,f.review,f.responses_channel_id,f.approved_role_id,v.questions_json,
                      (SELECT cd.community_id FROM community_discord cd WHERE cd.guild_id=f.guild_id) AS community_id,
                      (SELECT ud.discord_user_id FROM user_discord ud WHERE ud.user_id=r.decided_by_user_id LIMIT 1)
                        AS decided_by_discord_id
               FROM guild_form_responses r
               JOIN guild_forms f ON f.id=r.form_id
               JOIN guild_form_versions v ON v.id=r.version_id AND v.form_id=r.form_id
               WHERE r.id=%s AND f.guild_id=%s""",
            (response_id, guild.id),
        )
        response = cursor.fetchone()
    if not response:
        raise LookupError("response_not_found")
    return response


def render_response(guild_id: int, response: dict) -> tuple[discord.Embed, discord.ui.View]:
    status, color = _STATUS.get(response["status"], (None, 0x8A3594))
    embed = discord.Embed(
        title=response["title"], color=color, timestamp=response["created_at"].replace(tzinfo=timezone.utc))
    embed.add_field(name="Quem respondeu", value=f"<@{response['discord_user_id']}>", inline=status is not None)
    if status:
        by = f" por <@{response['decided_by_discord_id']}>" if response.get("decided_by_discord_id") else ""
        embed.add_field(name="Situação", value=f"{status}{by}")
    answers = json.loads(response["answers_json"])
    questions = json.loads(response["questions_json"])
    # Five questions and the rest of the embed must fit in Discord's 6000 characters.
    for question in questions:
        values = answers.get(question["id"]) or []
        text = "\n".join(f"• {value}" for value in values) if question["type"] == "CHOICE" else "".join(values)
        if len(text) > _FIELD_LIMIT:
            text = text[:_FIELD_LIMIT - 30] + "… (completa no site)"
        embed.add_field(name=question["label"], value=text or "Não respondida", inline=False)
    if response.get("decision_reason"):
        embed.add_field(name="Motivo", value=response["decision_reason"], inline=False)
    embed.set_footer(text=f"Resposta #{response['id']}")
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(
        label="Analisar no site" if response["status"] == "PENDING" else "Ver no site", style=discord.ButtonStyle.link,
        url=f"{SITE_URL}/servidores/{response['community_id']}/{guild_id}/forms"))
    view.stop()
    return embed, view


async def post_response(guild: discord.Guild, response_id: int) -> bool:
    """Show a new response to the team. It is already saved, so a failure here loses nothing."""
    from core.database import pooled_connection

    response = _required_response(guild, response_id)
    if not response.get("responses_channel_id") or response.get("posted_message_id"):
        return False
    channel = _writable_channel(guild, int(response["responses_channel_id"]))
    embed, view = render_response(guild.id, response)
    message = await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    with pooled_connection() as cursor:
        cursor.execute(
            "UPDATE guild_form_responses SET posted_channel_id=%s,posted_message_id=%s WHERE id=%s",
            (channel.id, message.id, response_id))
    return True


async def refresh_response(guild: discord.Guild, response_id: int) -> dict:
    response = _required_response(guild, response_id)
    channel = guild.get_channel(int(response["posted_channel_id"] or 0))
    if channel is None or not response.get("posted_message_id"):
        return {"updated": False}
    embed, view = render_response(guild.id, response)
    try:
        await channel.get_partial_message(int(response["posted_message_id"])).edit(embed=embed, view=view)
    except discord.NotFound:
        return {"updated": False}
    return {"updated": True}


async def _member(guild: discord.Guild, user_id: int) -> discord.Member:
    member = guild.get_member(user_id)
    if member is None:
        try:
            member = await guild.fetch_member(user_id)
        except discord.NotFound as exc:
            raise LookupError("member_not_found") from exc
    return member


async def grant_response_role(guild: discord.Guild, response_id: int) -> dict:
    """Give the role of an approved response. Safe to repeat."""
    response = _required_response(guild, response_id)
    if response["status"] != "APPROVED" or not response.get("approved_role_id"):
        raise ValueError("invalid_form_state")
    role = guild.get_role(int(response["approved_role_id"]))
    # The role may have changed since the form was saved.
    if role is None or validate_role_for_auto_join(guild, role) is not None:
        raise LookupError("role_not_grantable")
    member = await _member(guild, int(response["discord_user_id"]))
    if role not in member.roles:
        await member.add_roles(role, reason=f"Formulário aprovado: resposta #{response_id}")
    return {"granted": True}


async def notify_decision(guild: discord.Guild, response_id: int) -> dict:
    """Tell the person by DM. The API asks for it at most once."""
    response = _required_response(guild, response_id)
    if response["status"] not in ("APPROVED", "REJECTED"):
        raise ValueError("invalid_form_state")
    member = await _member(guild, int(response["discord_user_id"]))
    approved = response["status"] == "APPROVED"
    embed = discord.Embed(
        title=response["title"], color=_STATUS[response["status"]][1],
        description=f"Sua resposta em **{guild.name}** foi {'aprovada' if approved else 'recusada'}.")
    if response.get("decision_reason"):
        embed.add_field(name="Motivo", value=response["decision_reason"], inline=False)
    try:
        await member.send(embed=embed)
    except discord.Forbidden as exc:
        raise LookupError("dm_closed") from exc
    return {"notified": True}

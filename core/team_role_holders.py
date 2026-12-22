"""Read-only role holder listing for linked team roles (no database access)."""
from __future__ import annotations


class RoleHoldersError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def build_role_holders(guild, role_id: int) -> dict:
    """Read-only: human members holding a role. Never answers from a partial cache."""
    role = guild.get_role(int(role_id))
    if role is None or role.is_default():
        raise RoleHoldersError("role_not_found")
    if not guild.chunked:
        raise RoleHoldersError("member_cache_incomplete")
    member_ids = sorted(str(member.id) for member in role.members if not member.bot)
    return {"guildId": str(guild.id), "roleId": str(role.id), "memberIds": member_ids}

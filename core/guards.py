import os
import json
import asyncio
from typing import Callable, TypeVar
import discord
from discord import app_commands

T = TypeVar("T")
_inflight_rbac_queries: dict[str, asyncio.Future] = {}

class GovernanceAccessError(app_commands.CheckFailure):
    def __init__(self, message: str):
        self.message = message
        super().__init__(message)

def is_core_admin(member: discord.Member) -> bool:
    if member.guild_permissions.administrator:
        return True
    core_role_id = os.getenv("CORE_ADMIN_ROLE_ID")
    if core_role_id and any(r.id == int(core_role_id) for r in member.roles):
        return True
    return False

async def get_or_fetch_member(guild: discord.Guild, user_id: int) -> discord.Member | None:
    member = guild.get_member(user_id)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(user_id)
    except (discord.NotFound, discord.HTTPException):
        return None

async def _fetch_allowed_roles(bot, guild_id: int, command_name: str) -> list[int]:
    cache_key = f"rbac:active:{guild_id}:{command_name}"

    if getattr(bot, "redis", None):
        try:
            cached = await bot.redis.get(cache_key)
            if cached is not None:
                return json.loads(cached)
        except Exception:
            pass

    if cache_key in _inflight_rbac_queries:
        return await _inflight_rbac_queries[cache_key]

    loop = asyncio.get_running_loop()
    future = loop.create_future()
    _inflight_rbac_queries[cache_key] = future

    try:
        query = """
            SELECT role_id FROM rbac_permissions
            WHERE guild_id = $1
              AND (command_name = $2 OR REPLACE(command_name, ' ', '_') = $2)
              AND status = 'ACTIVE'
        """
        rows = await bot.db.fetch(query, guild_id, command_name)
        allowed_role_ids = [row["role_id"] for row in rows]

        if getattr(bot, "redis", None):
            try:
                await bot.redis.set(cache_key, json.dumps(allowed_role_ids), ex=300)
            except Exception:
                pass

        future.set_result(allowed_role_ids)
        return allowed_role_ids
    except Exception as e:
        future.set_exception(e)
        raise
    finally:
        _inflight_rbac_queries.pop(cache_key, None)

async def get_execution_authority_label(interaction: discord.Interaction, command_name: str | None = None) -> str:
    """全面解析執行者當時憑藉的授權身分組（RBAC 授權身分組 或 Core Admin），供所有日誌與 Reason 溯源"""
    member = interaction.user
    if not isinstance(member, discord.Member) or not interaction.guild:
        return "Unknown"

    matched_roles: list[str] = []
    if command_name and getattr(interaction.client, "db", None):
        clean_cmd = command_name.lstrip("/").strip()
        allowed_ids = await _fetch_allowed_roles(interaction.client, interaction.guild.id, clean_cmd)
        for r in member.roles:
            if r.id in allowed_ids:
                matched_roles.append(f"@{r.name} ({r.id})")

    if is_core_admin(member):
        matched_roles.insert(0, "👑 Core Administrator DC")

    if matched_roles:
        return ", ".join(matched_roles)
    other_roles = [f"@{r.name}" for r in member.roles if not r.is_default()]
    return f"一般身分 ({(', '.join(other_roles)) if other_roles else '無'})"


def get_command_rbac_key(command: discord.app_commands.Command | None) -> str | None:
    """回傳指令實際使用的 RBAC 鍵；未受 RBAC 保護的指令回傳 None。"""
    callback = getattr(command, "callback", None)
    return getattr(callback, "__butai_rbac_key__", None)

def require_core_admin() -> Callable[[T], T]:
    async def predicate(interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            raise GovernanceAccessError("❌ 此指令僅限於伺服器內執行。")
        if not is_core_admin(interaction.user):
            raise GovernanceAccessError("⛔ 權限不足：此操作僅限 Core Administrator DC 在客戶端內核定執行。")
        return True

    check = app_commands.check(predicate)

    def decorator(func: T) -> T:
        setattr(func, "__butai_core_admin__", True)
        return check(func)

    return decorator

def require_rbac(command_name: str) -> Callable[[T], T]:
    async def predicate(interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            raise GovernanceAccessError("❌ 此指令僅限於伺服器內執行。")

        if is_core_admin(interaction.user):
            return True

        allowed_role_ids = await _fetch_allowed_roles(
            interaction.client, interaction.guild.id, command_name
        )

        user_role_ids = {role.id for role in interaction.user.roles}
        if not user_role_ids.intersection(allowed_role_ids):
            raise GovernanceAccessError(
                f"⛔ 權限不足：你目前持有的身分組尚未獲得執行 `/{command_name}` 的動態授權。"
            )
        return True

    check = app_commands.check(predicate)

    def decorator(func: T) -> T:
        setattr(func, "__butai_rbac_key__", command_name)
        return check(func)

    return decorator

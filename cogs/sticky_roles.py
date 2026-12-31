import os
import json
import logging
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import require_rbac, is_core_admin, get_execution_authority_label
from core.response import SafeResponse

logger = logging.getLogger("ButaiDCBot.StickyRoles")

class StickyRolesCog(commands.Cog):
    """身分組黏著外掛（支援預先為未入群／已退群 User ID 賦予或移除身分組，入群時自動套用）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        val = os.getenv("LOG_ROLES_ID", "").strip()
        self.roles_log_id = int(val) if val.isdigit() else None

    async def cog_load(self) -> None:
        if self.bot.db:
            with open("schemas/08_sticky_roles.sql", "r", encoding="utf-8") as f:
                await self.bot.db.execute(f.read())

    async def _post_roles_log(self, title: str, description: str) -> None:
        if not self.roles_log_id:
            return
        ch = self.bot.get_channel(self.roles_log_id) or await self.bot.fetch_channel(self.roles_log_id)
        if ch:
            embed = discord.Embed(
                title=title,
                description=description,
                color=discord.Color.teal(),
                timestamp=datetime.now(timezone.utc)
            )
            try:
                await ch.send(embed=embed)
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        if member.bot or not self.bot.db:
            return

        cfg = await self.bot.db.fetchrow(
            "SELECT is_enabled FROM sticky_role_configs WHERE guild_id = $1", member.guild.id
        )
        if cfg and not cfg["is_enabled"]:
            return

        safe_role_ids = [
            r.id for r in member.roles
            if not r.is_default()
            and not r.managed
            and not r.permissions.administrator
            and not r.permissions.manage_guild
            and not r.permissions.manage_roles
        ]

        await self.bot.db.execute(
            """
            INSERT INTO member_sticky_roles (guild_id, user_id, role_ids, updated_at)
            VALUES ($1, $2, $3::jsonb, NOW())
            ON CONFLICT (guild_id, user_id)
            DO UPDATE SET role_ids = $3::jsonb, updated_at = NOW()
            """,
            member.guild.id, member.id, json.dumps(safe_role_ids)
        )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot or not self.bot.db:
            return

        cfg = await self.bot.db.fetchrow(
            "SELECT is_enabled FROM sticky_role_configs WHERE guild_id = $1", member.guild.id
        )
        if cfg and not cfg["is_enabled"]:
            return

        row = await self.bot.db.fetchrow(
            "SELECT role_ids FROM member_sticky_roles WHERE guild_id = $1 AND user_id = $2",
            member.guild.id, member.id
        )
        if not row:
            return

        saved_ids: list[int] = json.loads(row["role_ids"]) if isinstance(row["role_ids"], str) else list(row["role_ids"])
        if not saved_ids:
            return

        rbac_rows = await self.bot.db.fetch(
            "SELECT DISTINCT role_id FROM rbac_permissions WHERE guild_id = $1 AND status = 'ACTIVE'",
            member.guild.id
        )
        protected_rbac_ids = {r["role_id"] for r in rbac_rows}

        bot_top_role = member.guild.me.top_role
        roles_to_restore: list[discord.Role] = []
        for rid in saved_ids:
            if rid in protected_rbac_ids:
                continue
            role = member.guild.get_role(rid)
            if role and not role.managed and role < bot_top_role:
                roles_to_restore.append(role)

        if roles_to_restore:
            try:
                await member.add_roles(*roles_to_restore, reason="Sticky roles auto-restore on join/rejoin")
                mentions = ", ".join(r.mention for r in roles_to_restore)
                await self._post_roles_log(
                    "Sticky Roles Auto-Applied",
                    f"成員 {member.mention} (`{member.id}`) 加入伺服器，已自動套用黏著身分組：{mentions}"
                )
            except discord.HTTPException as e:
                logger.warning(f"⚠️ 恢復黏著身分組失敗 ({member.id}): {e}")

    @app_commands.command(name="sticky_roles", description="開啟或關閉成員退群重進自動恢復身分組（身分組黏著）")
    @app_commands.choices(action=[
        app_commands.Choice(name="開啟 (on)", value="on"),
        app_commands.Choice(name="關閉 (off)", value="off"),
    ])
    @require_rbac("sticky_roles")
    async def sticky_roles_toggle(self, interaction: discord.Interaction, action: app_commands.Choice[str]):
        await interaction.response.defer()
        is_on = action.value == "on"
        await self.bot.db.execute(
            """
            INSERT INTO sticky_role_configs (guild_id, is_enabled, updated_at)
            VALUES ($1, $2, NOW())
            ON CONFLICT (guild_id)
            DO UPDATE SET is_enabled = $2, updated_at = NOW()
            """,
            interaction.guild.id, is_on
        )
        msg = "✅ 已開啟**身分組黏著**功能（預設即為啟用狀態）。" if is_on else "🛑 已關閉**身分組黏著**功能。"
        await SafeResponse.send(interaction, msg, ephemeral=False)

    @app_commands.command(name="sticky_assign", description="為指定 User ID（含尚未入群或已退群者）預先賦予黏著身分組")
    @app_commands.describe(user_id="目標使用者的純數字 Snowflake ID", role="要預先賦予的身分組")
    @require_rbac("sticky_roles")
    async def sticky_assign(self, interaction: discord.Interaction, user_id: str, role: discord.Role):
        await interaction.response.defer()
        if not user_id.strip().isdigit():
            return await SafeResponse.send(interaction, "❌ `user_id` 必須為純數字 Snowflake ID。", ephemeral=False)

        if role.is_default() or role.managed or role >= interaction.guild.me.top_role:
            return await SafeResponse.send(interaction, f"⛔ 無法操作 {role.mention}（系統託管身分組或階層高於機器人）。", ephemeral=False)

        # 安全防線：非 Core Admin 禁止透過黏著指令預先賦予高危原生權限或已受 RBAC 授權的管理身分組
        if not is_core_admin(interaction.user):
            if role.permissions.administrator or role.permissions.manage_guild or role.permissions.manage_roles:
                return await SafeResponse.send(interaction, "⛔ 安全保護：僅限 Core Administrator DC 可預先分配具備高危管理權限的身分組。", ephemeral=False)
            is_rbac_role = await self.bot.db.fetchval(
                "SELECT 1 FROM rbac_permissions WHERE guild_id = $1 AND role_id = $2 AND status = 'ACTIVE' LIMIT 1",
                interaction.guild.id, role.id
            )
            if is_rbac_role:
                return await SafeResponse.send(interaction, f"⛔ 安全保護：{role.mention} 屬於受控管的 RBAC 管理身分組，不可透過黏著系統預先賦予。", ephemeral=False)

        target_uid = int(user_id.strip())
        guild = interaction.guild

        async with self.bot.lock.acquire(f"sticky:{guild.id}:{target_uid}", wait_timeout_ms=2000):
            row = await self.bot.db.fetchrow(
                "SELECT role_ids FROM member_sticky_roles WHERE guild_id = $1 AND user_id = $2",
                guild.id, target_uid
            )
            current_ids: list[int] = (
                json.loads(row["role_ids"]) if isinstance(row["role_ids"], str) else list(row["role_ids"])
            ) if row else []

            if role.id not in current_ids:
                current_ids.append(role.id)

            await self.bot.db.execute(
                """
                INSERT INTO member_sticky_roles (guild_id, user_id, role_ids, updated_at)
                VALUES ($1, $2, $3::jsonb, NOW())
                ON CONFLICT (guild_id, user_id)
                DO UPDATE SET role_ids = $3::jsonb, updated_at = NOW()
                """,
                guild.id, target_uid, json.dumps(current_ids)
            )

        auth_label = await get_execution_authority_label(interaction, "sticky_roles")
        # 若該成員目前剛好在伺服器內，一併立即套用
        member = guild.get_member(target_uid)
        in_guild_note = "（目標目前不在伺服器內，將於其加入／重進時自動套用）"
        if member:
            try:
                await member.add_roles(role, reason=f"Sticky assign by {interaction.user.id} | Role: {auth_label}"[:450])
                in_guild_note = "（目標目前在伺服器內，已同步即時套用）"
            except discord.HTTPException:
                pass

        await self._post_roles_log(
            "Sticky Role Assigned",
            f"執行者：{interaction.user.mention}（憑藉身分組：`{auth_label}`）\n目標 ID：`<@{target_uid}>` (`{target_uid}`)\n賦予黏著身分組：{role.mention}\n狀態：{in_guild_note}"
        )
        await SafeResponse.send(
            interaction,
            f"✅ 已為 `<@{target_uid}>` (`{target_uid}`) 登記黏著身分組 {role.mention}！\n{in_guild_note}",
            ephemeral=False
        )

    @app_commands.command(name="sticky_remove", description="從指定 User ID 的黏著清單中移除特定身分組")
    @app_commands.describe(user_id="目標使用者的純數字 Snowflake ID", role="要移除的身分組")
    @require_rbac("sticky_roles")
    async def sticky_remove(self, interaction: discord.Interaction, user_id: str, role: discord.Role):
        await interaction.response.defer()
        if not user_id.strip().isdigit():
            return await SafeResponse.send(interaction, "❌ `user_id` 必須為純數字 Snowflake ID。", ephemeral=False)

        target_uid = int(user_id.strip())
        guild = interaction.guild

        async with self.bot.lock.acquire(f"sticky:{guild.id}:{target_uid}", wait_timeout_ms=2000):
            row = await self.bot.db.fetchrow(
                "SELECT role_ids FROM member_sticky_roles WHERE guild_id = $1 AND user_id = $2",
                guild.id, target_uid
            )
            current_ids: list[int] = (
                json.loads(row["role_ids"]) if isinstance(row["role_ids"], str) else list(row["role_ids"])
            ) if row else []

            if role.id in current_ids:
                current_ids.remove(role.id)

            await self.bot.db.execute(
                "UPDATE member_sticky_roles SET role_ids = $1::jsonb, updated_at = NOW() WHERE guild_id = $2 AND user_id = $3",
                json.dumps(current_ids), guild.id, target_uid
            )

        auth_label = await get_execution_authority_label(interaction, "sticky_roles")
        member = guild.get_member(target_uid)
        if member and role in member.roles:
            try:
                await member.remove_roles(role, reason=f"Sticky remove by {interaction.user.id} | Role: {auth_label}"[:450])
            except discord.HTTPException:
                pass

        await self._post_roles_log(
            "Sticky Role Removed",
            f"執行者：{interaction.user.mention}（憑藉身分組：{auth_label}）\n目標 ID：<@{target_uid}> ({target_uid})\n移除黏著身分組：{role.mention}"
        )
        await SafeResponse.send(
            interaction,
            f"🗑️ 已將 {role.mention} 從 <@{target_uid}> ({target_uid}) 的黏著清單中移除。",
            ephemeral=False
        )

    @app_commands.command(name="sticky_inspect", description="查詢指定 User ID 目前登記的黏著身分組清單")
    @app_commands.describe(user_id="目標使用者的純數字 Snowflake ID")
    @require_rbac("sticky_roles")
    async def sticky_inspect(self, interaction: discord.Interaction, user_id: str):
        await interaction.response.defer()
        if not user_id.strip().isdigit():
            return await SafeResponse.send(interaction, "❌ user_id 必須為純數字 Snowflake ID。", ephemeral=False)
        target_uid = int(user_id.strip())

        row = await self.bot.db.fetchrow(
            "SELECT role_ids, updated_at FROM member_sticky_roles WHERE guild_id = $1 AND user_id = $2",
            interaction.guild.id, target_uid
        )
        if not row:
            return await SafeResponse.send(interaction, f"📭 <@{target_uid}> ({target_uid}) 目前沒有任何黏著身分組紀錄。", ephemeral=False)

        saved_ids: list[int] = json.loads(row["role_ids"]) if isinstance(row["role_ids"], str) else list(row["role_ids"])
        mentions = [f"<@&{rid}>" for rid in saved_ids] if saved_ids else ["無"]
        await SafeResponse.send(
            interaction,
            f"🔍 <@{target_uid}> ({target_uid}) 的黏著身分組清單：\n• {', '.join(mentions)}\n• 最後更新：{discord.utils.format_dt(row['updated_at'], 'F')}",
            ephemeral=False
        )

async def setup(bot: commands.Bot):
    await bot.add_cog(StickyRolesCog(bot))

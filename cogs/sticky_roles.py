import os
import json
import logging
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import require_rbac, is_core_admin, get_execution_authority_label, _fetch_allowed_roles
from core.response import SafeResponse
from core.log_hub import LogHub

logger = logging.getLogger("ButaiDCBot.StickyRoles")

class StickyInspectApprovalView(discord.ui.View):
    """持久化審批按鈕：普通成員發起的黏著身分組查詢，須經真正管理員點擊核准才展示"""
    def __init__(self):
        super().__init__(timeout=None)

    @staticmethod
    def _parse_footer(interaction: discord.Interaction) -> tuple[int, int] | None:
        if not interaction.message.embeds:
            return None
        footer = interaction.message.embeds[0].footer.text or ""
        parts = footer.split("|")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            return int(parts[0]), int(parts[1])
        return None

    @discord.ui.button(
        label="✅ 核准並展示查詢結果 (Core Admin)",
        style=discord.ButtonStyle.success,
        custom_id="butai:sticky:inspect_approve"
    )
    async def approve_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not is_core_admin(interaction.user):
            return await SafeResponse.send(interaction, "⛔ 權限不足：僅限真正的 Core Administrator DC 可核准此查詢。", ephemeral=True)

        await interaction.response.defer()
        parsed = self._parse_footer(interaction)
        if not parsed:
            return await SafeResponse.send(interaction, "⚠️ 無法解析查詢請求資料。", ephemeral=True)

        guild_id, target_uid = parsed
        row = await interaction.client.db.fetchrow(
            "SELECT role_ids, updated_at FROM member_sticky_roles WHERE guild_id = $1 AND user_id = $2",
            guild_id, target_uid
        )

        if not row:
            result_text = f"📭 `<@{target_uid}>` (`{target_uid}`) 目前沒有任何黏著身分組紀錄。"
        else:
            saved_ids: list[int] = json.loads(row["role_ids"]) if isinstance(row["role_ids"], str) else list(row["role_ids"])
            mentions = [f"<@&{rid}>" for rid in saved_ids] if saved_ids else ["無"]
            result_text = (
                f"• **持有黏著身分組**：{', '.join(mentions)}\n"
                f"• **最後更新時間**：{discord.utils.format_dt(row['updated_at'], 'F')}"
            )

        embed = interaction.message.embeds[0]
        embed.title = f"✅ 黏著身分組查詢結果（已由管理員核准展示）"
        embed.color = discord.Color.green()
        embed.add_field(name=f"目標對象 <@{target_uid}> (`{target_uid}`) 查詢明細", value=result_text, inline=False)
        embed.add_field(name="核准管理員", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)

        for child in self.children:
            child.disabled = True
        await interaction.message.edit(embed=embed, view=self)

    @discord.ui.button(
        label="❌ 駁回查詢",
        style=discord.ButtonStyle.danger,
        custom_id="butai:sticky:inspect_reject"
    )
    async def reject_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not is_core_admin(interaction.user):
            return await SafeResponse.send(interaction, "⛔ 權限不足：僅限真正的 Core Administrator DC 可執行駁回。", ephemeral=True)

        await interaction.response.defer()
        embed = interaction.message.embeds[0]
        embed.title = "❌ 黏著身分組查詢申請已駁回"
        embed.color = discord.Color.red()
        embed.add_field(name="駁回管理員", value=f"{interaction.user.mention} (`{interaction.user.id}`)", inline=False)
        for child in self.children:
            child.disabled = True
        await interaction.message.edit(embed=embed, view=self)


class StickyRolesCog(commands.Cog):
    """身分組黏著外掛（修復離群快照＋管理員直查／普通用戶需核准查詢）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        if self.bot.db:
            with open("schemas/08_sticky_roles.sql", "r", encoding="utf-8") as f:
                await self.bot.db.execute(f.read())
        self.bot.add_view(StickyInspectApprovalView())

    async def _post_log(self, title: str, description: str, color: discord.Color = discord.Color.teal(), guild: discord.Guild | None = None) -> None:
        target_guild = guild or (self.bot.guilds[0] if self.bot.guilds else None)
        if not target_guild:
            return
        embed = discord.Embed(title=title, description=description, color=color, timestamp=datetime.now(timezone.utc))
        await LogHub.send(self.bot, target_guild, embed, category="roles")

    async def _can_direct_inspect(self, member: discord.Member) -> bool:
        """判斷是否為真正的 Core Admin 或已獲 RBAC 授權的管理員"""
        if is_core_admin(member):
            return True
        if getattr(self.bot, "db", None):
            allowed_ids = await _fetch_allowed_roles(self.bot, member.guild.id, "sticky_roles")
            if {r.id for r in member.roles}.intersection(allowed_ids):
                return True
        return False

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

        async with self.bot.lock.acquire(f"sticky:{member.guild.id}:{member.id}", wait_timeout_ms=2000):
            await self.bot.db.execute(
                """
                INSERT INTO member_sticky_roles (guild_id, user_id, role_ids, updated_at)
                VALUES ($1, $2, $3::jsonb, NOW())
                ON CONFLICT (guild_id, user_id)
                DO UPDATE SET role_ids = $3::jsonb, updated_at = NOW()
                """,
                member.guild.id, member.id, json.dumps(safe_role_ids)
            )

        if safe_role_ids:
            mentions = ", ".join(f"<@&{rid}>" for rid in safe_role_ids)
            await self._post_log(
                "Sticky Roles Snapshot Saved",
                f"成員 **{member.name}** (`{member.id}`) 離開伺服器，已自動快照保存黏著身分組：{mentions}"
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

        async with self.bot.lock.acquire(f"sticky:{member.guild.id}:{member.id}", wait_timeout_ms=2000):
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
            skipped_reasons: list[str] = []

            for rid in saved_ids:
                if rid in protected_rbac_ids and not is_core_admin(member):
                    skipped_reasons.append(f"<@&{rid}> (受控管RBAC身分組)")
                    continue
                role = member.guild.get_role(rid)
                if not role:
                    continue
                if role.managed or role >= bot_top_role:
                    skipped_reasons.append(f"{role.mention} (階層高於機器人)")
                    continue
                roles_to_restore.append(role)

            if roles_to_restore:
                try:
                    await member.add_roles(*roles_to_restore, reason="Sticky roles auto-restore on join/rejoin")
                    mentions = ", ".join(r.mention for r in roles_to_restore)
                    skip_note = f"\n⚠️ 略過項目：{', '.join(skipped_reasons)}" if skipped_reasons else ""
                    await self._post_log(
                        "Sticky Roles Restored",
                        f"成員 {member.mention} (`{member.id}`) 加入／重進伺服器，已自動恢復黏著身分組：{mentions}{skip_note}",
                        color=discord.Color.green()
                    )
                except discord.HTTPException as e:
                    logger.error(f"❌ 恢復黏著身分組失敗 ({member.id}): {e}")
                    await self._post_log(
                        "❌ Sticky Roles Restore Failed",
                        f"嘗試為 {member.mention} (`{member.id}`) 恢復黏著身分組時發生 Discord API 錯誤：`{e}`",
                        color=discord.Color.red()
                    )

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
        msg = "✅ 已開啟身分組黏著功能（預設即為啟用狀態）。" if is_on else "🛑 已關閉身分組黏著功能。"
        await SafeResponse.send(interaction, msg, ephemeral=False)

    @app_commands.command(name="sticky_assign", description="為指定 User ID（含尚未入群或已退群者）預先賦予黏著身分組")
    @app_commands.describe(user_id="目標使用者的純數字 Snowflake ID", role="要預先賦予的身分組")
    @require_rbac("sticky_assign")
    async def sticky_assign(self, interaction: discord.Interaction, user_id: str, role: discord.Role):
        await interaction.response.defer()
        if not user_id.strip().isdigit():
            return await SafeResponse.send(interaction, "❌ `user_id` 必須為純數字 Snowflake ID。", ephemeral=False)
        if role.is_default() or role.managed or role >= interaction.guild.me.top_role:
            return await SafeResponse.send(interaction, f"⛔ 無法操作 {role.mention}（系統託管身分組或階層高於機器人）。", ephemeral=False)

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

        auth_label = await get_execution_authority_label(interaction, "sticky_assign")
        member = guild.get_member(target_uid)
        in_guild_note = "（目標目前不在伺服器內，將於其加入／重進時自動套用）"
        if member:
            try:
                await member.add_roles(role, reason=f"Sticky assign by {interaction.user.id} | Role: {auth_label}"[:450])
                in_guild_note = "（目標目前在伺服器內，已同步即時套用）"
            except discord.HTTPException:
                pass

        await self._post_log(
            "Sticky Role Assigned",
            f"執行者：{interaction.user.mention}（憑藉身分組：{auth_label}）\n目標 ID：<@{target_uid}> (`{target_uid}`)\n賦予黏著身分組：{role.mention}\n狀態：{in_guild_note}"
        )
        await SafeResponse.send(
            interaction,
            f"✅ 已為 <@{target_uid}> (`{target_uid}`) 登記黏著身分組 {role.mention}！\n{in_guild_note}",
            ephemeral=False
        )

    @app_commands.command(name="sticky_remove", description="從指定 User ID 的黏著清單中移除特定身分組")
    @app_commands.describe(user_id="目標使用者的純數字 Snowflake ID", role="要移除的身分組")
    @require_rbac("sticky_remove")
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

        auth_label = await get_execution_authority_label(interaction, "sticky_remove")
        member = guild.get_member(target_uid)
        if member and role in member.roles:
            try:
                await member.remove_roles(role, reason=f"Sticky remove by {interaction.user.id} | Role: {auth_label}"[:450])
            except discord.HTTPException:
                pass

        await self._post_log(
            "Sticky Role Removed",
            f"執行者：{interaction.user.mention}（憑藉身分組：{auth_label}）\n目標 ID：<@{target_uid}> (`{target_uid}`)\n移除黏著身分組：{role.mention}"
        )
        await SafeResponse.send(
            interaction,
            f"🗑️ 已將 {role.mention} 從 <@{target_uid}> (`{target_uid}`) 的黏著清單中移除。",
            ephemeral=False
        )

    @app_commands.command(name="sticky_inspect", description="查詢指定 User ID 的黏著身分組（管理員可直接查看；普通成員須經管理員點擊核准）")
    @app_commands.describe(user_id="目標使用者的純數字 Snowflake ID")
    async def sticky_inspect(self, interaction: discord.Interaction, user_id: str):
        await interaction.response.defer()
        if not user_id.strip().isdigit():
            return await SafeResponse.send(interaction, "❌ `user_id` 必須為純數字 Snowflake ID。", ephemeral=False)

        target_uid = int(user_id.strip())
        member = interaction.user if isinstance(interaction.user, discord.Member) else None

        # 1. 若為真正的管理員 ➔ 立即直接展示查詢結果
        if member and await self._can_direct_inspect(member):
            row = await self.bot.db.fetchrow(
                "SELECT role_ids, updated_at FROM member_sticky_roles WHERE guild_id = $1 AND user_id = $2",
                interaction.guild.id, target_uid
            )
            if not row:
                return await SafeResponse.send(interaction, f"📭 <@{target_uid}> (`{target_uid}`) 目前沒有任何黏著身分組紀錄。", ephemeral=False)
            saved_ids: list[int] = json.loads(row["role_ids"]) if isinstance(row["role_ids"], str) else list(row["role_ids"])
            mentions = [f"<@&{rid}>" for rid in saved_ids] if saved_ids else ["無"]
            embed = discord.Embed(
                title="🔍 黏著身分組查詢結果（管理員直查）",
                description=(
                    f"• **目標對象**：<@{target_uid}> (`{target_uid}`)\n"
                    f"• **持有黏著身分組**：{', '.join(mentions)}\n"
                    f"• **最後更新時間**：{discord.utils.format_dt(row['updated_at'], 'F')}"
                ),
                color=discord.Color.blurple()
            )
            return await SafeResponse.send(interaction, embed=embed, ephemeral=False)

        # 2. 若為普通成員 ➔ 發送審批卡片，必須經真正的管理員點擊「核准」才會展示
        req_embed = discord.Embed(
            title="⏳ 黏著身分組查詢申請（等待管理員核准）",
            description=(
                f"普通成員 {interaction.user.mention} (`{interaction.user.id}`) 申請查詢以下使用者的黏著身分組紀錄：\n"
                f"• **申請查詢目標**：<@{target_uid}> (`{target_uid}`)\n\n"
                f"🔒 基於隱私與安全規範，須由 **Core Administrator DC** 點擊下方按鈕核准後才會展示結果。"
            ),
            color=discord.Color.gold()
        )
        req_embed.set_footer(text=f"{interaction.guild.id}|{target_uid}")
        await interaction.followup.send(embed=req_embed, view=StickyInspectApprovalView())

    @app_commands.command(name="sticky_sync_all", description="批量更新所有已黏著成員的身分組（支援全庫置換、全體追加/移除、或一鍵快照全服現況）")
    @app_commands.choices(mode=[
        app_commands.Choice(name="1. 批量置換身分組 (將舊身分組換為新身分組)", value="replace"),
        app_commands.Choice(name="2. 批量追加身分組 (為所有已黏著名單加上此身分組)", value="add"),
        app_commands.Choice(name="3. 批量移除身分組 (從所有已黏著名單拔除此身分組)", value="remove"),
        app_commands.Choice(name="4. 一鍵快照全服線上成員現有身分組進黏著庫", value="snapshot_guild"),
    ])
    @app_commands.describe(
        mode="選擇批量更新模式",
        target_role="目標身分組（置換模式時為「舊身分組」，追加/移除模式時為「操作身分組」）",
        new_role="新身分組（僅「批量置換」模式需要填寫）"
    )
    @require_rbac("sticky_sync_all")
    async def sticky_sync_all(
        self,
        interaction: discord.Interaction,
        mode: app_commands.Choice[str],
        target_role: discord.Role | None = None,
        new_role: discord.Role | None = None
    ):
        await interaction.response.defer()
        guild = interaction.guild
        op = mode.value
        auth_label = await get_execution_authority_label(interaction, "sticky_sync_all")

        if op == "snapshot_guild":
            updated_users = 0
            for m in guild.members:
                if m.bot:
                    continue
                safe_ids = [
                    r.id for r in m.roles
                    if not r.is_default() and not r.managed
                    and not r.permissions.administrator and not r.permissions.manage_guild and not r.permissions.manage_roles
                ]
                await self.bot.db.execute(
                    """
                    INSERT INTO member_sticky_roles (guild_id, user_id, role_ids, updated_at)
                    VALUES ($1, $2, $3::jsonb, NOW())
                    ON CONFLICT (guild_id, user_id) DO UPDATE SET role_ids = $3::jsonb, updated_at = NOW()
                    """,
                    guild.id, m.id, json.dumps(safe_ids)
                )
                updated_users += 1

            await self._post_log(
                "Sticky Roles Guild Snapshot",
                f"執行者：{interaction.user.mention}（憑藉身分組：`{auth_label}`）\n動作：一鍵快照全服線上成員身分組，共更新 `{updated_users}` 筆黏著紀錄。"
            )
            return await SafeResponse.send(interaction, f"✅ 已完成全服線上成員身分組快照更新，共同步 **`{updated_users}`** 位成員的黏著清單！", ephemeral=False)

        if not target_role:
            return await SafeResponse.send(interaction, "⚠️ 此模式必須指定 `target_role`。", ephemeral=False)
        if op == "replace" and not new_role:
            return await SafeResponse.send(interaction, "⚠️ 「批量置換」模式必須同時指定 `new_role`。", ephemeral=False)

        rows = await self.bot.db.fetch("SELECT user_id, role_ids FROM member_sticky_roles WHERE guild_id = $1", guild.id)
        affected_count = 0

        for r in rows:
            uid = r["user_id"]
            rids: list[int] = json.loads(r["role_ids"]) if isinstance(r["role_ids"], str) else list(r["role_ids"])
            changed = False

            if op == "replace" and target_role.id in rids:
                rids = [new_role.id if x == target_role.id else x for x in rids]
                rids = list(dict.fromkeys(rids))
                changed = True
            elif op == "add" and target_role.id not in rids:
                rids.append(target_role.id)
                changed = True
            elif op == "remove" and target_role.id in rids:
                rids.remove(target_role.id)
                changed = True

            if changed:
                await self.bot.db.execute(
                    "UPDATE member_sticky_roles SET role_ids = $1::jsonb, updated_at = NOW() WHERE guild_id = $2 AND user_id = $3",
                    json.dumps(rids), guild.id, uid
                )
                affected_count += 1
                member = guild.get_member(uid)
                if member:
                    try:
                        if op == "replace":
                            await member.remove_roles(target_role, reason=f"Sticky batch replace by {interaction.user.id}")
                            await member.add_roles(new_role, reason=f"Sticky batch replace by {interaction.user.id}")
                        elif op == "add":
                            await member.add_roles(target_role, reason=f"Sticky batch add by {interaction.user.id}")
                        elif op == "remove":
                            await member.remove_roles(target_role, reason=f"Sticky batch remove by {interaction.user.id}")
                    except discord.HTTPException:
                        pass

        await self._post_log(
            "Sticky Roles Batch Updated",
            f"執行者：{interaction.user.mention}（憑藉身分組：`{auth_label}`）\n模式：`{mode.name}`\n受影響黏著人數：`{affected_count}` 人"
        )
        await SafeResponse.send(interaction, f"✅ 批量更新完成！共更新了 **`{affected_count}`** 位已黏著成員的身分組紀錄（在群成員已同步即時套用）。", ephemeral=False)

async def setup(bot: commands.Bot):
    await bot.add_cog(StickyRolesCog(bot))

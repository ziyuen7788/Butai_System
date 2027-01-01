import os
import json
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import is_core_admin, get_execution_authority_label
from core.response import SafeResponse
from core.rbac_audit import record_rbac_audit

async def _find_ticket_table(db) -> str | None:
    return await db.fetchval(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename LIKE 'ticket%config%' LIMIT 1"
    )

class ConfigResetSelect(discord.ui.Select):
    """持久化下拉選單：僅限 Core Admin 一鍵重設／清空指定模組的默認配置"""
    def __init__(self):
        options = [
            discord.SelectOption(label="👋 重設：入群階梯審核流程 (Onboarding)", value="ONBOARDING", description="清空入群臨時身分組與論壇階梯審核設定"),
            discord.SelectOption(label="🛡️ 重設：身分組黏著系統 (Sticky Roles)", value="STICKY", description="清空黏著開關與全庫已儲存的離群身分組快照"),
            discord.SelectOption(label="🎉 重設：迎新系統設定 (Welcome)", value="WELCOME", description="清空已綁定的專屬迎新頻道與啟用狀態"),
            discord.SelectOption(label="🎫 重設：工單系統配置 (Ticket)", value="TICKET", description="關閉並清空所有已啟用工單的頻道配置"),
            discord.SelectOption(label="⚖️ 重設：動態指令權限授權 (RBAC)", value="RBAC", description="撤銷並清空所有一般身分組的動態指令授權"),
        ]
        super().__init__(
            placeholder="🗑️ 管理員專用：選擇要一鍵重設／清空的模組默認配置...",
            min_values=1,
            max_values=1,
            options=options,
            custom_id="butai:config:reset_select"
        )

    async def callback(self, interaction: discord.Interaction):
        if not isinstance(interaction.user, discord.Member) or not is_core_admin(interaction.user):
            return await SafeResponse.send(
                interaction, "⛔ 權限不足：僅限 Core Administrator DC 可執行一鍵重設模組配置。", ephemeral=True
            )

        await interaction.response.defer(ephemeral=False)
        bot = interaction.client
        gid = interaction.guild.id
        choice = self.values[0]
        auth_label = await get_execution_authority_label(interaction, "config_status")

        if choice == "ONBOARDING":
            await bot.db.execute("DELETE FROM onboarding_forum_configs WHERE guild_id = $1", gid)
            label = "👋 入群階梯審核流程 (Onboarding)"
        elif choice == "STICKY":
            await bot.db.execute("DELETE FROM sticky_role_configs WHERE guild_id = $1", gid)
            await bot.db.execute("DELETE FROM member_sticky_roles WHERE guild_id = $1", gid)
            label = "🛡️ 身分組黏著系統 (Sticky Roles)"
        elif choice == "WELCOME":
            await bot.db.execute("DELETE FROM welcome_configs WHERE guild_id = $1", gid)
            label = "🎉 迎新系統設定 (Welcome)"
        elif choice == "TICKET":
            t_tbl = await _find_ticket_table(bot.db)
            if t_tbl:
                await bot.db.execute(f"DELETE FROM {t_tbl} WHERE guild_id = $1", gid)
            label = "🎫 工單系統配置 (Ticket)"
        elif choice == "RBAC":
            async with bot.db.acquire() as conn:
                async with conn.transaction():
                    deleted = await conn.fetch(
                        "DELETE FROM rbac_permissions WHERE guild_id = $1 RETURNING role_id, command_name",
                        gid
                    )
                    for row in deleted:
                        await record_rbac_audit(
                            conn,
                            guild_id=gid,
                            action="RESET",
                            role_id=row["role_id"],
                            command_name=row["command_name"],
                            operator_id=interaction.user.id,
                            authority_role=auth_label,
                        )
            if getattr(bot, "redis", None):
                try:
                    keys = await bot.redis.keys(f"rbac:active:{gid}:*")
                    if keys:
                        await bot.redis.delete(*keys)
                except Exception:
                    pass
            label = "⚖️ 動態指令權限授權 (RBAC)"
        else:
            return

        audit_val = os.getenv("LOG_AUDIT_ID", "").strip()
        if audit_val.isdigit():
            ch = interaction.guild.get_channel_or_thread(int(audit_val))
            if ch:
                log_embed = discord.Embed(
                    title="🗑️ 模組默認配置已一鍵重設清空",
                    description=(
                        f"• **重設模組**：{label}\n"
                        f"• **執行者**：{interaction.user.mention} (`{interaction.user.id}`)\n"
                        f"• **憑藉授權身分組**：`{auth_label}`"
                    ),
                    color=discord.Color.red(),
                    timestamp=datetime.now(timezone.utc)
                )
                try:
                    await ch.send(embed=log_embed)
                except discord.HTTPException:
                    pass

        await SafeResponse.send(
            interaction,
            f"🗑️ 已完成 **{label}** 的一鍵重設！所有已儲存的默認配置均已清空並寫入審計日誌。",
            ephemeral=False
        )

class ConfigControlView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)
        self.add_item(ConfigResetSelect())

class ConfigViewerCog(commands.Cog):
    """全系統默認配置與自動化處理流程統一查詢與一鍵重設引擎"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(ConfigControlView())

    @app_commands.command(name="config_status", description="調取伺服器目前已儲存的所有默認處理流程與各模組配置狀態（附一鍵重設選單）")
    @app_commands.describe(module="選擇要查看的特定模組（留空則顯示全系統所有模組總覽）")
    @app_commands.choices(module=[
        app_commands.Choice(name="🌐 全部模組總覽 (ALL)", value="ALL"),
        app_commands.Choice(name="👋 入群階梯審核流程 (Onboarding)", value="ONBOARDING"),
        app_commands.Choice(name="🛡️ 身分組黏著狀態 (Sticky Roles)", value="STICKY"),
        app_commands.Choice(name="🎉 迎新系統設定 (Welcome)", value="WELCOME"),
        app_commands.Choice(name="🎫 工單系統配置 (Ticket)", value="TICKET"),
        app_commands.Choice(name="🏛️ 選舉自動化規則 (Election)", value="ELECTION"),
        app_commands.Choice(name="⚖️ 動態權限授權總表 (RBAC)", value="RBAC"),
    ])
    async def config_status(self, interaction: discord.Interaction, module: app_commands.Choice[str] | None = None):
        deferred = False
        try:
            await interaction.response.defer()
            deferred = True
        except discord.NotFound:
            pass
        if not self.bot.db or not interaction.guild:
            return await SafeResponse.send(interaction, "⚠️ 資料庫未連線，無法讀取配置。", ephemeral=False)

        target = module.value if module else "ALL"
        gid = interaction.guild.id
        embeds: list[discord.Embed] = []

        # 1. 入群階梯審核流程 (Onboarding)
        if target in ("ALL", "ONBOARDING"):
            raw_cfg = await self.bot.db.fetchrow("SELECT * FROM onboarding_forum_configs WHERE guild_id = $1", gid)
            cfg = dict(raw_cfg) if raw_cfg else {}
            if not cfg or not cfg.get("is_enabled"):
                desc = "🛑 **狀態**：尚未啟用或未設定默認入群流程（可使用 `/onboarding_setup` 配置）。"
            else:
                temp_str = f"<@&{cfg['temp_role_id']}>" if cfg.get("temp_role_id") else "無"
                rev_str = f"<@&{cfg['reviewer_role_id']}>" if cfg.get("reviewer_role_id") else "僅 Core Admin"
                l1_mins = cfg.get("l1_duration_mins") or (cfg.get("l1_duration_hours", 72) * 60)
                l1_rem = f"｜移除：<@&{cfg['l1_remove_role_id']}>" if cfg.get("l1_remove_role_id") else "｜不移除舊身分"
                desc = (
                    f"🟢 **狀態**：已啟用並儲存為默認規則\n"
                    f"• **進群默認臨時身分組**：{temp_str}\n"
                    f"• **審核表決團隊**：{rev_str}\n"
                    f"• **第 1 級階梯**：<#{cfg['l1_forum_id']}> ➔ 頒發 <@&{cfg['l1_role_id']}>{l1_rem}（淨票門檻 `{cfg['l1_target_votes']}` 票｜期限 `{l1_mins}` 分鐘）\n"
                )
                if cfg.get("l2_forum_id") and cfg.get("l2_role_id"):
                    l2_mins = cfg.get("l2_duration_mins") or (cfg.get("l2_duration_hours", 72) * 60)
                    l2_rem = f"｜移除：<@&{cfg['l2_remove_role_id']}>" if cfg.get("l2_remove_role_id") else "｜不移除舊身分"
                    desc += f"• **第 2 級階梯**：<#{cfg['l2_forum_id']}> ➔ 頒發 <@&{cfg['l2_role_id']}>{l2_rem}（淨票門檻 `{cfg['l2_target_votes']}` 票｜期限 `{l2_mins}` 分鐘）\n"
                desc += f"• **最後更新**：{discord.utils.format_dt(cfg['updated_at'], 'F')}"
            embeds.append(discord.Embed(title="👋 入群階梯審核流程 (Onboarding)", description=desc, color=discord.Color.gold()))

        # 2. 身分組黏著狀態 (Sticky Roles)
        if target in ("ALL", "STICKY"):
            st_cfg = await self.bot.db.fetchrow("SELECT is_enabled FROM sticky_role_configs WHERE guild_id = $1", gid)
            is_on = st_cfg["is_enabled"] if st_cfg else True
            total_sticky = await self.bot.db.fetchval("SELECT COUNT(*) FROM member_sticky_roles WHERE guild_id = $1", gid) or 0
            desc = (
                f"{'🟢 **狀態**：已啟用（成員離群自動快照、入群自動恢復）' if is_on else '🛑 **狀態**：已關閉'}\n"
                f"• **已登記黏著成員數**：`{total_sticky}` 人\n"
                f"• **管理指令**：`/sticky_assign`、`/sticky_remove`、`/sticky_inspect`、`/sticky_sync_all`"
            )
            embeds.append(discord.Embed(title="🛡️ 身分組黏著系統 (Sticky Roles)", description=desc, color=discord.Color.teal()))

        # 3. 迎新系統設定 (Welcome)
        if target in ("ALL", "WELCOME"):
            w_cfg = await self.bot.db.fetchrow("SELECT channel_id, is_enabled, updated_at FROM welcome_configs WHERE guild_id = $1", gid)
            if not w_cfg or not w_cfg["channel_id"]:
                desc = "⚪ **狀態**：尚未設定專屬迎新頻道（可使用 `/welcome` 配置）。"
            elif not w_cfg["is_enabled"]:
                desc = f"🛑 **狀態**：已停用（原綁定頻道：<#{w_cfg['channel_id']}>）"
            else:
                desc = (
                    f"🟢 **狀態**：已啟用\n"
                    f"• **專屬迎新頻道**：<#{w_cfg['channel_id']}>\n"
                    f"• **最後更新時間**：{discord.utils.format_dt(w_cfg['updated_at'], 'F')}"
                )
            embeds.append(discord.Embed(title="🎉 迎新系統設定 (Welcome)", description=desc, color=discord.Color.green()))

        # 4. 工單系統配置 (Ticket)
        if target in ("ALL", "TICKET"):
            t_tbl = await _find_ticket_table(self.bot.db)
            t_rows = []
            ch_mentions = []
            if t_tbl:
                try:
                    t_rows = await self.bot.db.fetch(f"SELECT * FROM {t_tbl} WHERE guild_id = $1", gid)
                    for raw_r in t_rows:
                        r = dict(raw_r)
                        if r.get("is_enabled") is False:
                            continue
                        cid = r.get("channel_id") or r.get("forum_id") or r.get("category_id") or r.get("panel_channel_id")
                        if cid:
                            ch_mentions.append(f"<#{cid}>")
                except Exception:
                    pass
            if not ch_mentions:
                desc = "⚪ **狀態**：目前尚無開啟私人工單功能的頻道（可使用 `/ticket channel action:on` 開啟）。"
            else:
                desc = f"🟢 **已開啟工單功能之頻道**：{'、'.join(ch_mentions)}"
            embeds.append(discord.Embed(title="🎫 行政與申訴工單配置 (Ticket)", description=desc, color=discord.Color.blurple()))

        # 5. 選舉自動化規則 (Election)
        if target in ("ALL", "ELECTION"):
            e_rows = await self.bot.db.fetch(
                "SELECT id, title, status, elector_number, max_votes, reg_tag_name, position_tag_name FROM elections WHERE guild_id = $1 AND status IN ('DRAFT', 'ACTIVE') ORDER BY id DESC LIMIT 5",
                gid
            )
            if not e_rows:
                desc = "⚪ **狀態**：目前沒有進行中或草稿狀態的選舉（可使用 `/election` 建立）。"
            else:
                lines = []
                for raw_r in e_rows:
                    r = dict(raw_r)
                    tag_info = f"標籤：`{r['reg_tag_name']}`" if r.get("reg_tag_name") else "手動提名"
                    if r.get("position_tag_name"):
                        tag_info += f"+`{r['position_tag_name']}`"
                    lines.append(f"• **#{r['id']}** {r['title']} `[{r['status']}]`｜應選 {r['elector_number']} 席／可投 {r['max_votes']} 票｜{tag_info}")
                desc = "\n".join(lines)
            embeds.append(discord.Embed(title="🏛️ 選舉自動化系統 (Election)", description=desc, color=discord.Color.dark_gold()))

        # 6. 動態權限授權總表 (RBAC)
        if target in ("ALL", "RBAC"):
            r_rows = await self.bot.db.fetch(
                "SELECT role_id, command_name, status FROM rbac_permissions WHERE guild_id = $1 ORDER BY status ASC, command_name ASC",
                gid
            )
            if not r_rows:
                desc = "⚪ **狀態**：尚未授權任何一般身分組執行管理指令（目前僅限 Core Administrator DC）。"
            else:
                active_lines = [f"• `/{r['command_name']}` ➔ <@&{r['role_id']}>" for r in r_rows if r["status"] == "ACTIVE"]
                pending_lines = [f"• `/{r['command_name']}` ➔ <@&{r['role_id']}> `(待核定)`" for r in r_rows if r["status"] == "PENDING"]
                desc = "\n".join((active_lines + pending_lines)[:25])
            embeds.append(discord.Embed(title="⚖️ 動態指令權限授權總表 (RBAC)", description=desc, color=discord.Color.purple()))

        payload = dict(
            content=f"📊 **{interaction.guild.name}** — 伺服器默認處理流程與系統配置狀態報告：",
            embeds=embeds[:10],
            view=ConfigControlView()
        )
        if deferred:
            await interaction.followup.send(**payload)
        elif interaction.channel:
            await interaction.channel.send(**payload)

async def setup(bot: commands.Bot):
    await bot.add_cog(ConfigViewerCog(bot))

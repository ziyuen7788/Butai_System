import os
import json
import logging
from datetime import datetime, timedelta, timezone
import discord
from discord import app_commands
from discord.ext import commands, tasks

from core.guards import require_rbac, is_core_admin, get_or_fetch_member, get_execution_authority_label
from core.response import SafeResponse
from core.log_hub import LogHub

logger = logging.getLogger("ButaiDCBot.Onboarding")

def _parse_id_list(raw) -> list[int]:
    if isinstance(raw, list):
        return [int(x) for x in raw]
    if isinstance(raw, str):
        return [int(x) for x in json.loads(raw)]
    return []

class ForumReviewView(discord.ui.View):
    """原版「通過 / 拒絕」審核按鈕卡片（期限內隨時可改投，期限屆滿或手動結算後統一核定）"""
    def __init__(self):
        super().__init__(timeout=None)

    @staticmethod
    def _extract_app_id(interaction: discord.Interaction) -> int | None:
        if not interaction.message.embeds:
            return None
        footer = interaction.message.embeds[0].footer.text or ""
        if footer.startswith("ONBOARD_APP:"):
            val = footer.split(":")[1].strip()
            return int(val) if val.isdigit() else None
        return None

    @discord.ui.button(label="通過", style=discord.ButtonStyle.success, custom_id="butai:onboard_forum:yes")
    async def yes_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        cog: OnboardingCog | None = interaction.client.get_cog("OnboardingCog")
        app_id = self._extract_app_id(interaction)
        if cog and app_id:
            await cog.process_vote(interaction, app_id, vote_yes=True)

    @discord.ui.button(label="拒絕", style=discord.ButtonStyle.danger, custom_id="butai:onboard_forum:no")
    async def no_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        cog: OnboardingCog | None = interaction.client.get_cog("OnboardingCog")
        app_id = self._extract_app_id(interaction)
        if cog and app_id:
            await cog.process_vote(interaction, app_id, vote_yes=False)

class OnboardingCog(commands.Cog):
    """原版論壇階梯審核引擎（期限屆滿統一結算制＋淨票數計票＋手動提早截止歸檔）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        if self.bot.db:
            for sql_file in ("schemas/18_onboarding_forum_flow.sql", "schemas/19_onboarding_deadline_net_votes.sql"):
                with open(sql_file, "r", encoding="utf-8") as f:
                    await self.bot.db.execute(f.read())
        self.bot.add_view(ForumReviewView())
        self.expiry_watcher.start()

    async def cog_unload(self) -> None:
        self.expiry_watcher.cancel()

    async def _log_event(self, title: str, description: str, color: discord.Color = discord.Color.blurple(), guild: discord.Guild | None = None) -> None:
        target_guild = guild or (self.bot.guilds[0] if self.bot.guilds else None)
        if not target_guild:
            return
        embed = discord.Embed(title=title, description=description, color=color, timestamp=datetime.now(timezone.utc))
        await LogHub.send(self.bot, target_guild, embed, category="roles")

    @staticmethod
    def _build_review_embed(
        app_row,
        req_votes: int,
        yes_ids: list[int],
        no_ids: list[int],
        status_override: str | None = None
    ) -> discord.Embed:
        st = status_override or app_row["status"]
        level = app_row["level"]
        card_title = "正式成員審核" if level == 1 else "選民審核"
        net_votes = len(yes_ids) - len(no_ids)

        if st == "APPROVED":
            status_line = "**審核已通過（核定達標並完成身分頒發）**"
            color = discord.Color.green()
        elif st == "ROLE_FAILED":
            status_line = "**⚠️ 審核票數已達標，但自動頒發身分組失敗（需管理員補發或執行重試）**"
            color = discord.Color.orange()
        elif st == "EXPIRED":
            status_line = "**審核未通過／已截止（淨票數未達門檻）**"
            color = discord.Color.red()
        else:
            status_line = "**審核表決進行中（期限內可隨時改投或反對，屆滿後統一結算）**"
            color = discord.Color.gold()

        yes_str = "、".join(f"<@{uid}>" for uid in yes_ids) if yes_ids else "無"
        no_str = "、".join(f"<@{uid}>" for uid in no_ids) if no_ids else "無"

        embed = discord.Embed(
            title=card_title,
            description=status_line,
            color=color,
            timestamp=app_row["deadline_at"]
        )
        embed.add_field(name="申請成員", value=f"<@{app_row['applicant_id']}>", inline=True)
        embed.add_field(name="目前淨票數", value=f"**`{net_votes}`** / `{req_votes}`（贊成 {len(yes_ids)}・反對 {len(no_ids)}）", inline=True)
        embed.add_field(name="結算期限", value=discord.utils.format_dt(app_row["deadline_at"], "R"), inline=True)
        embed.add_field(name="通過", value=yes_str, inline=False)
        embed.add_field(name="拒絕", value=no_str, inline=False)
        embed.set_footer(text=f"ONBOARD_APP:{app_row['id']}")
        return embed

    async def _finalize_app(
        self,
        guild: discord.Guild,
        app_id: int,
        trigger_source: str = "審核期限已屆滿"
    ) -> tuple[bool, bool, str]:
        """統一結算或補發單筆入群／選民審核申請。回傳 (是否成功執行, 是否通過並發放, 摘要訊息)"""
        async with self.bot.lock.acquire(f"onboard_app:{app_id}", wait_timeout_ms=0):
            fresh = await self.bot.db.fetchrow("SELECT * FROM onboarding_forum_apps WHERE id = $1 AND guild_id = $2", app_id, guild.id)
            if not fresh or fresh["status"] not in ("PENDING", "ROLE_FAILED"):
                return False, False, "⚠️ 找不到該審核申請，或該申請已經完成結算歸檔。"

            cfg = await self.bot.db.fetchrow("SELECT * FROM onboarding_forum_configs WHERE guild_id = $1", guild.id)
            req_votes = (cfg["l1_target_votes"] if fresh["level"] == 1 else cfg["l2_target_votes"]) if cfg else 1
            yes_ids = _parse_id_list(fresh["yes_voters"])
            no_ids = _parse_id_list(fresh["no_voters"])
            net_votes = len(yes_ids) - len(no_ids)

            passed = net_votes >= req_votes
            target_rid = (cfg["l1_role_id"] if fresh["level"] == 1 else cfg["l2_role_id"]) if cfg else None
            remove_rid = (cfg.get("l1_remove_role_id") if fresh["level"] == 1 else cfg.get("l2_remove_role_id")) if cfg else None

            target_role = guild.get_role(target_rid) if target_rid else None
            remove_role = guild.get_role(remove_rid) if remove_rid else None
            role_applied = True
            role_fail_reason = ""

            if passed:
                if not target_role:
                    role_applied = False
                    role_fail_reason = "目標身分組未設定或已被刪除，無法頒發"
                else:
                    applicant = await get_or_fetch_member(guild, fresh["applicant_id"])
                    if not applicant:
                        role_applied = False
                        role_fail_reason = "申請人已不在伺服器內，無法自動頒發身分組"
                    else:
                        new_roles = list(applicant.roles)
                        if target_role not in new_roles:
                            new_roles.append(target_role)
                        if remove_role and remove_role in new_roles:
                            new_roles.remove(remove_role)
                        try:
                            await applicant.edit(roles=new_roles, reason=f"Onboarding L{fresh['level']} settled ({trigger_source}) | app #{fresh['id']}"[:450])
                        except discord.HTTPException as e:
                            role_applied = False
                            role_fail_reason = f"Discord API 權限或網路錯誤：{e}"
                            logger.error(f"❌ Onboarding 頒發身分組失敗 (app #{fresh['id']}): {e}")

            final_status = ("APPROVED" if role_applied else "ROLE_FAILED") if passed else "EXPIRED"
            await self.bot.db.execute("UPDATE onboarding_forum_apps SET status = $1 WHERE id = $2", final_status, fresh["id"])

            thread = guild.get_thread(fresh["thread_id"])
            if thread:
                new_prefix = ("[已通過]" if role_applied else "[需補發身分]") if passed else "[已過期]"
                try:
                    await thread.edit(name=f"{new_prefix} {fresh['original_title']}"[:100])
                except discord.HTTPException:
                    pass

                if fresh["panel_message_id"]:
                    try:
                        p_msg = await thread.fetch_message(fresh["panel_message_id"])
                        final_embed = self._build_review_embed(fresh, req_votes, yes_ids, no_ids, status_override=final_status)
                        view = ForumReviewView()
                        for item in view.children:
                            item.disabled = True
                        await p_msg.edit(embed=final_embed, view=view)
                    except discord.HTTPException:
                        pass

                try:
                    if passed and role_applied:
                        role_msg = f"，已自動頒發 {target_role.mention}" if target_role else ""
                        rem_msg = f"（並移除 {remove_role.mention}）" if remove_role else ""
                        await thread.send(f"🎉 **{trigger_source}**，最終淨票數 **`{net_votes}/{req_votes}`** 達標！恭喜 <@{fresh['applicant_id']}> 通過審核{role_msg}{rem_msg}。")
                    elif passed and not role_applied:
                        await thread.send(f"⚠️ **{trigger_source}**，淨票數 **`{net_votes}/{req_votes}`** 達標，但自動頒發身分組失敗（原因：`{role_fail_reason}`），請管理員修正後執行 `/onboarding_retry app_id:{fresh['id']}` 補發！")
                    else:
                        await thread.send(f"🛑 **{trigger_source}**，最終淨票數為 **`{net_votes}/{req_votes}`**（未達通過門檻），本申請已歸檔為未通過。")
                except discord.HTTPException:
                    pass

            status_title = (
                f"✅ 階梯審核核定通過（第 {fresh['level']} 級｜#{fresh['id']}）" if (passed and role_applied)
                else f"⚠️ 階梯審核達標但身分頒發失敗（第 {fresh['level']} 級｜#{fresh['id']}）" if passed
                else f"❌ 階梯審核核定未通過（第 {fresh['level']} 級｜#{fresh['id']}）"
            )
            await self._log_event(
                status_title,
                (
                    f"• **結算來源**：{trigger_source}\n"
                    f"• **申請成員**：<@{fresh['applicant_id']}> (`{fresh['applicant_id']}`)\n"
                    f"• **最終淨票數**：`{net_votes}/{req_votes}`（通過 `{len(yes_ids)}` 票｜拒絕 `{len(no_ids)}` 票）\n"
                    f"• **頒發身分組**：{target_role.mention if (passed and role_applied and target_role) else (f'失敗（{role_fail_reason}）' if passed else '無')}\n"
                    f"• **移除身分組**：{remove_role.mention if (passed and role_applied and remove_role) else '無'}"
                ),
                color=discord.Color.green() if (passed and role_applied) else (discord.Color.gold() if passed else discord.Color.red())
            )
            summary = (
                f"申請 #{fresh['id']}（<@{fresh['applicant_id']}>）結算完成："
                + (f"✅ 通過（淨票數 {net_votes}/{req_votes}）" if (passed and role_applied)
                   else f"⚠️ 達標但頒發失敗：{role_fail_reason}" if passed
                   else f"❌ 未通過（淨票數 {net_votes}/{req_votes}）")
            )
            return True, (passed and role_applied), summary

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot or not self.bot.db:
            return
        cfg = await self.bot.db.fetchrow("SELECT * FROM onboarding_forum_configs WHERE guild_id = $1", member.guild.id)
        if not cfg or not cfg["is_enabled"] or not cfg["temp_role_id"]:
            return

        sticky_row = await self.bot.db.fetchrow(
            "SELECT role_ids FROM member_sticky_roles WHERE guild_id = $1 AND user_id = $2",
            member.guild.id, member.id
        )
        if sticky_row:
            raw = sticky_row["role_ids"]
            saved = json.loads(raw) if isinstance(raw, str) else list(raw)
            if saved:
                return

        temp_role = member.guild.get_role(cfg["temp_role_id"])
        if temp_role and temp_role < member.guild.me.top_role:
            try:
                await member.add_roles(temp_role, reason="Onboarding default temporary role on join")
                await self._log_event(
                    "👋 新成員進群默認處理",
                    f"新成員 {member.mention} (`{member.id}`) 加入伺服器，已自動賦予默認臨時身分組 {temp_role.mention}。"
                )
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread):
        if not isinstance(thread.parent, discord.ForumChannel) or not self.bot.db or not thread.owner_id:
            return
        owner = await get_or_fetch_member(thread.guild, thread.owner_id)
        if not owner or owner.bot:
            return

        cfg = await self.bot.db.fetchrow("SELECT * FROM onboarding_forum_configs WHERE guild_id = $1", thread.guild.id)
        if not cfg or not cfg["is_enabled"]:
            return

        if thread.parent.id == cfg["l1_forum_id"]:
            level = 1
            req_votes = cfg["l1_target_votes"]
            total_mins = cfg.get("l1_duration_mins") or (cfg["l1_duration_hours"] * 60)
        elif thread.parent.id == cfg["l2_forum_id"]:
            level = 2
            req_votes = cfg["l2_target_votes"]
            total_mins = cfg.get("l2_duration_mins") or (cfg["l2_duration_hours"] * 60)
        else:
            return

        exists = await self.bot.db.fetchval("SELECT 1 FROM onboarding_forum_apps WHERE thread_id = $1", thread.id)
        if exists:
            return

        clean_title = thread.name
        for prefix in ("[審核中]", "[已通過]", "[已過期]"):
            if clean_title.startswith(prefix):
                clean_title = clean_title[len(prefix):].strip()

        deadline_at = datetime.now(timezone.utc) + timedelta(minutes=total_mins)
        app_row = await self.bot.db.fetchrow(
            """
            INSERT INTO onboarding_forum_apps (guild_id, thread_id, applicant_id, level, original_title, deadline_at)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING *
            """,
            thread.guild.id, thread.id, owner.id, level, clean_title, deadline_at
        )
        try:
            await thread.edit(name=f"[審核中] {clean_title}"[:100])
        except discord.HTTPException:
            pass

        embed = self._build_review_embed(app_row, req_votes, [], [])
        reviewer_ping = f"<@&{cfg['reviewer_role_id']}> " if cfg["reviewer_role_id"] else ""
        msg = await thread.send(
            content=f"{reviewer_ping}申請審核卡片已建立，請申請審核員進行表決（期限屆滿後統一核定）：",
            embed=embed,
            view=ForumReviewView()
        )
        await self.bot.db.execute("UPDATE onboarding_forum_apps SET panel_message_id = $1 WHERE id = $2", msg.id, app_row["id"])

    async def process_vote(self, interaction: discord.Interaction, app_id: int, vote_yes: bool) -> None:
        member = interaction.user
        if not isinstance(member, discord.Member):
            return
        cfg = await self.bot.db.fetchrow("SELECT * FROM onboarding_forum_configs WHERE guild_id = $1", interaction.guild.id)
        is_allowed = is_core_admin(member) or (
            cfg and cfg["reviewer_role_id"] and any(r.id == cfg["reviewer_role_id"] for r in member.roles)
        )
        if not is_allowed:
            return await SafeResponse.send(interaction, "⛔ 權限不足：僅限指定的審核人員身分組可進行表決。", ephemeral=True)

        await interaction.response.defer(ephemeral=True)
        async with self.bot.lock.acquire(f"onboard_app:{app_id}", wait_timeout_ms=2000):
            app_row = await self.bot.db.fetchrow("SELECT * FROM onboarding_forum_apps WHERE id = $1", app_id)
            if not app_row or app_row["status"] != "PENDING":
                return await SafeResponse.send(interaction, "⚠️ 此申請已結案，無法再變更表決。", ephemeral=True)
            if datetime.now(timezone.utc) >= app_row["deadline_at"]:
                return await SafeResponse.send(interaction, "⏰ 審核期限已屆滿，系統正在進行最終結算。", ephemeral=True)

            yes_ids = _parse_id_list(app_row["yes_voters"])
            no_ids = _parse_id_list(app_row["no_voters"])
            uid = member.id

            if vote_yes:
                if uid in no_ids:
                    no_ids.remove(uid)
                if uid not in yes_ids:
                    yes_ids.append(uid)
            else:
                if uid in yes_ids:
                    yes_ids.remove(uid)
                if uid not in no_ids:
                    no_ids.append(uid)

            req_votes = cfg["l1_target_votes"] if app_row["level"] == 1 else cfg["l2_target_votes"]
            net_votes = len(yes_ids) - len(no_ids)

            await self.bot.db.execute(
                "UPDATE onboarding_forum_apps SET yes_voters = $1::jsonb, no_voters = $2::jsonb WHERE id = $3",
                json.dumps(yes_ids), json.dumps(no_ids), app_id
            )

            new_embed = self._build_review_embed(app_row, req_votes, yes_ids, no_ids)
            thread = interaction.guild.get_thread(app_row["thread_id"])
            if thread and app_row["panel_message_id"]:
                try:
                    p_msg = await thread.fetch_message(app_row["panel_message_id"])
                    await p_msg.edit(embed=new_embed, view=ForumReviewView())
                except discord.HTTPException:
                    pass

        await SafeResponse.send(
            interaction,
            f"✅ 表決已記錄！目前淨票數：`{net_votes} / {req_votes}`（通過 {len(yes_ids)} 票｜拒絕 {len(no_ids)} 票），將於期限屆滿時統一核定。",
            ephemeral=True
        )

    @tasks.loop(seconds=15)
    async def expiry_watcher(self):
        if not self.bot.db:
            return
        due_rows = await self.bot.db.fetch(
            "SELECT id, guild_id FROM onboarding_forum_apps WHERE status = 'PENDING' AND deadline_at <= NOW()"
        )
        for row in due_rows:
            guild = self.bot.get_guild(row["guild_id"])
            if guild:
                try:
                    await self._finalize_app(guild, row["id"], trigger_source="審核期限已屆滿")
                except Exception as e:
                    logger.warning(f"⚠️ 自動結算申請 #{row['id']} 略過: {e}")

    @expiry_watcher.before_loop
    async def before_watcher(self):
        await self.bot.wait_until_ready()

    async def pending_apps_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        """即時列出所有進行中（PENDING）的入群／選民審核申請單供點選"""
        if not self.bot.db or not interaction.guild:
            return []
        rows = await self.bot.db.fetch(
            """
            SELECT id, applicant_id, level, original_title, yes_voters, no_voters
            FROM onboarding_forum_apps
            WHERE guild_id = $1 AND status = 'PENDING'
            ORDER BY id DESC LIMIT 25
            """,
            interaction.guild.id
        )
        kw = current.lower().strip()
        choices: list[app_commands.Choice[int]] = []
        for r in rows:
            m = interaction.guild.get_member(r["applicant_id"])
            uname = m.display_name if m else str(r["applicant_id"])
            net = len(_parse_id_list(r["yes_voters"])) - len(_parse_id_list(r["no_voters"]))
            label = f"#{r['id']}｜{uname}｜第{r['level']}級｜淨票:{net}｜{r['original_title']}"[:100]
            if not kw or kw in label.lower():
                choices.append(app_commands.Choice(name=label, value=r["id"]))
        return choices[:25]

    @app_commands.command(name="onboarding_file", description="手動提早截止並結算指定審核申請（留空時間則立即結算歸檔，填寫時間則調整為指定倒數後結算）")
    @app_commands.describe(
        app_id="從選單點選進行中的審核申請單（若在該申請貼文內執行可隨意點選對應編號）",
        delay_hours="提早調整為幾小時後截止（留空或 0 表示立即結算歸檔）",
        delay_minutes="提早調整為幾分鐘後截止（留空或 0 表示立即結算歸檔）"
    )
    @app_commands.autocomplete(app_id=pending_apps_autocomplete)
    @require_rbac("onboarding_file")
    async def onboarding_file(
        self,
        interaction: discord.Interaction,
        app_id: int,
        delay_hours: app_commands.Range[int, 0, 720] = 0,
        delay_minutes: app_commands.Range[int, 0, 1440] = 0
    ):
        await interaction.response.defer()
        auth_label = await get_execution_authority_label(interaction, "onboarding_file")
        total_delay_mins = (delay_hours * 60) + delay_minutes

        # 情況 A：未填延遲時間（0）➔ 立即提早截止並當場核定歸檔
        if total_delay_mins == 0:
            source_note = f"管理員 {interaction.user.mention}（憑藉身分組：{auth_label}）手動提早截止結算"
            ok, _, summary = await self._finalize_app(interaction.guild, app_id, trigger_source=source_note)
            if not ok:
                return await SafeResponse.send(interaction, summary, ephemeral=False)
            return await SafeResponse.send(interaction, f"📜 已手動提早截止並完成歸檔！\n• {summary}", ephemeral=False)

        # 情況 B：有指定時間點 ➔ 將該申請單的截止時間提前調整為「從現在起算 X 小時 Y 分鐘後」
        new_deadline = datetime.now(timezone.utc) + timedelta(minutes=total_delay_mins)
        async with self.bot.lock.acquire(f"onboard_app:{app_id}", wait_timeout_ms=2000):
            app_row = await self.bot.db.fetchrow(
                "SELECT * FROM onboarding_forum_apps WHERE id = $1 AND guild_id = $2", app_id, interaction.guild.id
            )
            if not app_row or app_row["status"] != "PENDING":
                return await SafeResponse.send(interaction, "⚠️ 找不到該審核申請，或該申請已經結算歸檔。", ephemeral=False)

            await self.bot.db.execute(
                "UPDATE onboarding_forum_apps SET deadline_at = $1 WHERE id = $2", new_deadline, app_id
            )
            cfg = await self.bot.db.fetchrow("SELECT * FROM onboarding_forum_configs WHERE guild_id = $1", interaction.guild.id)
            req_votes = (cfg["l1_target_votes"] if app_row["level"] == 1 else cfg["l2_target_votes"]) if cfg else 1
            yes_ids = _parse_id_list(app_row["yes_voters"])
            no_ids = _parse_id_list(app_row["no_voters"])
            updated_row = dict(app_row)
            updated_row["deadline_at"] = new_deadline
            new_embed = self._build_review_embed(updated_row, req_votes, yes_ids, no_ids)
            thread = interaction.guild.get_thread(app_row["thread_id"])
            if thread and app_row["panel_message_id"]:
                try:
                    p_msg = await thread.fetch_message(app_row["panel_message_id"])
                    await p_msg.edit(embed=new_embed, view=ForumReviewView())
                except discord.HTTPException:
                    pass

        await self._log_event(
            f"⏱️ 審核截止時間已手動提前調整（#{app_id}）",
            f"• 執行者：{interaction.user.mention}（憑藉身分組：{auth_label}）\n• 新結算時間：{discord.utils.format_dt(new_deadline, 'F')}（{discord.utils.format_dt(new_deadline, 'R')}）"
        )
        await SafeResponse.send(
            interaction,
            f"⏱️ 已將審核申請 #{app_id} 的截止時間調整為 {discord.utils.format_dt(new_deadline, 'F')}（{discord.utils.format_dt(new_deadline, 'R')}），屆時將自動統一結算！",
            ephemeral=False
        )

    @app_commands.command(name="onboarding_setup", description="設定並儲存入群默認處理流程（期限屆滿統一結算＋允許負數淨票＋自訂移除身分組）")
    @app_commands.describe(
        temp_role="成員進群默認賦予的臨時身分組（例如 @臨時）",
        reviewer_role="負責審核表決的審核員身分組（例如 @審核）",
        l1_forum="第 1 級入群申請論壇（例如 #入群申請）",
        l1_role="第 1 級審核通過後頒發的新身分組（例如 @成員）",
        l1_remove_role="第 1 級審核通過後要移除的舊身分組（選填，留空則不移除任何身分組）",
        l1_votes="第 1 級通過所需淨贊成票數（通過 - 拒絕，預設 1 票）",
        l1_hours="第 1 級審核期限（小時，預設 72 小時）",
        l1_minutes="第 1 級審核期限（分鐘，選填，可與小時疊加或單獨用於快速測試）",
        l2_forum="第 2 級選民申請論壇（例如 #選民申請，選填）",
        l2_role="第 2 級審核通過後頒發的新身分組（例如 @選民，選填）",
        l2_remove_role="第 2 級審核通過後要移除的舊身分組（選填，留空則保留原身分組）",
        l2_votes="第 2 級通過所需淨贊成票數（通過 - 拒絕，預設 3 票）",
        l2_hours="第 2 級審核期限（小時，預設 72 小時）",
        l2_minutes="第 2 級審核期限（分鐘，選填）"
    )
    @require_rbac("onboarding_setup")
    async def onboarding_setup(
        self,
        interaction: discord.Interaction,
        temp_role: discord.Role,
        reviewer_role: discord.Role,
        l1_forum: discord.ForumChannel,
        l1_role: discord.Role,
        l1_remove_role: discord.Role | None = None,
        l1_votes: app_commands.Range[int, 1, 50] = 1,
        l1_hours: app_commands.Range[int, 0, 720] = 72,
        l1_minutes: app_commands.Range[int, 0, 1440] = 0,
        l2_forum: discord.ForumChannel | None = None,
        l2_role: discord.Role | None = None,
        l2_remove_role: discord.Role | None = None,
        l2_votes: app_commands.Range[int, 1, 50] = 3,
        l2_hours: app_commands.Range[int, 0, 720] = 72,
        l2_minutes: app_commands.Range[int, 0, 1440] = 0
    ):
        await interaction.response.defer()
        l1_total_mins = max(1, (l1_hours * 60) + l1_minutes)
        l2_total_mins = max(1, (l2_hours * 60) + l2_minutes)
        await self.bot.db.execute(
            """
            INSERT INTO onboarding_forum_configs (
                guild_id, is_enabled, temp_role_id, reviewer_role_id,
                l1_forum_id, l1_role_id, l1_remove_role_id, l1_target_votes, l1_duration_hours, l1_duration_mins,
                l2_forum_id, l2_role_id, l2_remove_role_id, l2_target_votes, l2_duration_hours, l2_duration_mins, updated_at
            )
            VALUES ($1, TRUE, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, NOW())
            ON CONFLICT (guild_id) DO UPDATE SET
                is_enabled = TRUE, temp_role_id = $2, reviewer_role_id = $3,
                l1_forum_id = $4, l1_role_id = $5, l1_remove_role_id = $6, l1_target_votes = $7, l1_duration_hours = $8, l1_duration_mins = $9,
                l2_forum_id = $10, l2_role_id = $11, l2_remove_role_id = $12, l2_target_votes = $13, l2_duration_hours = $14, l2_duration_mins = $15, updated_at = NOW()
            """,
            interaction.guild.id, temp_role.id, reviewer_role.id,
            l1_forum.id, l1_role.id, l1_remove_role.id if l1_remove_role else None, l1_votes, l1_hours, l1_total_mins,
            l2_forum.id if l2_forum else None, l2_role.id if l2_role else None, l2_remove_role.id if l2_remove_role else None, l2_votes, l2_hours, l2_total_mins
        )
        auth_label = await get_execution_authority_label(interaction, "onboarding_setup")
        rem1_desc = f"（並移除 {l1_remove_role.mention}）" if l1_remove_role else "（不移除舊身分組）"
        await self._log_event(
            "⚙️ 入群默認階梯審核流程已更新並儲存",
            f"執行者：{interaction.user.mention}（憑藉身分組：{auth_label}）\n• 臨時身分組：{temp_role.mention}\n• 第 1 級：{l1_forum.mention} ➔ 頒發 {l1_role.mention}{rem1_desc}（淨票門檻 {l1_votes} 票 / {l1_total_mins} 分鐘）"
        )
        desc = (
            f"✅ 已儲存伺服器默認入群處理流程（期限屆滿統一結算＋允許負數淨票）：\n\n"
            f"• 進群默認臨時身分組：{temp_role.mention}\n"
            f"• 審核員身分組：{reviewer_role.mention}\n"
            f"• 第 1 級階梯：於 {l1_forum.mention} 發帖 ➔ 期限 {l1_total_mins} 分鐘後統一結算（淨票數 >= {l1_votes} 票）➔ 頒發 {l1_role.mention}{rem1_desc}\n"
        )
        if l2_forum and l2_role:
            rem2_desc = f"（並移除 {l2_remove_role.mention}）" if l2_remove_role else "（不移除舊身分組）"
            desc += f"• 第 2 級階梯：於 {l2_forum.mention} 發帖 ➔ 期限 {l2_total_mins} 分鐘後統一結算（淨票數 >= {l2_votes} 票）➔ 頒發 {l2_role.mention}{rem2_desc}\n"
        await SafeResponse.send(interaction, desc, ephemeral=False)

    @app_commands.command(name="onboarding_retry", description="重新嘗試為「達標但頒發身分失敗 (ROLE_FAILED)」的申請單補發身分組")
    @app_commands.describe(app_id="輸入需要補發身分組的申請單編號")
    @require_rbac("onboarding_retry")
    async def onboarding_retry(self, interaction: discord.Interaction, app_id: int):
        await interaction.response.defer()
        auth_label = await get_execution_authority_label(interaction, "onboarding_retry")
        source_note = f"管理員 {interaction.user.mention}（憑藉身分組：{auth_label}）執行補發重試"
        ok, _, summary = await self._finalize_app(interaction.guild, app_id, trigger_source=source_note)
        await SafeResponse.send(interaction, summary, ephemeral=False)

async def setup(bot: commands.Bot):
    await bot.add_cog(OnboardingCog(bot))

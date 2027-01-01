import os
import json
from datetime import datetime, timezone
from dotenv import load_dotenv
import discord
from discord.ext import commands

from core.guards import get_command_rbac_key, get_execution_authority_label
from core.log_hub import LogHub


class AuditLoggerCog(commands.Cog):
    """6 大日誌討論串 ＋ 全域懲罰與執法紀錄自動同步引擎（同步發送至 #執行日誌 LOG_EXECUTION_ID）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        if not hasattr(self.bot, "ignored_delete_ids"):
            self.bot.ignored_delete_ids = set()

    async def cog_load(self) -> None:
        load_dotenv(override=True)

    @staticmethod
    def _get_target_channel_id(category: str) -> int | None:
        load_dotenv(override=True)
        mapping = {
            "thread": os.getenv("LOG_THREAD_ID", ""),
            "roles": os.getenv("LOG_ROLES_ID", ""),
            "audit": os.getenv("LOG_AUDIT_ID", ""),
            "financial": os.getenv("LOG_FINANCIAL_ID", ""),
            "member": os.getenv("LOG_MEMBER_ID", ""),
            "events": os.getenv("LOG_EVENTS_ID", ""),
            "execution": os.getenv("LOG_EXECUTION_ID", ""),
        }
        val = mapping.get(category, "").strip()
        return int(val) if val.isdigit() else None

    async def dispatch_log(self, category: str, embed: discord.Embed, guild: discord.Guild | None = None) -> None:
        target_guild = guild or (self.bot.guilds[0] if self.bot.guilds else None)
        if target_guild:
            await LogHub.send(self.bot, target_guild, embed, category=category)

    @staticmethod
    def _apply_butai_footer(embed: discord.Embed, guild: discord.Guild) -> discord.Embed:
        icon_url = guild.icon.url if guild.icon else None
        embed.set_footer(text=f"{guild.name}", icon_url=icon_url)
        return embed

    @staticmethod
    def _format_roles_split(roles: list[discord.Role]) -> str:
        valid = [r for r in roles if not r.is_default()]
        if not valid:
            return "None"
        special = [
            r.mention for r in valid
            if r.managed or r.permissions.administrator or r.permissions.manage_guild or r.permissions.manage_roles
        ]
        normal = [r.mention for r in valid if r.mention not in special]
        lines = []
        if special:
            lines.append(f"**[管理/定制身分組]**：{', '.join(special)}")
        if normal:
            lines.append(f"**[一般身分組]**：{', '.join(normal)}")
        return "\n".join(lines) if lines else "None"

    @staticmethod
    async def _lookup_audit_actor(
        guild: discord.Guild, action: discord.AuditLogAction, target_id: int | None = None
    ) -> tuple[str, str]:
        try:
            async for entry in guild.audit_logs(limit=5, action=action):
                if target_id is None or (entry.target and entry.target.id == target_id):
                    actor = f"{entry.user.mention}\n`{entry.user.id}`" if entry.user else "Unknown"
                    reason = entry.reason or "無填寫原因"
                    return actor, reason
        except discord.Forbidden:
            pass
        return "系統自動 / 未知來源", "無填寫原因"

    def _build_execution_embed(
        self,
        guild: discord.Guild,
        title: str,
        target_user: discord.User | discord.Member,
        executor_str: str,
        location_str: str,
        detail_str: str,
        reason_str: str,
        color: discord.Color = discord.Color.red(),
        extra_field: tuple[str, str] | None = None,
    ) -> discord.Embed:
        """統一組裝原版大舞台「【執法紀錄】」三欄標準卡片並發送至 #執行日誌"""
        now_utc = datetime.now(timezone.utc)
        embed = discord.Embed(title=title, color=color, timestamp=now_utc)
        embed.set_thumbnail(url=target_user.display_avatar.url)

        embed.add_field(name="處分對象", value=f"{target_user.mention}\n`{target_user.id}`", inline=True)
        embed.add_field(name="執行管理者", value=executor_str, inline=True)
        embed.add_field(name="執行位置 / 頻道", value=location_str, inline=True)

        embed.add_field(name="處分詳情 / 時效", value=detail_str, inline=True)
        embed.add_field(name="執行時間", value=discord.utils.format_dt(now_utc, "R"), inline=True)
        embed.add_field(name="目標帳號", value=f"`@{target_user.name}`", inline=True)

        embed.add_field(name="原因", value=reason_str[:1024], inline=False)
        if extra_field:
            embed.add_field(name=extra_field[0], value=extra_field[1][:1024], inline=False)

        return self._apply_butai_footer(embed, guild)

    # ==========================================
    # 0. 全域指令執行審計 (Audit Log)
    # ==========================================
    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction: discord.Interaction, command: discord.app_commands.Command):
        if not interaction.guild:
            return
        params = interaction.namespace.__dict__ if interaction.namespace else {}
        param_str = ", ".join(f"`{k}={v}`" for k, v in params.items()) if params else "無參數"
        auth_role_label = await get_execution_authority_label(
            interaction, get_command_rbac_key(command)
        )

        jump_url: str | None = None
        try:
            orig_msg = await interaction.original_response()
            if orig_msg and orig_msg.jump_url:
                jump_url = orig_msg.jump_url
        except Exception:
            pass

        ch_mention = interaction.channel.mention if interaction.channel else "Unknown"
        location_val = (
            f"{ch_mention}｜[👉 點擊跳轉至執行訊息]({jump_url})"
            if jump_url else f"{ch_mention}（私人回應）"
        )

        embed = discord.Embed(
            title="🤖 機器人指令啟動紀錄 (Command Executed)",
            description=f"成員 {interaction.user.mention} 啟動了指令 **`/{command.qualified_name}`**",
            color=discord.Color.blurple(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=interaction.user.display_avatar.url)
        embed.add_field(name="啟動者 (Initiator)", value=f"{interaction.user.mention}\n`{interaction.user.id}`", inline=True)
        embed.add_field(name="憑藉授權身分組", value=f"`{auth_role_label}`", inline=True)
        embed.add_field(name="伺服器", value=f"{interaction.guild.name}", inline=True)
        embed.add_field(name="執行位置與訊息跳轉", value=location_val, inline=False)
        embed.add_field(name="輸入參數", value=param_str[:1024], inline=False)
        self._apply_butai_footer(embed, interaction.guild)
        await self.dispatch_log("audit", embed)

    # ==========================================
    # 1. 成員日誌 (Member Log) ＋ 踢出處分偵測
    # ==========================================
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        now_utc = datetime.now(timezone.utc)
        sticky_note = "None"
        if getattr(self.bot, "db", None):
            row = await self.bot.db.fetchrow(
                "SELECT role_ids FROM member_sticky_roles WHERE guild_id = $1 AND user_id = $2",
                member.guild.id, member.id
            )
            if row:
                raw = row["role_ids"]
                saved_ids = json.loads(raw) if isinstance(raw, str) else list(raw)
                if saved_ids:
                    sticky_note = "🔄 已觸發黏著恢復：" + ", ".join(f"<@&{rid}>" for rid in saved_ids)

        embed = discord.Embed(
            title="Member Joined",
            description=f"{member.mention} has joined **{member.guild.name}**",
            color=discord.Color.green(),
            timestamp=now_utc,
        )
        embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Member", value=f"{member.name}\n{member.mention}", inline=True)
        embed.add_field(name="User ID", value=f"`{member.id}`", inline=True)
        embed.add_field(name="Bot Account", value="Yes" if member.bot else "No", inline=True)
        embed.add_field(name="Guild", value=member.guild.name, inline=True)
        embed.add_field(name="Guild ID", value=f"`{member.guild.id}`", inline=True)
        embed.add_field(
            name="Account Created",
            value=f"{discord.utils.format_dt(member.created_at, 'F')}\n({discord.utils.format_dt(member.created_at, 'R')})",
            inline=True,
        )
        joined_dt = member.joined_at or now_utc
        embed.add_field(
            name="Joined At",
            value=f"{discord.utils.format_dt(joined_dt, 'F')} ({discord.utils.format_dt(joined_dt, 'R')})",
            inline=False,
        )
        embed.add_field(name="Assigned / Sticky Roles", value=sticky_note, inline=False)
        self._apply_butai_footer(embed, member.guild)
        await self.dispatch_log("member", embed)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        now_utc = datetime.now(timezone.utc)
        roles_formatted = self._format_roles_split(list(member.roles))
        joined_str = (
            f"{discord.utils.format_dt(member.joined_at, 'F')} ({discord.utils.format_dt(member.joined_at, 'R')})"
            if member.joined_at else "Unknown"
        )
        embed = discord.Embed(
            title="Member Left",
            description=f"{member.mention} has left {member.guild.name}",
            color=discord.Color.orange(),
            timestamp=now_utc,
        )
        embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Member", value=f"{member.name}", inline=True)
        embed.add_field(name="User ID", value=f"`{member.id}`", inline=True)
        embed.add_field(name="Bot Account", value="Yes" if member.bot else "No", inline=True)
        embed.add_field(name="Guild", value=member.guild.name, inline=True)
        embed.add_field(name="Guild ID", value=f"`{member.guild.id}`", inline=True)
        embed.add_field(
            name="Account Created",
            value=f"{discord.utils.format_dt(member.created_at, 'F')}\n({discord.utils.format_dt(member.created_at, 'R')})",
            inline=True,
        )
        embed.add_field(name="Joined At", value=joined_str, inline=False)
        embed.add_field(name="Previous Roles (已自動快照保存至黏著庫)", value=roles_formatted, inline=False)
        self._apply_butai_footer(embed, member.guild)
        await self.dispatch_log("member", embed)

        # 檢查是否為管理員踢出 (Kick)，若是則同步發一份至 #執行日誌
        try:
            async for entry in member.guild.audit_logs(limit=2, action=discord.AuditLogAction.kick):
                if entry.target and entry.target.id == member.id and (now_utc - entry.created_at).total_seconds() < 15:
                    actor = f"{entry.user.mention}\n`{entry.user.id}`" if entry.user else "Unknown"
                    exec_embed = self._build_execution_embed(
                        guild=member.guild,
                        title="【執法紀錄】成員踢出伺服器 (Kick)",
                        target_user=member,
                        executor_str=actor,
                        location_str="全伺服器",
                        detail_str="👢 強制踢出伺服器",
                        reason_str=entry.reason or "無填寫原因",
                        color=discord.Color.dark_orange(),
                    )
                    await self.dispatch_log("execution", exec_embed)
                    break
        except discord.Forbidden:
            pass

    # ==========================================
    # 2. 身分日誌 (Roles Log) ＋ 原生禁言/解除禁言同步至 #執行日誌
    # ==========================================
    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        # A. 偵測原生禁言 / 解除禁言 (Timeout / Untimeout) ➔ 同步發送一份至 #執行日誌
        if before.timed_out_until != after.timed_out_until:
            actor, reason_str = await self._lookup_audit_actor(
                after.guild, discord.AuditLogAction.member_update, after.id
            )
            now_utc = datetime.now(timezone.utc)
            if after.timed_out_until and after.timed_out_until > now_utc:
                until_str = f"🔇 禁言至 {discord.utils.format_dt(after.timed_out_until, 'F')}\n（{discord.utils.format_dt(after.timed_out_until, 'R')}）"
                exec_embed = self._build_execution_embed(
                    guild=after.guild,
                    title="【執法紀錄】成員禁言處分生效 (Timeout)",
                    target_user=after,
                    executor_str=actor,
                    location_str="全伺服器",
                    detail_str=until_str,
                    reason_str=reason_str,
                    color=discord.Color.red(),
                )
            else:
                exec_embed = self._build_execution_embed(
                    guild=after.guild,
                    title="【執法紀錄】成員禁言已解除 (Untimeout)",
                    target_user=after,
                    executor_str=actor,
                    location_str="全伺服器",
                    detail_str="🔊 已解除禁言限制",
                    reason_str=reason_str,
                    color=discord.Color.green(),
                )
            await self.dispatch_log("execution", exec_embed)

        # B. 身分組變更紀錄 ➔ 發送至 Roles Log
        if before.roles == after.roles:
            return
        added = [r for r in after.roles if r not in before.roles]
        removed = [r for r in before.roles if r not in after.roles]
        if not added and not removed:
            return

        actor, reason_str = await self._lookup_audit_actor(
            after.guild, discord.AuditLogAction.member_role_update, after.id
        )
        embed = discord.Embed(
            title="Member Roles Updated",
            description=f"{after.mention} 的身分組發生變更",
            color=discord.Color.teal(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_author(name=after.display_name, icon_url=after.display_avatar.url)
        embed.set_thumbnail(url=after.display_avatar.url)
        embed.add_field(name="目標成員", value=f"{after.mention}\n`{after.id}`", inline=True)
        embed.add_field(name="執行者 (Actor)", value=actor, inline=True)
        embed.add_field(name="備註原因", value=reason_str[:256], inline=True)
        if added:
            embed.add_field(name="➕ 新增身分組", value=", ".join(r.mention for r in added), inline=False)
        if removed:
            embed.add_field(name="➖ 移除身分組", value=", ".join(r.mention for r in removed), inline=False)
        self._apply_butai_footer(embed, after.guild)
        await self.dispatch_log("roles", embed)

    # ==========================================
    # 3. 子區日誌 (Thread Log)
    # ==========================================
    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread):
        embed = discord.Embed(
            title="Thread Created",
            description=f"新討論串已建立：{thread.mention}",
            color=discord.Color.blue(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(name="討論串名稱", value=f"{thread.name}", inline=True)
        embed.add_field(name="討論串 ID", value=f"`{thread.id}`", inline=True)
        embed.add_field(name="所屬頻道", value=thread.parent.mention if thread.parent else "Unknown", inline=True)
        embed.add_field(name="建立者", value=f"<@{thread.owner_id}> (`{thread.owner_id}`)", inline=False)
        self._apply_butai_footer(embed, thread.guild)
        await self.dispatch_log("thread", embed)

    @commands.Cog.listener()
    async def on_thread_delete(self, thread: discord.Thread):
        actor, _ = await self._lookup_audit_actor(thread.guild, discord.AuditLogAction.thread_delete, thread.id)
        embed = discord.Embed(
            title="Thread Deleted",
            description=f"討論串 `{thread.name}` 已被刪除",
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.add_field(name="討論串 ID", value=f"`{thread.id}`", inline=True)
        embed.add_field(name="所屬頻道", value=thread.parent.mention if thread.parent else "Unknown", inline=True)
        embed.add_field(name="執行者 (Actor)", value=actor, inline=True)
        self._apply_butai_footer(embed, thread.guild)
        await self.dispatch_log("thread", embed)

    # ==========================================
    # 4. 事件日誌 (Events Log) ＋ 語音懲罰（伺服器拒聽/閉麥/斷線）同步至 #執行日誌
    # ==========================================
    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ):
        now_utc = datetime.now(timezone.utc)
        ch_obj = after.channel or before.channel
        ch_mention = ch_obj.mention if ch_obj else "語音頻道"

        # 偵測伺服器強制閉麥 (Server Mute) 或 伺服器拒聽 (Server Deafen) 處分 ➔ 同步發一份至 #執行日誌
        if before.mute != after.mute:
            actor, reason = await self._lookup_audit_actor(member.guild, discord.AuditLogAction.member_update, member.id)
            title = "【執法紀錄】語音伺服器閉麥生效 (Server Mute)" if after.mute else "【執法紀錄】語音伺服器閉麥解除 (Server Unmute)"
            detail = "🎙️ 強制伺服器閉麥（禁止語音發言）" if after.mute else "🎙️ 已解除伺服器閉麥"
            exec_embed = self._build_execution_embed(
                guild=member.guild,
                title=title,
                target_user=member,
                executor_str=actor,
                location_str=ch_mention,
                detail_str=detail,
                reason_str=reason,
                color=discord.Color.red() if after.mute else discord.Color.green(),
            )
            await self.dispatch_log("execution", exec_embed)

        if before.deaf != after.deaf:
            actor, reason = await self._lookup_audit_actor(member.guild, discord.AuditLogAction.member_update, member.id)
            title = "【執法紀錄】語音伺服器拒聽生效 (Server Deafen)" if after.deaf else "【執法紀錄】語音伺服器拒聽解除 (Server Undeafen)"
            detail = "🎧 強制伺服器拒聽（切斷語音收聽）" if after.deaf else "🎧 已解除伺服器拒聽"
            exec_embed = self._build_execution_embed(
                guild=member.guild,
                title=title,
                target_user=member,
                executor_str=actor,
                location_str=ch_mention,
                detail_str=detail,
                reason_str=reason,
                color=discord.Color.red() if after.deaf else discord.Color.green(),
            )
            await self.dispatch_log("execution", exec_embed)

        # 偵測是否被管理員強制踢出語音頻道 (Member Voice Disconnect)
        if before.channel is not None and after.channel is None:
            try:
                async for entry in member.guild.audit_logs(limit=2, action=discord.AuditLogAction.member_disconnect):
                    if (now_utc - entry.created_at).total_seconds() < 10:
                        actor = f"{entry.user.mention}\n`{entry.user.id}`" if entry.user else "Unknown"
                        exec_embed = self._build_execution_embed(
                            guild=member.guild,
                            title="【執法紀錄】語音強制斷線踢出 (Voice Disconnect)",
                            target_user=member,
                            executor_str=actor,
                            location_str=before.channel.mention,
                            detail_str="🔌 被管理員強制踢出語音頻道",
                            reason_str=entry.reason or "無填寫原因",
                            color=discord.Color.dark_orange(),
                        )
                        await self.dispatch_log("execution", exec_embed)
                        break
            except discord.Forbidden:
                pass

        # 原版 Voice State Updated 完整三欄卡片 ➔ 發送至 Events Log
        if before.channel is None and after.channel is not None:
            action_desc = f"Voice state changes detected for {member.mention}（加入語音頻道）"
            color = discord.Color.green()
        elif before.channel is not None and after.channel is None:
            action_desc = f"Voice state changes detected for {member.mention}（離開語音頻道）"
            color = discord.Color.orange()
        elif before.channel != after.channel:
            action_desc = f"Voice state changes detected for {member.mention}（切換語音：{before.channel.mention} ➔ {after.channel.mention}）"
            color = discord.Color.blurple()
        else:
            action_desc = f"Voice state changes detected for {member.mention}"
            color = discord.Color.teal()

        roles_str = self._format_roles_split(list(member.roles))
        ch_line = f"Channel: {after.channel.mention if after.channel else (before.channel.mention if before.channel else 'None')}"
        state_block = (
            f"{ch_line}\n"
            f"Server Muted: {'Yes' if after.mute else 'No'}\n"
            f"Server Deafened: {'Yes' if after.deaf else 'No'}\n"
            f"Self Muted: {'Yes' if after.self_mute else 'No'}\n"
            f"Self Deafened: {'Yes' if after.self_deaf else 'No'}\n"
            f"Streaming: {'Yes' if after.self_stream else 'No'}\n"
            f"Camera On: {'Yes' if after.self_video else 'No'}\n"
            f"Suppressed: {'Yes' if after.suppress else 'No'}"
        )
        embed = discord.Embed(title="Voice State Updated", description=action_desc, color=color, timestamp=now_utc)
        embed.set_author(name=member.display_name, icon_url=member.display_avatar.url)
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="User", value=f"{member.mention}", inline=True)
        embed.add_field(name="User ID", value=f"`{member.id}`", inline=True)
        embed.add_field(name="Nickname", value=member.nick or "None", inline=True)
        embed.add_field(name="Roles", value=roles_str[:1024], inline=False)
        embed.add_field(name="Session ID", value=f"`{after.session_id or before.session_id or 'N/A'}`", inline=True)
        embed.add_field(
            name="Updated At",
            value=f"{discord.utils.format_dt(now_utc, 'F')}\n({discord.utils.format_dt(now_utc, 'R')})",
            inline=True,
        )
        embed.add_field(name="Current Voice State", value=state_block, inline=False)
        self._apply_butai_footer(embed, member.guild)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User | discord.Member):
        now_utc = datetime.now(timezone.utc)
        actor, reason = await self._lookup_audit_actor(guild, discord.AuditLogAction.ban, user.id)
        embed = discord.Embed(
            title="Member Banned",
            description=f"{user.mention} (@{user.name}) has been banned from {guild.name}",
            color=discord.Color.dark_red(),
            timestamp=now_utc,
        )
        embed.set_author(name=user.display_name, icon_url=user.display_avatar.url)
        embed.set_thumbnail(url=user.display_avatar.url)
        embed.add_field(name="User", value=user.display_name, inline=True)
        embed.add_field(name="User ID", value=f"`{user.id}`", inline=True)
        embed.add_field(name="Username", value=f"@{user.name}", inline=True)
        embed.add_field(name="Bot Account", value="Yes" if user.bot else "No", inline=True)
        embed.add_field(
            name="Account Created",
            value=f"{discord.utils.format_dt(user.created_at, 'F')}\n({discord.utils.format_dt(user.created_at, 'R')})",
            inline=True,
        )
        embed.add_field(name="Server", value=guild.name, inline=True)
        embed.add_field(name="Server ID", value=f"`{guild.id}`", inline=True)
        embed.add_field(
            name="Banned At",
            value=f"{discord.utils.format_dt(now_utc, 'F')}\n({discord.utils.format_dt(now_utc, 'R')})",
            inline=True,
        )
        embed.add_field(name="執行者 (Actor) & 封鎖原因", value=f"{actor}｜原因：{reason}", inline=False)
        self._apply_butai_footer(embed, guild)
        await self.dispatch_log("events", embed)

        # 同步發送一份至 #執行日誌
        exec_embed = self._build_execution_embed(
            guild=guild,
            title="【執法紀錄】成員永久封鎖處分 (Ban)",
            target_user=user,
            executor_str=actor,
            location_str="全伺服器",
            detail_str="🔨 永久封鎖 (Ban)",
            reason_str=reason,
            color=discord.Color.dark_red(),
        )
        await self.dispatch_log("execution", exec_embed)

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User):
        now_utc = datetime.now(timezone.utc)
        actor, reason = await self._lookup_audit_actor(guild, discord.AuditLogAction.unban, user.id)
        embed = discord.Embed(
            title="Member Unbanned",
            description=f"{user.mention} (@{user.name}) has been unbanned from {guild.name}",
            color=discord.Color.green(),
            timestamp=now_utc,
        )
        embed.set_thumbnail(url=user.display_avatar.url)
        embed.add_field(name="User", value=user.display_name, inline=True)
        embed.add_field(name="User ID", value=f"`{user.id}`", inline=True)
        embed.add_field(name="執行者 (Actor)", value=actor, inline=True)
        embed.add_field(name="備註原因", value=reason, inline=False)
        self._apply_butai_footer(embed, guild)
        await self.dispatch_log("events", embed)

        # 同步發送一份至 #執行日誌
        exec_embed = self._build_execution_embed(
            guild=guild,
            title="【執法紀錄】成員解除封鎖 (Unban)",
            target_user=user,
            executor_str=actor,
            location_str="全伺服器",
            detail_str="🔓 已解除伺服器封鎖",
            reason_str=reason,
            color=discord.Color.green(),
        )
        await self.dispatch_log("execution", exec_embed)

    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if not message.guild or message.author.bot:
            return
        actor, _ = await self._lookup_audit_actor(message.guild, discord.AuditLogAction.message_delete, message.author.id)
        now_utc = datetime.now(timezone.utc)

        # 1. 發送至 Events Log
        embed = discord.Embed(title="Message Deleted", color=discord.Color.dark_orange(), timestamp=now_utc)
        embed.set_thumbnail(url=message.author.display_avatar.url)
        embed.add_field(name="原發言者 (Author)", value=f"{message.author.mention}\n`{message.author.id}`", inline=True)
        embed.add_field(name="刪除執行者 (Deleted By)", value=actor, inline=True)
        embed.add_field(name="Channel", value=message.channel.mention, inline=True)
        embed.add_field(name="Content", value=(message.content or "*[純圖片 / Embed 訊息]*")[:1024], inline=False)
        self._apply_butai_footer(embed, message.guild)
        await self.dispatch_log("events", embed)

        # 2. 若非由 /channel_delete_msg 已發過執法紀錄，則同步發送一份標準【執法紀錄】至 #執行日誌
        if message.id in getattr(self.bot, "ignored_delete_ids", set()):
            self.bot.ignored_delete_ids.discard(message.id)
            return

        att_str = ""
        if message.attachments:
            att_str = "\n• 附件備份：" + "、".join(f"[{a.filename}]({a.url})" for a in message.attachments)
        exec_embed = discord.Embed(title="【執法紀錄】訊息刪除紀錄", color=discord.Color.dark_orange(), timestamp=now_utc)
        exec_embed.set_thumbnail(url=message.author.display_avatar.url)
        exec_embed.add_field(name="原訊息作者", value=f"{message.author.mention}\n`{message.author.id}`", inline=True)
        exec_embed.add_field(name="執行管理者 / 來源", value=actor, inline=True)
        exec_embed.add_field(name="頻道", value=message.channel.mention, inline=True)
        exec_embed.add_field(name="訊息 ID", value=f"`{message.id}`", inline=True)
        exec_embed.add_field(name="執行時間", value=discord.utils.format_dt(now_utc, "R"), inline=True)
        exec_embed.add_field(name="來源跳轉", value=f"[原訊息位置]({message.jump_url})", inline=True)
        exec_embed.add_field(
            name="📄 被刪除訊息完整內容備份",
            value=((message.content or "*[純圖片 / Embed 訊息]*") + att_str)[:1024],
            inline=False,
        )
        self._apply_butai_footer(exec_embed, message.guild)
        await self.dispatch_log("execution", exec_embed)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if not before.guild or before.author.bot or before.content == after.content:
            return
        embed = discord.Embed(
            title="Message Edited",
            description=f"[👉 點擊跳轉至原訊息]({after.jump_url})",
            color=discord.Color.gold(),
            timestamp=datetime.now(timezone.utc),
        )
        embed.set_thumbnail(url=before.author.display_avatar.url)
        embed.add_field(name="發言者", value=f"{before.author.mention} (`{before.author.id}`)", inline=True)
        embed.add_field(name="頻道", value=before.channel.mention, inline=True)
        embed.add_field(name="編輯前 (Before)", value=(before.content or "無")[:1024], inline=False)
        embed.add_field(name="編輯後 (After)", value=(after.content or "無")[:1024], inline=False)
        self._apply_butai_footer(embed, before.guild)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        now_utc = datetime.now(timezone.utc)
        actor, _ = await self._lookup_audit_actor(channel.guild, discord.AuditLogAction.channel_create, channel.id)
        embed = discord.Embed(
            title="Channel Created",
            description=f"A new channel {channel.mention} has been created.",
            color=discord.Color.green(),
            timestamp=now_utc,
        )
        embed.add_field(name="Channel Name", value=channel.name, inline=True)
        embed.add_field(name="Channel Type", value=str(channel.type.value), inline=True)
        embed.add_field(name="Channel ID", value=f"`{channel.id}`", inline=True)
        embed.add_field(name="執行者 (Actor)", value=actor, inline=False)
        self._apply_butai_footer(embed, channel.guild)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel):
        now_utc = datetime.now(timezone.utc)
        embed = discord.Embed(
            title="Channel Updated",
            description=f"Channel {after.mention} has been modified with the following changes:",
            color=discord.Color.blurple(),
            timestamp=now_utc,
        )
        changed = False

        if before.name != after.name:
            embed.add_field(
                name="Name Change",
                value=f"• From: `{before.name}`\n• To: `{after.name}`",
                inline=False,
            )
            changed = True

        if before.position != after.position:
            embed.add_field(
                name="Position Change",
                value=f"• From: `{before.position}`\n• To: `{after.position}`",
                inline=True,
            )
            changed = True

        b_topic = getattr(before, "topic", None)
        a_topic = getattr(after, "topic", None)
        if b_topic != a_topic:
            embed.add_field(
                name="Topic Change",
                value=f"• From: {b_topic or 'None'}\n• To: {a_topic or 'None'}"[:1024],
                inline=False,
            )
            changed = True

        if before.category != after.category:
            b_cat = before.category.name if before.category else "None"
            a_cat = after.category.name if after.category else "None"
            embed.add_field(
                name="Category Change",
                value=f"• From: `{b_cat}`\n• To: `{a_cat}`",
                inline=True,
            )
            changed = True

        if getattr(before, "slowmode_delay", 0) != getattr(after, "slowmode_delay", 0):
            embed.add_field(
                name="Slowmode Change",
                value=f"• From: `{getattr(before, 'slowmode_delay', 0)}s`\n• To: `{getattr(after, 'slowmode_delay', 0)}s`",
                inline=True,
            )
            changed = True

        if before.overwrites != after.overwrites:
            perm_lines = []
            b_keys = set(before.overwrites.keys())
            a_keys = set(after.overwrites.keys())
            for k in a_keys - b_keys:
                perm_lines.append(f"➕ 新增覆寫：{k.mention} (`{k.id}`)")
            for k in b_keys - a_keys:
                perm_lines.append(f"➖ 移除覆寫：{k.mention} (`{k.id}`)")
            for k in b_keys & a_keys:
                if before.overwrites[k] != after.overwrites[k]:
                    allow_val, deny_val = after.overwrites[k].pair()
                    perm_lines.append(f"✏️ 修改覆寫：{k.mention} (Allow: `{allow_val.value}` / Deny: `{deny_val.value}`)")
            if perm_lines:
                embed.add_field(name="Permission Changes", value="\n".join(perm_lines)[:1024], inline=False)
                changed = True

        if not changed:
            return

        # 僅比對 15 秒內的審計紀錄，避免純拖動頻道排序時誤抓到更早之前的舊操作者
        actor = "頻道排序調整 / 系統自動"
        try:
            async for entry in after.guild.audit_logs(limit=3, action=discord.AuditLogAction.channel_update):
                if entry.target and entry.target.id == after.id and (now_utc - entry.created_at).total_seconds() < 15:
                    actor = f"{entry.user.mention}\n`{entry.user.id}`" if entry.user else "Unknown"
                    break
        except discord.Forbidden:
            pass

        embed.add_field(name="Channel ID", value=f"`{after.id}`", inline=True)
        embed.add_field(name="Guild", value=after.guild.name, inline=True)
        embed.add_field(name="Guild ID", value=f"`{after.guild.id}`", inline=True)
        embed.add_field(
            name="Updated At",
            value=f"{discord.utils.format_dt(now_utc, 'F')}\n({discord.utils.format_dt(now_utc, 'R')})",
            inline=True,
        )
        embed.add_field(name="執行者 (Actor)", value=actor, inline=True)
        self._apply_butai_footer(embed, after.guild)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        now_utc = datetime.now(timezone.utc)
        actor, _ = await self._lookup_audit_actor(channel.guild, discord.AuditLogAction.channel_delete, channel.id)
        embed = discord.Embed(
            title="Channel Deleted",
            description=f"Channel `#{channel.name}` (`{channel.id}`) has been deleted.",
            color=discord.Color.red(),
            timestamp=now_utc,
        )
        embed.add_field(name="執行者 (Actor)", value=actor, inline=True)
        self._apply_butai_footer(embed, channel.guild)
        await self.dispatch_log("events", embed)

async def setup(bot: commands.Bot):
    await bot.add_cog(AuditLoggerCog(bot))

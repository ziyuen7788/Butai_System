import os
import asyncio
import logging
from datetime import datetime, timezone, timedelta
import discord
from discord.ext import commands

from core.guards import get_or_fetch_member, get_execution_authority_label

logger = logging.getLogger("ButaiDCBot.AuditLogger")

class AuditLoggerCog(commands.Cog):
    """全服事件監控與六大日誌討論串分流系統（附帶 Audit Log 執行者與機器人行為溯源）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.log_channels = {
            "thread": self._parse_id("LOG_THREAD_ID"),
            "roles": self._parse_id("LOG_ROLES_ID"),
            "audit": self._parse_id("LOG_AUDIT_ID"),
            "member": self._parse_id("LOG_MEMBER_ID"),
            "events": self._parse_id("LOG_EVENTS_ID"),
            "financial": self._parse_id("LOG_FINANCIAL_ID"),
        }
        self._joined_threads: set[int] = set()

    @staticmethod
    def _parse_id(env_key: str) -> int | None:
        val = os.getenv(env_key, "").strip()
        return int(val) if val.isdigit() else None

    async def _post_to_channel(self, channel_id: int | None, embed: discord.Embed) -> None:
        if not channel_id:
            return
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except Exception as e:
                logger.warning(f"⚠️ 無法取得日誌討論串 ({channel_id}): {e}")
                return

        if isinstance(channel, discord.Thread) and channel.id not in self._joined_threads:
            try:
                await channel.join()
                self._joined_threads.add(channel.id)
            except discord.HTTPException:
                pass

        try:
            await channel.send(embed=embed)
        except discord.HTTPException as e:
            logger.error(f"❌ 發送日誌失敗 ({channel_id}): {e}")

    async def dispatch_log(self, category: str, embed: discord.Embed) -> None:
        """同步分流至專屬日誌與 Audit Log 總帳本"""
        audit_id = self.log_channels.get("audit")
        target_id = self.log_channels.get(category)

        if target_id and target_id != audit_id:
            await self._post_to_channel(target_id, embed)

        if audit_id:
            await self._post_to_channel(audit_id, embed)

    async def _resolve_actor(
        self,
        guild: discord.Guild,
        action: discord.AuditLogAction,
        target_id: int | None = None
    ) -> tuple[str, str | None]:
        """
        反查 Discord 伺服器審計日誌，精準識別操作執行者：
        - 若為人類管理員：回傳 "👤 @某人 (`ID`)"
        - 若為機器人執行：回傳 "🤖 @Butai_System (`ID`)" 並附帶觸發行為原因 (Reason)
        """
        await asyncio.sleep(0.4)  # 等待 Discord 審計日誌寫入完成
        now = datetime.now(timezone.utc)
        try:
            async for entry in guild.audit_logs(limit=5, action=action):
                if (now - entry.created_at) > timedelta(seconds=15):
                    continue
                if target_id is not None and entry.target and getattr(entry.target, "id", None) != target_id:
                    continue

                actor = entry.user
                if not actor:
                    return "Unknown", entry.reason

                if actor.bot:
                    actor_label = f"🤖 {actor.mention} (`{actor.id}`) [機器人執行]"
                else:
                    actor_label = f"👤 {actor.mention} (`{actor.id}`)"
                return actor_label, entry.reason
        except discord.Forbidden:
            return "⚠️ 缺少檢視審計日誌權限", None
        except Exception as e:
            logger.debug(f"反查 Audit Log 略過: {e}")

        return "系統自動 / 未知來源", None

    @staticmethod
    def _format_roles(roles: list[discord.Role]) -> str:
        filtered = [r.mention for r in roles if not r.is_default()]
        return ", ".join(filtered) if filtered else "None"

    def _is_log_thread(self, channel_id: int) -> bool:
        return channel_id in {cid for cid in self.log_channels.values() if cid is not None}

    # ==========================================
    # 0. 全域斜線指令執行審計（明確記錄誰啟動了機器人指令）
    # ==========================================
    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction: discord.Interaction, command: discord.app_commands.Command):
        if not interaction.guild:
            return
        params = interaction.namespace.__dict__ if interaction.namespace else {}
        param_str = ", ".join(f"`{k}={v}`" for k, v in params.items()) if params else "無參數"

        embed = discord.Embed(
            title="🤖 機器人指令啟動紀錄 (Command Executed)",
            description=f"成員 {interaction.user.mention} 啟動了指令 **`/{command.qualified_name}`**",
            color=discord.Color.blurple(),
            timestamp=datetime.now(timezone.utc)
        )
        auth_role_label = await get_execution_authority_label(interaction, command.qualified_name)
        embed.add_field(name="啟動者 (Initiator)", value=f"👤 {interaction.user.mention} (`{interaction.user.id}`)", inline=True)
        embed.add_field(name="憑藉授權身分組 (Authority Role)", value=f"`{auth_role_label}`", inline=True)
        embed.add_field(name="執行位置", value=interaction.channel.mention if interaction.channel else "Unknown", inline=True)
        embed.add_field(name="輸入參數", value=param_str[:1024], inline=False)
        await self.dispatch_log("audit", embed)

    # ==========================================
    # 1. 成員日誌 (Member Log)
    # ==========================================
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        embed = discord.Embed(
            title="Member Joined",
            description=f"{member.mention} has joined **{member.guild.name}**",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Member", value=f"{member.name} ({member.mention})", inline=True)
        embed.add_field(name="User ID", value=str(member.id), inline=True)
        embed.add_field(name="Account Created", value=discord.utils.format_dt(member.created_at, "F"), inline=True)
        await self.dispatch_log("member", embed)

    @commands.Cog.listener()
    async def on_member_remove(self, member: discord.Member):
        embed = discord.Embed(
            title="Member Left",
            description=f"**{member.name}** has left **{member.guild.name}**",
            color=discord.Color.orange(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Member", value=member.name, inline=True)
        embed.add_field(name="User ID", value=str(member.id), inline=True)
        embed.add_field(name="Previous Roles", value=self._format_roles(member.roles)[:1024], inline=False)
        await self.dispatch_log("member", embed)

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if before.nick != after.nick:
            actor_label, reason = await self._resolve_actor(after.guild, discord.AuditLogAction.member_update, after.id)
            embed = discord.Embed(
                title="Member Nickname Updated",
                description=f"{after.mention} 變更了伺服器暱稱",
                color=discord.Color.blue(),
                timestamp=datetime.now(timezone.utc)
            )
            embed.add_field(name="執行者 (Actor)", value=actor_label, inline=False)
            embed.add_field(name="Before", value=before.nick or before.name, inline=True)
            embed.add_field(name="After", value=after.nick or after.name, inline=True)
            await self.dispatch_log("member", embed)

        if before.roles != after.roles:
            added = [r.mention for r in after.roles if r not in before.roles]
            removed = [r.mention for r in before.roles if r not in after.roles]
            if added or removed:
                actor_label, reason = await self._resolve_actor(after.guild, discord.AuditLogAction.member_role_update, after.id)
                embed = discord.Embed(
                    title="Member Roles Updated",
                    description=f"**{after.display_name}** ({after.mention}) 的身分組已變更",
                    color=discord.Color.gold(),
                    timestamp=datetime.now(timezone.utc)
                )
                embed.add_field(name="執行者 (Actor)", value=actor_label, inline=False)
                if reason:
                    embed.add_field(name="觸發行為 / 來源 (Behavior)", value=f"`{reason}`", inline=False)
                if added:
                    embed.add_field(name="Added Roles", value=", ".join(added), inline=True)
                if removed:
                    embed.add_field(name="Removed Roles", value=", ".join(removed), inline=True)
                embed.add_field(name="Target User ID", value=str(after.id), inline=True)
                await self.dispatch_log("roles", embed)

    # ==========================================
    # 2. 身分日誌 (Roles Log)：反查是誰建立/刪除/修改了身分組
    # ==========================================
    @commands.Cog.listener()
    async def on_guild_role_create(self, role: discord.Role):
        actor_label, reason = await self._resolve_actor(role.guild, discord.AuditLogAction.role_create, role.id)
        embed = discord.Embed(
            title="Role Created",
            description=f"建立了新身分組：{role.mention} (`{role.name}`)",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="執行者 (Actor)", value=actor_label, inline=True)
        embed.add_field(name="Role ID", value=str(role.id), inline=True)
        if reason:
            embed.add_field(name="觸發行為 (Behavior)", value=f"`{reason}`", inline=False)
        await self.dispatch_log("roles", embed)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role: discord.Role):
        actor_label, reason = await self._resolve_actor(role.guild, discord.AuditLogAction.role_delete, role.id)
        embed = discord.Embed(
            title="Role Deleted",
            description=f"刪除了身分組：{role.name} ({role.id})",
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="執行者 (Actor)", value=actor_label, inline=True)
        if reason:
            embed.add_field(name="觸發行為 (Behavior)", value=f"{reason}", inline=False)
        await self.dispatch_log("roles", embed)

    @commands.Cog.listener()
    async def on_guild_role_update(self, before: discord.Role, after: discord.Role):
        changes = []
        if before.name != after.name:
            changes.append(f"Name: {before.name} ➔ {after.name}")
        if before.color != after.color:
            changes.append(f"Color: {before.color} ➔ {after.color}")
        if before.position != after.position:
            changes.append(f"Position: {before.position} ➔ {after.position}")
        if before.permissions != after.permissions:
            changes.append("Permissions: 權限位元已修改")
        if not changes:
            return
        actor_label, reason = await self._resolve_actor(after.guild, discord.AuditLogAction.role_update, after.id)
        embed = discord.Embed(
            title="Role Updated",
            description=f"身分組 {after.mention} 屬性變更：\n" + "\n".join(changes),
            color=discord.Color.gold(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="執行者 (Actor)", value=actor_label, inline=True)
        embed.add_field(name="Role ID", value=str(after.id), inline=True)
        if reason:
            embed.add_field(name="觸發行為 (Behavior)", value=f"{reason}", inline=False)
        await self.dispatch_log("roles", embed)

    # ==========================================
    # 3. 事件日誌 (Events Log)
    # ==========================================
    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel):
        actor_label, reason = await self._resolve_actor(channel.guild, discord.AuditLogAction.channel_create, channel.id)
        embed = discord.Embed(
            title="Channel Created",
            description=f"建立了新頻道：{channel.mention} ({channel.name})",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="執行者 (Actor)", value=actor_label, inline=True)
        if reason:
            embed.add_field(name="觸發行為 (Behavior)", value=f"{reason}", inline=False)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        actor_label, reason = await self._resolve_actor(channel.guild, discord.AuditLogAction.channel_delete, channel.id)
        embed = discord.Embed(
            title="Channel Deleted",
            description=f"刪除了頻道：#{channel.name} ({channel.id})",
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="執行者 (Actor)", value=actor_label, inline=True)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before: discord.abc.GuildChannel, after: discord.abc.GuildChannel):
        changes = []
        if before.name != after.name:
            changes.append(f"Name: {before.name} ➔ {after.name}")
        if before.overwrites != after.overwrites:
            changes.append("Permissions: 頻道權限覆寫已更新")
        if not changes:
            return
        actor_label, reason = await self._resolve_actor(after.guild, discord.AuditLogAction.channel_update, after.id)
        embed = discord.Embed(
            title="Channel Updated",
            description=f"頻道 {after.mention} 已更新：\n" + "\n".join(changes),
            color=discord.Color.blue(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="執行者 (Actor)", value=actor_label, inline=True)
        if reason:
            embed.add_field(name="觸發行為 (Behavior)", value=f"{reason}", inline=False)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_member_ban(self, guild: discord.Guild, user: discord.User | discord.Member):
        actor_label, reason = await self._resolve_actor(guild, discord.AuditLogAction.ban, user.id)
        embed = discord.Embed(
            title="Member Banned",
            description=f"{user.name} ({user.id}) 已被伺服器封鎖",
            color=discord.Color.dark_red(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="執行者 (Actor)", value=actor_label, inline=True)
        embed.add_field(name="原因 (Reason)", value=reason or "未填寫", inline=False)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_member_unban(self, guild: discord.Guild, user: discord.User):
        actor_label, reason = await self._resolve_actor(guild, discord.AuditLogAction.unban, user.id)
        embed = discord.Embed(
            title="Member Unbanned",
            description=f"{user.name} ({user.id}) 已解除封鎖",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="執行者 (Actor)", value=actor_label, inline=True)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_invite_create(self, invite: discord.Invite):
        actor_label = f"🤖 {invite.inviter.mention}" if (invite.inviter and invite.inviter.bot) else (
            f"👤 {invite.inviter.mention}" if invite.inviter else "Unknown"
        )
        embed = discord.Embed(
            title="Server Invite Created",
            description=f"建立了新邀請碼 {invite.code}",
            color=discord.Color.teal(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="建立者 (Actor)", value=actor_label, inline=True)
        await self.dispatch_log("events", embed)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        full_member = await get_or_fetch_member(member.guild, member.id) or member
        if before.channel is None and after.channel is not None:
            desc = f"{full_member.mention} 進入語音頻道 {after.channel.mention}"
        elif before.channel is not None and after.channel is None:
            desc = f"{full_member.mention} 離開語音頻道 {before.channel.mention}"
        elif before.channel != after.channel:
            desc = f"{full_member.mention} 切換語音頻道：{before.channel.mention} ➔ {after.channel.mention}"
        else:
            desc = f"{full_member.mention} 語音狀態變更（靜音：{after.self_mute} / 伺服器強制靜音：{after.mute}）"
        embed = discord.Embed(
            title="Voice State Updated",
            description=desc,
            color=discord.Color.purple(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="Roles Snapshot", value=self._format_roles(full_member.roles)[:1024], inline=False)
        await self.dispatch_log("events", embed)

    # ==========================================
    # 4. 審計與子區日誌 (Audit / Thread Log)
    # ==========================================
    @commands.Cog.listener()
    async def on_message_delete(self, message: discord.Message):
        if not message.guild or self._is_log_thread(message.channel.id):
            return
        actor_label, _ = await self._resolve_actor(message.guild, discord.AuditLogAction.message_delete, message.author.id if message.author else None)
        author_tag = f"{message.author.mention} ({message.author.id})" if message.author else "Unknown"
        if message.author and message.author.bot:
            author_tag += " 🤖[Bot]"
        embed = discord.Embed(
            title="Message Deleted",
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="原發言者 (Author)", value=author_tag, inline=True)
        embed.add_field(name="刪除執行者 (Deleted By)", value=actor_label, inline=True)
        embed.add_field(name="Channel", value=message.channel.mention, inline=True)
        embed.add_field(name="Content", value=(message.content or "[無文字/Embed訊息]")[:1024], inline=False)
        await self.dispatch_log("audit", embed)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        if not before.guild or self._is_log_thread(before.channel.id) or before.content == after.content:
            return
        author_tag = f"{after.author.mention} ({after.author.id})"
        if after.author.bot:
            author_tag += " 🤖[Bot]"
        embed = discord.Embed(
            title="Message Edited",
            description=f"[跳轉至訊息]({after.jump_url})",
            color=discord.Color.blue(),
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="修改者 (Editor)", value=author_tag, inline=True)
        embed.add_field(name="Channel", value=after.channel.mention, inline=True)
        embed.add_field(name="Before", value=(before.content or "[空]")[:1024], inline=False)
        embed.add_field(name="After", value=(after.content or "[空]")[:1024], inline=False)
        await self.dispatch_log("audit", embed)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if not payload.guild_id or self._is_log_thread(payload.channel_id):
            return
        embed = discord.Embed(
            title="Reaction Added",
            description=f"<@{payload.user_id}> 在 <#{payload.channel_id}> 添加了反應 {payload.emoji}",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        await self.dispatch_log("audit", embed)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if not payload.guild_id or self._is_log_thread(payload.channel_id):
            return
        embed = discord.Embed(
            title="Reaction Removed",
            description=f"<@{payload.user_id}> 在 <#{payload.channel_id}> 移除了反應 {payload.emoji}",
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc)
        )
        await self.dispatch_log("audit", embed)

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread):
        if self._is_log_thread(thread.id):
            return
        owner_tag = f"<@{thread.owner_id}>" if thread.owner_id else "Unknown"
        embed = discord.Embed(
            title="Thread Created",
            description=f"建立了新討論串：{thread.mention} ({thread.name})\n• 建立者：{owner_tag}",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        await self.dispatch_log("thread", embed)

    @commands.Cog.listener()
    async def on_thread_delete(self, thread: discord.Thread):
        if self._is_log_thread(thread.id):
            return
        actor_label, _ = await self._resolve_actor(thread.guild, discord.AuditLogAction.thread_delete, thread.id)
        embed = discord.Embed(
            title="Thread Deleted",
            description=f"刪除了討論串：{thread.name} ({thread.id})\n• 刪除執行者：{actor_label}",
            color=discord.Color.red(),
            timestamp=datetime.now(timezone.utc)
        )
        await self.dispatch_log("thread", embed)

    @commands.Cog.listener()
    async def on_thread_member_join(self, member: discord.ThreadMember):
        if self._is_log_thread(member.thread.id):
            return
        embed = discord.Embed(
            title="Thread Member Joined",
            description=f"<@{member.id}> 加入了討論串 {member.thread.mention}",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        await self.dispatch_log("thread", embed)

    @commands.Cog.listener()
    async def on_thread_member_remove(self, member: discord.ThreadMember):
        if self._is_log_thread(member.thread.id):
            return
        embed = discord.Embed(
            title="Thread Member Left",
            description=f"<@{member.id}> 離開了討論串 {member.thread.mention}",
            color=discord.Color.orange(),
            timestamp=datetime.now(timezone.utc)
        )
        await self.dispatch_log("thread", embed)

async def setup(bot: commands.Bot):
    await bot.add_cog(AuditLoggerCog(bot))

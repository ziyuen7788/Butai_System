import discord
from discord import app_commands
from discord.ext import commands, tasks

from core.guards import require_rbac, get_or_fetch_member
from core.response import SafeResponse

class ForumPollView(discord.ui.View):
    """持久化論壇提案投票按鈕（支持 / 反對 / 棄權）"""
    def __init__(self):
        super().__init__(timeout=None)

    async def _cast_vote(self, interaction: discord.Interaction, choice: str):
        bot = interaction.client
        thread_id = interaction.channel.id
        user_id = interaction.user.id

        async with bot.lock.acquire(f"poll:{thread_id}:user:{user_id}", wait_timeout_ms=0):
            poll = await bot.db.fetchrow(
                "SELECT message_id, title, is_closed FROM forum_polls WHERE thread_id = $1",
                thread_id
            )
            if not poll or poll["is_closed"]:
                return await SafeResponse.send(interaction, "⚠️ 此論壇投票已結束或不存在。", ephemeral=False)

            await bot.db.execute(
                """
                INSERT INTO forum_poll_votes (thread_id, user_id, choice, updated_at)
                VALUES ($1, $2, $3, NOW())
                ON CONFLICT (thread_id, user_id)
                DO UPDATE SET choice = $3, updated_at = NOW()
                """,
                thread_id, user_id, choice
            )

            counts = await bot.db.fetch(
                "SELECT choice, COUNT(*) AS cnt FROM forum_poll_votes WHERE thread_id = $1 GROUP BY choice",
                thread_id
            )
            tally = {"SUPPORT": 0, "OPPOSE": 0, "ABSTAIN": 0}
            for r in counts:
                tally[r["choice"]] = r["cnt"]

            embed = interaction.message.embeds[0]
            embed.set_field_at(0, name="👍 支持", value=f"**`{tally['SUPPORT']}`** 票", inline=True)
            embed.set_field_at(1, name="👎 反對", value=f"**`{tally['OPPOSE']}`** 票", inline=True)
            embed.set_field_at(2, name="⚪ 棄權", value=f"**`{tally['ABSTAIN']}`** 票", inline=True)
            await interaction.response.edit_message(embed=embed)

    @discord.ui.button(label="👍 支持", style=discord.ButtonStyle.success, custom_id="butai:poll:support")
    async def btn_support(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._cast_vote(interaction, "SUPPORT")

    @discord.ui.button(label="👎 反對", style=discord.ButtonStyle.danger, custom_id="butai:poll:oppose")
    async def btn_oppose(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._cast_vote(interaction, "OPPOSE")

    @discord.ui.button(label="⚪ 棄權", style=discord.ButtonStyle.secondary, custom_id="butai:poll:abstain")
    async def btn_abstain(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._cast_vote(interaction, "ABSTAIN")

class PollCog(commands.Cog):
    """論壇自動投票與防風控排程外掛"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(ForumPollView())
        self.dm_rate_limited_worker.start()

    async def cog_unload(self) -> None:
        self.dm_rate_limited_worker.cancel()

    @tasks.loop(minutes=5)
    async def dm_rate_limited_worker(self):
        """防風控私信排程器：嚴格限制每 5 分鐘僅派發 20 則私信通知（確認成功或永久無效才出隊）"""
        if not self.bot.db:
            return
        rows = await self.bot.db.fetch(
            "SELECT id, guild_id, user_id, thread_title, jump_url FROM poll_dm_queue ORDER BY id ASC LIMIT 20"
        )
        if not rows:
            return

        for r in rows:
            guild = self.bot.get_guild(r["guild_id"])
            if not guild:
                continue
            member = await get_or_fetch_member(guild, r["user_id"])
            if not member or member.bot:
                # 成員已離開伺服器或為機器人帳號，屬於永久無效目標，直接出隊
                await self.bot.db.execute("DELETE FROM poll_dm_queue WHERE id = $1", r["id"])
                continue

            embed = discord.Embed(
                title="📢 鍵政大舞台｜新論壇提案投票通知",
                description=f"議題：**{r['thread_title']}**\n👉 [點擊前往論壇參與表決]({r['jump_url']})",
                color=discord.Color.blurple()
            )
            status = await SafeResponse.safe_dm(member, embed=embed, return_status=True)
            if status in ("SENT", "FORBIDDEN"):
                await self.bot.db.execute("DELETE FROM poll_dm_queue WHERE id = $1", r["id"])

    @dm_rate_limited_worker.before_loop
    async def before_dm_worker(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread):
        if not isinstance(thread.parent, discord.ForumChannel) or not self.bot.db:
            return

        cfg = await self.bot.db.fetchrow(
            "SELECT is_enabled, notify_mode, notify_channel_id, notify_role_id FROM forum_poll_configs WHERE forum_channel_id = $1",
            thread.parent.id
        )
        if not cfg or not cfg["is_enabled"]:
            return

        embed = discord.Embed(
            title=f"🗳️ 論壇議題表決：{thread.name}",
            description="請點擊下方按鈕表達立場（可隨時點擊其他選項改票）：",
            color=discord.Color.gold()
        )
        embed.add_field(name="👍 支持", value="**`0`** 票", inline=True)
        embed.add_field(name="👎 反對", value="**`0`** 票", inline=True)
        embed.add_field(name="⚪ 棄權", value="**`0`** 票", inline=True)

        msg = await thread.send(embed=embed, view=ForumPollView())
        await self.bot.db.execute(
            "INSERT INTO forum_polls (thread_id, guild_id, message_id, title) VALUES ($1, $2, $3, $4)",
            thread.id, thread.guild.id, msg.id, thread.name
        )

        mode = cfg["notify_mode"]
        if mode == "channel" and cfg["notify_channel_id"]:
            ch = thread.guild.get_channel(cfg["notify_channel_id"])
            if ch:
                role_ping = f"<@&{cfg['notify_role_id']}> " if cfg["notify_role_id"] else ""
                await ch.send(f"{role_ping}📢 新論壇投票已開啟：**{thread.name}** ➔ {thread.jump_url}")
        elif mode == "dm":
            if not thread.guild.chunked:
                await thread.guild.chunk(cache=True)
            targets = [
                m.id for m in thread.guild.members
                if not m.bot and (cfg["notify_role_id"] is None or any(r.id == cfg["notify_role_id"] for r in m.roles))
            ]
            if targets:
                records = [(thread.guild.id, thread.id, uid, thread.name, thread.jump_url) for uid in targets]
                await self.bot.db.executemany(
                    "INSERT INTO poll_dm_queue (guild_id, thread_id, user_id, thread_title, jump_url) VALUES ($1, $2, $3, $4, $5)",
                    records
                )

    @app_commands.command(name="forum_poll", description="設定論壇發帖自動投票與防風控通知模式")
    @app_commands.choices(
        action=[
            app_commands.Choice(name="開啟 (on)", value="on"),
            app_commands.Choice(name="關閉 (off)", value="off"),
        ],
        notify_mode=[
            app_commands.Choice(name="無通知 (none)", value="none"),
            app_commands.Choice(name="指定頻道艾特發送 (channel)", value="channel"),
            app_commands.Choice(name="私信防風控排程每5分鐘20人 (dm)", value="dm"),
        ]
    )
    @require_rbac("forum_poll")
    async def forum_poll_cmd(
        self,
        interaction: discord.Interaction,
        forum: discord.ForumChannel,
        action: app_commands.Choice[str],
        notify_mode: app_commands.Choice[str] = None,
        notify_channel: discord.TextChannel | None = None,
        notify_role: discord.Role | None = None
    ):
        is_on = action.value == "on"
        mode_val = notify_mode.value if notify_mode else "none"
        await self.bot.db.execute(
            """
            INSERT INTO forum_poll_configs (forum_channel_id, guild_id, is_enabled, notify_mode, notify_channel_id, notify_role_id, updated_at)
            VALUES ($1, $2, $3, $4, $5, $6, NOW())
            ON CONFLICT (forum_channel_id)
            DO UPDATE SET is_enabled = $3, notify_mode = $4, notify_channel_id = $5, notify_role_id = $6, updated_at = NOW()
            """,
            forum.id, interaction.guild.id, is_on, mode_val,
            notify_channel.id if notify_channel else None,
            notify_role.id if notify_role else None
        )
        msg = f"✅ 已為論壇 {forum.mention} 開啟自動投票（通知模式：`{mode_val}`）。" if is_on else f"🛑 已關閉 {forum.mention} 的自動投票。"
        await SafeResponse.send(interaction, msg, ephemeral=False)

async def setup(bot: commands.Bot):
    await bot.add_cog(PollCog(bot))

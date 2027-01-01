from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands, tasks

from core.guards import require_rbac, is_core_admin
from core.response import SafeResponse
from services.ticket_rules import check_can_open_ticket, is_ticket_expired

class TicketCloseView(discord.ui.View):
    """工單私人子區內的結案按鈕"""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="🔒 結案並關閉工單",
        style=discord.ButtonStyle.danger,
        custom_id="butai:ticket:close"
    )
    async def close_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        bot = interaction.client
        thread = interaction.channel
        if not isinstance(thread, discord.Thread):
            return

        async with bot.lock.acquire(f"ticket:close:{thread.id}", wait_timeout_ms=0):
            row = await bot.db.fetchrow(
                "SELECT id, user_id, status FROM ticket_records WHERE thread_id = $1",
                thread.id
            )
            if not row or row["status"] != "OPEN":
                return await SafeResponse.send(interaction, "⚠️ 此工單已經結案。", ephemeral=False)

            await bot.db.execute(
                "UPDATE ticket_records SET status = 'CLOSED', closed_at = NOW() WHERE id = $1",
                row["id"]
            )

        await interaction.response.send_message(
            f"🔒 工單已由 {interaction.user.mention} 結案（開票人將進入 3 天冷卻期）。"
        )
        try:
            opener = interaction.guild.get_member(row["user_id"])
            if opener:
                await thread.remove_user(opener)
            await thread.edit(archived=True, locked=True)
        except discord.HTTPException:
            pass


class TicketPanelView(discord.ui.View):
    """持久化開票申請面板"""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="📩 開啟私人服務工單",
        style=discord.ButtonStyle.success,
        custom_id="butai:ticket:open"
    )
    async def open_ticket(self, interaction: discord.Interaction, button: discord.ui.Button):
        bot = interaction.client
        guild = interaction.guild
        user = interaction.user

        async with bot.lock.acquire(f"ticket:open:{guild.id}:{user.id}", wait_timeout_ms=0):
            cfg = await bot.db.fetchrow(
                "SELECT staff_role_id, is_enabled FROM ticket_configs WHERE guild_id = $1",
                guild.id
            )
            if not cfg or not cfg["is_enabled"]:
                return await SafeResponse.send(interaction, "⚠️ 工單系統目前已暫停受理。", ephemeral=False)

            open_count = await bot.db.fetchval(
                "SELECT COUNT(*) FROM ticket_records WHERE guild_id = $1 AND user_id = $2 AND status = 'OPEN'",
                guild.id, user.id
            )
            last_closed = await bot.db.fetchval(
                "SELECT closed_at FROM ticket_records WHERE guild_id = $1 AND user_id = $2 AND status = 'CLOSED' ORDER BY closed_at DESC LIMIT 1",
                guild.id, user.id
            )
            allowed, reason = check_can_open_ticket(open_count > 0, last_closed)
            if not allowed:
                return await SafeResponse.send(interaction, reason, ephemeral=False)

            if not isinstance(interaction.channel, discord.TextChannel):
                return await SafeResponse.send(interaction, "❌ 請在文字頻道的工單面板點擊開單。", ephemeral=False)

            await interaction.response.defer(ephemeral=False)
            thread = await interaction.channel.create_thread(
                name=f"ticket-{user.name}-{user.id}",
                type=discord.ChannelType.private_thread,
                invitable=False
            )
            await thread.add_user(user)
            await bot.db.execute(
                "INSERT INTO ticket_records (guild_id, user_id, thread_id, status) VALUES ($1, $2, $3, 'OPEN')",
                guild.id, user.id, thread.id
            )

            staff_mention = f"<@&{cfg['staff_role_id']}>" if cfg["staff_role_id"] else ""
            embed = discord.Embed(
                title="🎫 私人客服／申訴工單已建立",
                description=(
                    f"開票人：{user.mention}\n"
                    f"請在此詳細說明您的需求或申訴事項。\n"
                    f"• 系統規則：超過 7 天未關閉將自動結案並移出開票人；關閉後需冷卻 3 天方可再次開單。"
                ),
                color=discord.Color.blurple()
            )
            await thread.send(content=f"{user.mention} {staff_mention}".strip(), embed=embed, view=TicketCloseView())
            await SafeResponse.send(interaction, f"✅ 工單已建立，請前往私人子區：{thread.mention}", ephemeral=False)


class TicketCog(commands.Cog):
    """防濫用工單系統外掛（單人單工單、3 天冷卻、7 天自動結案）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(TicketPanelView())
        self.bot.add_view(TicketCloseView())
        self.auto_close_stale_tickets.start()

    async def cog_unload(self) -> None:
        self.auto_close_stale_tickets.cancel()

    @tasks.loop(minutes=30)
    async def auto_close_stale_tickets(self):
        """背景排程：掃描超過 7 天未關閉的工單自動結案並移出開票人"""
        if not self.bot.db:
            return
        rows = await self.bot.db.fetch(
            "SELECT id, guild_id, user_id, thread_id, created_at FROM ticket_records WHERE status = 'OPEN'"
        )
        now = datetime.now(timezone.utc)
        for row in rows:
            if not is_ticket_expired(row["created_at"], now):
                continue
            await self.bot.db.execute(
                "UPDATE ticket_records SET status = 'CLOSED', closed_at = NOW() WHERE id = $1",
                row["id"]
            )
            guild = self.bot.get_guild(row["guild_id"])
            if not guild:
                continue
            thread = guild.get_thread(row["thread_id"])
            if thread:
                try:
                    await thread.send("⏰ 此工單已開啟超過 7 天，系統已自動結案並移出開票人。")
                    member = guild.get_member(row["user_id"])
                    if member:
                        await thread.remove_user(member)
                    await thread.edit(archived=True, locked=True)
                except discord.HTTPException:
                    pass

    @auto_close_stale_tickets.before_loop
    async def before_auto_close(self):
        await self.bot.wait_until_ready()

    ticket_group = app_commands.Group(name="ticket", description="工單系統配置指令")

    @ticket_group.command(name="channel", description="設定並發送工單申請面板，或關閉工單受理")
    @app_commands.choices(action=[
        app_commands.Choice(name="開啟並發送面板 (on)", value="on"),
        app_commands.Choice(name="關閉受理 (off)", value="off"),
    ])
    @require_rbac("ticket channel")
    async def ticket_channel(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        staff_role: discord.Role | None = None
    ):
        is_on = action.value == "on"
        staff_id = staff_role.id if staff_role else None
        await self.bot.db.execute(
            """
            INSERT INTO ticket_configs (guild_id, panel_channel_id, staff_role_id, is_enabled, updated_at)
            VALUES ($1, $2, $3, $4, NOW())
            ON CONFLICT (guild_id)
            DO UPDATE SET panel_channel_id = $2, staff_role_id = COALESCE($3, ticket_configs.staff_role_id), is_enabled = $4, updated_at = NOW()
            """,
            interaction.guild.id, interaction.channel.id, staff_id, is_on
        )
        if is_on:
            embed = discord.Embed(
                title="🏛️ 鍵政大舞台｜行政與申訴工單中心",
                description="點擊下方按鈕建立與管理團隊的專屬私人討論子區。\n• 每人同時僅限開啟 1 筆工單\n• 結案後冷卻 3 天｜超過 7 天自動結案",
                color=discord.Color.gold()
            )
            await interaction.channel.send(embed=embed, view=TicketPanelView())
            await SafeResponse.send(interaction, "✅ 已在此頻道發送工單申請面板。", ephemeral=False)
        else:
            await SafeResponse.send(interaction, "🛑 已暫停受理新的工單申請。", ephemeral=False)


async def setup(bot: commands.Bot):
    await bot.add_cog(TicketCog(bot))

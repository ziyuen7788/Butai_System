import json
from datetime import datetime, timedelta, timezone
import discord
from discord import app_commands
from discord.ext import commands, tasks

from core.guards import require_rbac
from core.response import SafeResponse

class WelcomeGreetView(discord.ui.View):
    """持久化打招呼按鈕：每人限按一次，3 天後自動自刪按鈕保留文字"""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="👋 打招呼歡迎新朋友",
        style=discord.ButtonStyle.primary,
        custom_id="butai:welcome:greet"
    )
    async def greet_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        bot = interaction.client
        msg_id = interaction.message.id
        user_id = interaction.user.id

        async with bot.lock.acquire(f"welcome:greet:{msg_id}:{user_id}", wait_timeout_ms=0):
            row = await bot.db.fetchrow(
                "SELECT target_user_id, greeted_users, button_removed, expires_at FROM welcome_messages WHERE message_id = $1",
                msg_id
            )
            if not row or row["button_removed"]:
                return await SafeResponse.send(interaction, "⏳ 此歡迎按鈕已到期失效。", ephemeral=False)

            if row["expires_at"] and datetime.now(timezone.utc) >= row["expires_at"]:
                return await SafeResponse.send(interaction, "⏳ 此歡迎按鈕已超過有效期限。", ephemeral=False)

            if user_id == row["target_user_id"]:
                return await SafeResponse.send(interaction, "😊 你就是本則歡迎卡片的主角喔！", ephemeral=False)

            greeted: list[int] = json.loads(row["greeted_users"]) if isinstance(row["greeted_users"], str) else list(row["greeted_users"])
            if user_id in greeted:
                return await SafeResponse.send(interaction, "⚠️ 你已經向這位新朋友打過招呼了（每人限按一次）。", ephemeral=False)

            greeted.append(user_id)
            await bot.db.execute(
                "UPDATE welcome_messages SET greeted_users = $1::jsonb WHERE message_id = $2",
                json.dumps(greeted), msg_id
            )

        await interaction.response.send_message(
            f"🎉 {interaction.user.mention} 熱情地向 <@{row['target_user_id']}> 打了聲招呼！（累計 `{len(greeted)}` 人歡迎）"
        )

class WelcomeCog(commands.Cog):
    """社群迎新互動外掛（支援 3 天按鈕自動清理排程）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        self.bot.add_view(WelcomeGreetView())
        self.cleanup_expired_buttons.start()

    async def cog_unload(self) -> None:
        self.cleanup_expired_buttons.cancel()

    @tasks.loop(minutes=10)
    async def cleanup_expired_buttons(self):
        """背景排程：將超過 3 天的迎新卡片移除按鈕並保留文字"""
        if not self.bot.db:
            return
        rows = await self.bot.db.fetch(
            "SELECT message_id, channel_id FROM welcome_messages WHERE button_removed = FALSE AND expires_at <= NOW() LIMIT 50"
        )
        for row in rows:
            try:
                ch = self.bot.get_channel(row["channel_id"]) or await self.bot.fetch_channel(row["channel_id"])
                if not ch:
                    continue
                msg = await ch.fetch_message(row["message_id"])
                await msg.edit(view=None)
                await self.bot.db.execute(
                    "UPDATE welcome_messages SET button_removed = TRUE WHERE message_id = $1",
                    row["message_id"]
                )
            except discord.NotFound:
                # 訊息已被手動刪除或頻道已不存在，標記為已清理避免重複查詢
                await self.bot.db.execute(
                    "UPDATE welcome_messages SET button_removed = TRUE WHERE message_id = $1",
                    row["message_id"]
                )
            except Exception:
                # 暫時性網路或 API 錯誤，保留 button_removed = FALSE 留待下個週期重試
                pass

    @cleanup_expired_buttons.before_loop
    async def before_cleanup(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot or not self.bot.db:
            return
        cfg = await self.bot.db.fetchrow(
            "SELECT channel_id, is_enabled FROM welcome_configs WHERE guild_id = $1",
            member.guild.id
        )
        if not cfg or not cfg["is_enabled"]:
            return

        ch = member.guild.get_channel(cfg["channel_id"])
        if not ch:
            return

        embed = discord.Embed(
            title="🎊 歡迎加入鍵政大舞台！",
            description=f"歡迎 {member.mention} 來到社群！點擊下方按鈕向新朋友打個招呼吧（按鈕將於 3 天後自動收起）。",
            color=discord.Color.brand_green()
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        msg = await ch.send(content=member.mention, embed=embed, view=WelcomeGreetView())

        expires_at = datetime.now(timezone.utc) + timedelta(days=3)
        await self.bot.db.execute(
            """
            INSERT INTO welcome_messages (message_id, guild_id, channel_id, target_user_id, expires_at)
            VALUES ($1, $2, $3, $4, $5)
            """,
            msg.id, member.guild.id, ch.id, member.id, expires_at
        )

    @app_commands.command(name="welcome", description="設定或開關新成員自動迎新通知")
    @app_commands.choices(action=[
        app_commands.Choice(name="開啟 (on)", value="on"),
        app_commands.Choice(name="關閉 (off)", value="off"),
    ])
    @require_rbac("welcome")
    async def welcome_cmd(
        self,
        interaction: discord.Interaction,
        action: app_commands.Choice[str],
        channel: discord.TextChannel | None = None
    ):
        is_on = action.value == "on"
        target_ch = channel or interaction.channel
        await self.bot.db.execute(
            """
            INSERT INTO welcome_configs (guild_id, channel_id, is_enabled, updated_at)
            VALUES ($1, $2, $3, NOW())
            ON CONFLICT (guild_id)
            DO UPDATE SET channel_id = $2, is_enabled = $3, updated_at = NOW()
            """,
            interaction.guild.id, target_ch.id, is_on
        )
        status_str = f"✅ 已開啟迎新系統，通知頻道設為 {target_ch.mention}" if is_on else "🛑 已關閉迎新系統。"
        await SafeResponse.send(interaction, status_str, ephemeral=False)

async def setup(bot: commands.Bot):
    await bot.add_cog(WelcomeCog(bot))

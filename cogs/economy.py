import os
import asyncio
import logging
from datetime import datetime, timezone
import discord
from discord import app_commands
from discord.ext import commands

from services.points_logic import calculate_message_points
from core.response import SafeResponse

logger = logging.getLogger("ButaiDCBot.Economy")

class EconomyCog(commands.Cog):
    """社群貢獻與財政日誌積分系統（內建 Redis ＋ 無 Redis 記憶體雙層防洗版刷分護盾）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        val = os.getenv("LOG_FINANCIAL_ID", "").strip()
        self.financial_log_id = int(val) if val.isdigit() else None
        self._local_cooldowns: dict[str, float] = {}

    async def _acquire_cooldown(self, key: str, ttl_seconds: int) -> bool:
        """優先使用 Redis SET NX EX；若未啟用 Redis 則自動降級為本地記憶體 TTL 節流"""
        if getattr(self.bot, "redis", None):
            try:
                ok = await self.bot.redis.set(key, "1", nx=True, ex=ttl_seconds)
                return bool(ok)
            except Exception:
                pass

        now = asyncio.get_running_loop().time()
        if len(self._local_cooldowns) > 2000:
            self._local_cooldowns = {k: exp for k, exp in self._local_cooldowns.items() if exp > now}

        if self._local_cooldowns.get(key, 0.0) > now:
            return False
        self._local_cooldowns[key] = now + ttl_seconds
        return True

    async def _send_financial_log(self, description: str) -> None:
        if not self.financial_log_id:
            return
        channel = self.bot.get_channel(self.financial_log_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(self.financial_log_id)
            except Exception:
                return

        embed = discord.Embed(
            title="Success",
            description=description,
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        try:
            await channel.send(embed=embed)
        except discord.HTTPException as e:
            logger.warning(f"⚠️ 寫入財政日誌失敗: {e}")

    async def _grant_points(self, guild_id: int, user_id: int, delta: int, reason: str) -> None:
        async with self.bot.db.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """
                    INSERT INTO user_points (guild_id, user_id, balance, updated_at)
                    VALUES ($1, $2, $3, NOW())
                    ON CONFLICT (guild_id, user_id)
                    DO UPDATE SET balance = user_points.balance + $3, updated_at = NOW()
                    """,
                    guild_id, user_id, delta
                )
                await conn.execute(
                    """
                    INSERT INTO points_ledger (guild_id, user_id, delta, reason)
                    VALUES ($1, $2, $3, $4)
                    """,
                    guild_id, user_id, delta, reason
                )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if not message.guild or message.author.bot:
            return

        points, reasons = calculate_message_points(message.content, len(message.attachments))
        if points <= 0:
            return

        # 防刷分冷卻：同一成員每 60 秒僅結算一次發言積分（自動相容無 Redis 環境）
        cd_key = f"butai:pts:msg_cd:{message.guild.id}:{message.author.id}"
        if not await self._acquire_cooldown(cd_key, 60):
            return

        reason_str = " ".join(reasons) if reasons else "Active participation."
        await self._grant_points(message.guild.id, message.author.id, points, reason_str)
        await self._send_financial_log(f"{message.author.mention} earned {points} points. {reason_str}")

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if not payload.guild_id or str(payload.emoji) != "👍":
            return

        # 防止重複取消按讚再按讚的刷分漏洞（自動相容無 Redis 環境）
        dedup_key = f"butai:pts:like:{payload.message_id}:{payload.user_id}"
        if not await self._acquire_cooldown(dedup_key, 86400 * 7):
            return

        channel = self.bot.get_channel(payload.channel_id)
        if not channel:
            return
        try:
            msg = await channel.fetch_message(payload.message_id)
        except Exception:
            return

        # 禁止自己給自己按讚刷分，且機器人訊息不計分
        if msg.author.bot or msg.author.id == payload.user_id:
            return

        reward = 10
        await self._grant_points(payload.guild_id, msg.author.id, reward, f"Received 👍 from {payload.user_id}")
        await self._send_financial_log(
            f"{msg.author.mention} received 👍 from <@{payload.user_id}> and earned {reward} points."
        )

    @app_commands.command(name="points", description="查詢目前累積的社群貢獻積分")
    async def check_points(self, interaction: discord.Interaction, member: discord.Member | None = None):
        target = member or interaction.user
        balance = await self.bot.db.fetchval(
            "SELECT balance FROM user_points WHERE guild_id = $1 AND user_id = $2",
            interaction.guild.id, target.id
        )
        await SafeResponse.send(
            interaction,
            f"💰 **{target.display_name}** 目前的社群貢獻積分為：**`{balance or 0}` points**",
            ephemeral=True
        )

async def setup(bot: commands.Bot):
    await bot.add_cog(EconomyCog(bot))

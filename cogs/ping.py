import time
import discord
from discord import app_commands
from discord.ext import commands
from core.response import SafeResponse

class PingCog(commands.Cog):
    """系統延遲與微核心健康狀態檢測外掛"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="ping", description="檢測機器人延遲（Gateway / API）以及資料庫、Redis 連線健康狀態")
    async def ping_cmd(self, interaction: discord.Interaction):
        t0 = time.perf_counter()
        await interaction.response.defer()
        api_ms = round((time.perf_counter() - t0) * 1000, 1)
        ws_ms = round(self.bot.latency * 1000, 1)

        # 檢測 PostgreSQL 延遲
        db_status = "⚠️ 未連線"
        if getattr(self.bot, "db", None):
            try:
                t_db = time.perf_counter()
                await self.bot.db.fetchval("SELECT 1")
                db_ms = round((time.perf_counter() - t_db) * 1000, 1)
                db_status = f"🟢 正常 (`{db_ms} ms`)"
            except Exception:
                db_status = "🔴 異常"

        # 檢測 Redis 延遲
        redis_status = "🟡 未啟用（已切換至 PostgreSQL 顧問鎖）"
        if getattr(self.bot, "redis", None):
            try:
                t_rd = time.perf_counter()
                await self.bot.redis.ping()
                rd_ms = round((time.perf_counter() - t_rd) * 1000, 1)
                redis_status = f"🟢 正常 (`{rd_ms} ms`)"
            except Exception:
                redis_status = "🔴 異常"

        embed = discord.Embed(
            title="🏓 Pong! Butai System 系統狀態報告",
            color=discord.Color.green() if ws_ms < 200 else discord.Color.orange()
        )
        embed.add_field(name="📡 Gateway 延遲", value=f"`{ws_ms} ms`", inline=True)
        embed.add_field(name="⚡ API 回應延遲", value=f"`{api_ms} ms`", inline=True)
        embed.add_field(name="🧩 已掛載外掛", value=f"`{len(self.bot.extensions)}` 個", inline=True)
        embed.add_field(name="🗄️ PostgreSQL 資料庫", value=db_status, inline=False)
        embed.add_field(name="🔒 Redis 分散式鎖", value=redis_status, inline=False)

        await SafeResponse.send(interaction, embed=embed, ephemeral=False)

async def setup(bot: commands.Bot):
    await bot.add_cog(PingCog(bot))

import os
import sys
import glob
import asyncio
import logging
import asyncpg
import redis.asyncio as redis
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from core.guards import GovernanceAccessError
from core.election_secret import get_election_hmac_secret
from core.redis_lock import HybridLockManager

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("ButaiDCBot")


class ButaiBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.members = True
        intents.message_content = True

        super().__init__(
            command_prefix="!",
            intents=intents,
            help_command=None
        )
        self.db: asyncpg.Pool | None = None
        self.redis: redis.Redis | None = None
        self.lock: HybridLockManager | None = None

    async def _send_audit_error(self, title: str, detail: str) -> None:
        """將機器人啟動或指令執行失敗詳細報錯同步寫入審計日誌 (LOG_AUDIT_ID)"""
        audit_val = os.getenv("LOG_AUDIT_ID", "").strip()
        if not audit_val.isdigit():
            return
        cid = int(audit_val)
        ch = self.get_channel(cid)
        if ch is None:
            try:
                ch = await self.fetch_channel(cid)
            except Exception:
                return
        if isinstance(ch, discord.Thread):
            try:
                await ch.join()
            except discord.HTTPException:
                pass
        embed = discord.Embed(
            title=title,
            description=detail[:3900],
            color=discord.Color.dark_red()
        )
        try:
            await ch.send(embed=embed)
        except discord.HTTPException:
            pass

    async def setup_hook(self) -> None:
        # 選票雜湊必須使用獨立密鑰；缺失或仍為範例值時直接拒絕啟動。
        get_election_hmac_secret()

        database_url = os.getenv("DATABASE_URL")
        if not database_url:
            raise RuntimeError("環境變數缺少 DATABASE_URL")
        self.db = await asyncpg.create_pool(dsn=database_url, min_size=2, max_size=10)
        await self._run_auto_migrations()

        redis_url = os.getenv("REDIS_URL")
        if redis_url:
            self.redis = redis.from_url(redis_url, decode_responses=True)
            await self.redis.ping()
            logger.info("✅ Redis 連線池初始化成功")

        self.lock = HybridLockManager(self.redis, self.db)
        await self._load_all_cogs()
        self.tree.on_error = self.on_app_command_error

        test_guild_id = os.getenv("TEST_GUILD_ID")
        if test_guild_id:
            guild = discord.Object(id=int(test_guild_id))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            logger.info(f"✅ 已將斜線指令同步至測試伺服器 ({test_guild_id})")
        else:
            await self.tree.sync()
            logger.info("✅ 已將斜線指令同步至全域")

    async def _run_auto_migrations(self) -> None:
        sql_files = sorted(glob.glob("schemas/*.sql"))
        async with self.db.acquire() as conn:
            for file_path in sql_files:
                with open(file_path, "r", encoding="utf-8") as f:
                    sql_script = f.read()
                if sql_script.strip():
                    await conn.execute(sql_script)
                    logger.info(f"🗄️ 已執行資料表結構檢查/遷移: {file_path}")

    async def _load_all_cogs(self) -> None:
        cog_files = sorted(glob.glob("cogs/*.py"))
        for file_path in cog_files:
            filename = os.path.basename(file_path)
            if filename.startswith("_"):
                continue
            extension_name = f"cogs.{filename[:-3]}"
            try:
                await self.load_extension(extension_name)
                logger.info(f"🧩 成功掛載外掛模組: {extension_name}")
            except Exception as e:
                logger.error(f"❌ 掛載外掛失敗 {extension_name}: {e}", exc_info=True)
                await self._send_audit_error(
                    f"🚨 機器人啟動掛載外掛失敗：{extension_name}",
                    f"```py\n{e}\n```"
                )

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        if isinstance(error, GovernanceAccessError):
            msg = error.message
        elif isinstance(error, app_commands.CommandOnCooldown):
            msg = f"⏳ 指令冷卻中，請於 {error.retry_after:.1f} 秒後再試。"
        else:
            logger.error(f"指令執行發生未預期錯誤: {error}", exc_info=True)
            cmd_name = interaction.command.qualified_name if interaction.command else "Unknown"
            await self._send_audit_error(
                f"🚨 機器人執行失敗：`/{cmd_name}`",
                f"• **執行者**：{interaction.user.mention} (`{interaction.user.id}`)\n• **錯誤訊息**：\n```py\n{error}\n```"
            )
            msg = "⚠️ 系統執行時發生內部錯誤，已記錄至日誌。"

        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=False)
            else:
                await interaction.response.send_message(msg, ephemeral=False)
        except discord.NotFound:
            if interaction.channel:
                await interaction.channel.send(msg)

    async def close(self) -> None:
        if self.db:
            await self.db.close()
        if self.redis:
            await self.redis.close()
        await super().close()


async def main() -> None:
    if sys.platform != "win32":
        try:
            import uvloop
            asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
            logger.info("⚡ 已啟用 uvloop 高效能事件迴圈")
        except ImportError:
            pass

    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("環境變數缺少 DISCORD_TOKEN")

    bot = ButaiBot()
    async with bot:
        await bot.start(token)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("🛑 收到中斷訊號，機器人已安全關閉")

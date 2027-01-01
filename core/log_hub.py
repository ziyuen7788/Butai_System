import os
import logging
from dotenv import load_dotenv
import discord

logger = logging.getLogger("ButaiDCBot.LogHub")

class LogHub:
    """
    全系統統一分發與強制審計備份中心 (Single Source of Truth)
    規則：任何類別的日誌只要透過 LogHub.send 發出，除發往對應專責頻道外，
    100% 默認自動同步抄送一份至「審計日誌 Audit Log (LOG_AUDIT_ID)」，且自動去重防洗版。
    """

    ENV_MAP: dict[str, str] = {
        "audit": "LOG_AUDIT_ID",
        "execution": "LOG_EXECUTION_ID",
        "roles": "LOG_ROLES_ID",
        "member": "LOG_MEMBER_ID",
        "events": "LOG_EVENTS_ID",
        "thread": "LOG_THREAD_ID",
        "financial": "LOG_FINANCIAL_ID",
    }

    @classmethod
    def resolve_channel_id(cls, category: str) -> int | None:
        load_dotenv(override=True)
        env_key = cls.ENV_MAP.get(category)
        if not env_key:
            return None
        val = os.getenv(env_key, "").strip()
        return int(val) if val.isdigit() else None

    @classmethod
    async def send(
        cls,
        bot: discord.Client,
        guild: discord.Guild,
        embed: discord.Embed,
        category: str = "audit",
        extra_channel_ids: list[int | None] | None = None,
    ) -> list[int]:
        """
        統一發送日誌卡片：
        1. 發送至 category 對應的專責頻道（例如 execution ➔ #執行日誌）
        2. 發送至所有 extra_channel_ids 額外指定頻道
        3. 無條件默認抄送一份至 LOG_AUDIT_ID（審計日誌 Audit Log）
        回傳成功送達的頻道 ID 清單。
        """
        target_ids: list[int] = []

        primary_id = cls.resolve_channel_id(category)
        if primary_id:
            target_ids.append(primary_id)

        if extra_channel_ids:
            for eid in extra_channel_ids:
                if eid and eid not in target_ids:
                    target_ids.append(eid)

        # 核心鐵律：無論任何操作或日誌類別，100% 默認強制同步抄送一份至審計日誌 Audit Log
        audit_id = cls.resolve_channel_id("audit")
        if audit_id and audit_id not in target_ids:
            target_ids.append(audit_id)

        delivered: list[int] = []
        for cid in target_ids:
            ch = guild.get_channel_or_thread(cid)
            if ch is None:
                try:
                    ch = await bot.fetch_channel(cid)
                except Exception:
                    continue

            if isinstance(ch, discord.Thread):
                try:
                    await ch.join()
                except discord.HTTPException:
                    pass

            try:
                await ch.send(embed=embed)
                delivered.append(cid)
            except discord.HTTPException as e:
                logger.warning(f"⚠️ LogHub 發送至頻道 {cid} 失敗: {e}")

        return delivered

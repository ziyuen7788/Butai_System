import asyncio
import os
import json
import logging
from datetime import datetime, timezone
import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import require_rbac
from core.response import SafeResponse

logger = logging.getLogger("ButaiDCBot.AIModerator")

_SYSTEM_PROMPT = """你是一個大型公共政治與社會討論社群（「鍵政大舞台」）的內容安全與合規審查助手。
請針對使用者發送或編輯的訊息進行客觀風險評估，並嚴格以 JSON 格式回傳以下欄位（不要輸出任何 Markdown 標記以外的文字）：
{
  "severity_score": 0到10的整數（0為完全無害或正常鍵政辯論，10為嚴重違法、人肉搜索、暴力威脅或極端仇恨煽動）,
  "key_concerns": "簡述主要風險點，若無則填 N/A",
  "pattern_analysis": "分析語氣與互動模式（例如：正常觀點交鋒、情緒性感嘆、或針對特定個人的惡意攻擊）",
  "reasoning": "給出此評分的具體客觀推理依據",
  "is_offensive": true 或 false
}"""

class AIModeratorCog(commands.Cog):
    """AI 內容合規審查引擎（復刻結構化 Severity Score 風險報告，無 API Key 時自動待命）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        groq_root = "https://" + "groq.com"
        groq_api_host = "https://api." + "groq.com"
        groq_api_v1 = groq_api_host + "/openai/v1"
        base = os.getenv("AI_API_BASE_URL", groq_api_v1).rstrip("/")
        # 容錯處理：若使用者填寫官網或純 API 網域，自動補齊標準 OpenAI 相容路徑
        if base in (groq_root, groq_api_host):
            base = groq_api_v1
        self.api_url = f"{base}/chat/completions"
        self.api_key = os.getenv("AI_API_KEY", "").strip()
        self.model_name = os.getenv("AI_MODEL_NAME", "llama-3.3-70b-versatile").strip()

        val = os.getenv("LOG_THREAD_ID", "").strip()
        self.thread_log_id = int(val) if val.isdigit() else None
        self.session: aiohttp.ClientSession | None = None
        self._local_cooldowns: dict[str, float] = {}

    async def cog_load(self) -> None:
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12))
        if not self.api_key:
            logger.info("ℹ️ AI_API_KEY 未設定，AI 內容審查外掛處於靜默待命模式。")

    async def cog_unload(self) -> None:
        if self.session:
            await self.session.close()

    async def _acquire_cooldown(self, key: str, ttl_seconds: int) -> bool:
        """優先使用 Redis 節流；若未啟用 Redis 則自動降級為本地記憶體 TTL 節流"""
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

    async def _analyze_text(self, text: str) -> tuple[dict, int] | None:
        if not self.api_key or not self.session or len(text.strip()) < 2:
            return None

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": self.model_name,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": f"請審查以下訊息內容：\n{text[:1500]}"}
            ],
            "temperature": 0.1,
            "response_format": {"type": "json_object"}
        }

        try:
            async with self.session.post(self.api_url, headers=headers, json=payload) as resp:
                if resp.status != 200:
                    logger.warning(f"⚠️ AI 審查 API 回應異常狀態碼: {resp.status}")
                    return None
                data = await resp.json()
                raw_content = data["choices"][0]["message"]["content"]
                tokens_used = data.get("usage", {}).get("total_tokens", 0)
                return json.loads(raw_content), tokens_used
        except Exception as e:
            logger.warning(f"⚠️ AI 審查請求超時或解析失敗: {e}")
            return None

    async def _post_ai_report(self, message: discord.Message, result: dict, tokens: int) -> None:
        if not self.thread_log_id:
            return
        ch = self.bot.get_channel(self.thread_log_id) or await self.bot.fetch_channel(self.thread_log_id)
        if not ch:
            return

        score = int(result.get("severity_score", 0))
        is_offensive = bool(result.get("is_offensive", False))
        color = discord.Color.red() if (is_offensive or score >= 7) else (
            discord.Color.gold() if score >= 4 else discord.Color.blue()
        )

        report_text = (
            f"**Reason**\nAI content check performed by {message.author.mention}\n\n"
            f"**Additional Info**\n"
            f"Checked Message Id: `{message.id}`\n"
            f"Checked Message Content: {message.content[:300]}\n"
            f"**AI Result:**\n"
            f"1. **Severity Score:** `{score}`\n"
            f"2. **Key Concerns:** {result.get('key_concerns', 'N/A')}\n"
            f"3. **Pattern Analysis:** {result.get('pattern_analysis', 'N/A')}\n"
            f"4. **Reasoning:** {result.get('reasoning', 'N/A')}\n"
            f"**Is Offensive:** `{is_offensive}`\n"
            f"**Model Used:** `{self.model_name}` (`{tokens}` tokens)"
        )

        embed = discord.Embed(
            title="Action Log: AI Content Check",
            description=report_text[:4000],
            color=color,
            timestamp=datetime.now(timezone.utc)
        )
        embed.add_field(name="Actor", value=message.author.mention, inline=True)
        embed.add_field(name="Channel", value=message.channel.mention, inline=True)
        try:
            await ch.send(embed=embed)
        except discord.HTTPException:
            pass

    async def _evaluate_message_risk(self, message: discord.Message) -> None:
        if not message.guild or message.author.bot or not self.api_key:
            return
        if len(message.content.strip()) < 2:
            return

        cd_key = f"butai:ai_check:cd:{message.guild.id}:{message.author.id}"
        if not await self._acquire_cooldown(cd_key, 15):
            return

        res = await self._analyze_text(message.content)
        if res:
            result_dict, tokens = res
            await self._post_ai_report(message, result_dict, tokens)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        """當成員發送新訊息時觸發 AI 合規審查"""
        await self._evaluate_message_risk(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        """復刻截圖機制：當成員編輯已發送訊息時觸發 AI 合規複檢"""
        if before.content == after.content:
            return
        await self._evaluate_message_risk(after)


    @app_commands.command(name="ai_check", description="手動對指定文字執行 AI 合規風險評估")
    @require_rbac("ai_check")
    async def manual_ai_check(self, interaction: discord.Interaction, content: str):
        if not self.api_key:
            return await SafeResponse.send(interaction, "⚠️ 系統尚未配置 `AI_API_KEY`，無法執行 AI 審查。", ephemeral=True)

        await interaction.response.defer()
        res = await self._analyze_text(content)
        if not res:
            return await SafeResponse.send(interaction, "❌ AI 審查服務暫時無回應，請稍後再試。", ephemeral=True)

        result_dict, tokens = res
        summary = (
            f"🤖 **AI 內容合規評估結果**（模型：`{self.model_name}` | `{tokens}` tokens）\n"
            f"• **嚴重度評分 (Severity Score)**：`{result_dict.get('severity_score', 0)} / 10`\n"
            f"• **是否違規 (Is Offensive)**：`{result_dict.get('is_offensive', False)}`\n"
            f"• **關鍵風險點**：{result_dict.get('key_concerns', 'N/A')}\n"
            f"• **推理依據**：{result_dict.get('reasoning', 'N/A')}"
        )
        await SafeResponse.send(interaction, summary, ephemeral=True)

async def setup(bot: commands.Bot):
    await bot.add_cog(AIModeratorCog(bot))

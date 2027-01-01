import os
import asyncio
from datetime import datetime, timezone, timedelta
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import require_rbac, get_execution_authority_label
from core.response import SafeResponse

class BatchGovernanceCog(commands.Cog):
    """大規模成員批量治理排程與論壇精選輪播控制"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.roles_log_id = self._parse_id("LOG_ROLES_ID")
        self.thread_log_id = self._parse_id("LOG_THREAD_ID")

    @staticmethod
    def _parse_id(key: str) -> int | None:
        val = os.getenv(key, "").strip()
        return int(val) if val.isdigit() else None

    async def _post_log(self, channel_id: int | None, description: str) -> None:
        if not channel_id:
            return
        ch = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
        if ch:
            embed = discord.Embed(
                title="Success",
                description=description,
                color=discord.Color.green(),
                timestamp=datetime.now(timezone.utc)
            )
            try:
                await ch.send(embed=embed)
            except discord.HTTPException:
                pass

    batch_group = app_commands.Group(name="batch", description="大規模成員批量身分治理指令")

    @batch_group.command(name="convert_roles", description="分批執行全服成員身分組轉換（內建寬限期豁免與防限流節流）")
    @app_commands.describe(
        source_role="篩選具備此來源身分組的成員（留空則掃描全伺服器）",
        add_role="要賦予的新身分組",
        remove_role="要移除的舊身分組（選填）",
        grace_period_days="豁免天數：加入未滿此天數的新成員將自動跳過（預設 7 天）"
    )
    @require_rbac("batch convert_roles")
    async def batch_convert_roles(
        self,
        interaction: discord.Interaction,
        add_role: discord.Role,
        source_role: discord.Role | None = None,
        remove_role: discord.Role | None = None,
        grace_period_days: app_commands.Range[int, 0, 365] = 7
    ):
        guild = interaction.guild
        if not guild.chunked:
            await guild.chunk(cache=True)

        targets = [
            m for m in guild.members
            if not m.bot and (source_role is None or source_role in m.roles)
        ]
        total = len(targets)
        await SafeResponse.send(
            interaction,
            f"⚙️ 已啟動大規模成員身分轉換排程，共篩選出 **`{total}`** 名目標成員，進度將同步回報至身分日誌。",
            ephemeral=False
        )

        auth_label = await get_execution_authority_label(interaction, "batch convert_roles")
        audit_reason = f"Batch governance by {interaction.user.id} | Role: {auth_label}"[:450]
        now = datetime.now(timezone.utc)
        grace_cutoff = now - timedelta(days=grace_period_days)
        processed = 0
        skipped_grace = 0
        failed = 0
        recent_batch: list[str] = []

        for member in targets:
            # 寬限期豁免檢查（復刻截圖 Skipped (grace period) 邏輯）
            if member.joined_at and member.joined_at > grace_cutoff:
                skipped_grace += 1
                processed += 1
                continue

            new_roles = list(member.roles)
            changed = False
            if add_role not in new_roles:
                new_roles.append(add_role)
                changed = True
            if remove_role and remove_role in new_roles:
                new_roles.remove(remove_role)
                changed = True

            if changed:
                try:
                    await member.edit(roles=new_roles, reason=audit_reason)
                    recent_batch.append(member.mention)
                    await asyncio.sleep(0.65)  # 嚴格節流防範 429 Rate Limit
                except (discord.Forbidden, discord.HTTPException):
                    failed += 1

            processed += 1
            if processed % 25 == 0 or processed == total:
                summary = (
                    f"Batch progress:\n"
                    f"• Processed: **{processed}/{total}** members\n"
                    f"• Skipped (grace period): **{skipped_grace}**\n"
                    f"• Failed (missing permissions): **{failed}**\n"
                    f"• Recent conversions: {', '.join(recent_batch[-8:]) if recent_batch else 'None'}"
                )
                await self._post_log(self.roles_log_id, summary)
                recent_batch.clear()

    featured_group = app_commands.Group(name="featured", description="論壇精華貼文輪播排除管理")

    @featured_group.command(name="exclude", description="將指定討論串排除於首頁精選輪播之外")
    @require_rbac("featured exclude")
    async def featured_exclude(self, interaction: discord.Interaction, thread: discord.Thread, reason: str = "Manual exclusion"):
        async with self.bot.db.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO featured_exclusions (guild_id, thread_id, excluded_by, reason)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (guild_id, thread_id) DO UPDATE SET excluded_by = $3, reason = $4, created_at = NOW()
                """,
                interaction.guild.id, thread.id, interaction.user.id, reason
            )
        msg = f"Post **{thread.name}** (`{thread.id}`) has been excluded from featured rotation."
        await self._post_log(self.thread_log_id, msg)
        await SafeResponse.send(interaction, f"✅ {msg}", ephemeral=False)

    @featured_group.command(name="include", description="將討論串移出排除名單，恢復精選輪播資格")
    @require_rbac("featured include")
    async def featured_include(self, interaction: discord.Interaction, thread: discord.Thread):
        async with self.bot.db.acquire() as conn:
            await conn.execute(
                "DELETE FROM featured_exclusions WHERE guild_id = $1 AND thread_id = $2",
                interaction.guild.id, thread.id
            )
        msg = f"Post **{thread.name}** (`{thread.id}`) has been removed from exclusion list."
        await self._post_log(self.thread_log_id, msg)
        await SafeResponse.send(interaction, f"✅ {msg}", ephemeral=False)

async def setup(bot: commands.Bot):
    await bot.add_cog(BatchGovernanceCog(bot))

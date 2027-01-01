import asyncio
from datetime import datetime, timezone, timedelta
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import require_rbac
from core.response import SafeResponse
from services.snowflake_math import (
    date_str_to_snowflake_range,
    calculate_interpolated_snowflake,
    timestamp_ms_to_snowflake,
)

class PurgeControlView(discord.ui.View):
    """批次清理任務即時中斷控制面板"""
    def __init__(self, operator_id: int):
        super().__init__(timeout=None)
        self.operator_id = operator_id
        self.cancelled = False

    @discord.ui.button(label="🛑 中斷清理任務", style=discord.ButtonStyle.danger)
    async def stop_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.operator_id:
            return await SafeResponse.send(interaction, "⛔ 僅限任務發起人可中斷此清理排程。", ephemeral=True)
        self.cancelled = True
        button.disabled = True
        button.label = "⏳ 正在安全停止..."
        await interaction.response.edit_message(view=self)

class ToolsCog(commands.Cog):
    """高效能管理工具：Snowflake 時間軸跳轉與零記憶體堆積歷史清理"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="back_to_top", description="快速定位至頻道或討論串的歷史進度跳轉連結")
    @app_commands.describe(progress="歷史時間軸進度百分比 (1-100)", channel="目標文字頻道或討論串 (預設為當前頻道)")
    async def back_to_top(
        self,
        interaction: discord.Interaction,
        progress: app_commands.Range[int, 1, 100] = 1,
        channel: discord.TextChannel | discord.Thread | None = None
    ):
        target_ch = channel or interaction.channel
        if not isinstance(target_ch, (discord.TextChannel, discord.Thread)):
            return await SafeResponse.send(interaction, "❌ 不支援此類型的頻道。", ephemeral=True)

        await interaction.response.defer()
        start_id = target_ch.id
        end_id = target_ch.last_message_id or int(datetime.now(timezone.utc).timestamp() * 1000 - 1420070400000) << 22
        target_snowflake = calculate_interpolated_snowflake(start_id, end_id, progress)

        jump_msg_id = target_snowflake
        async for msg in target_ch.history(limit=1, after=discord.Object(id=target_snowflake), oldest_first=True):
            jump_msg_id = msg.id
            break

        base_url = "https://discord.com" + "/channels/"
        jump_url = f"{base_url}{interaction.guild.id}/{target_ch.id}/{jump_msg_id}"
        await SafeResponse.send(
            interaction,
            f"🧭 **{target_ch.mention}** 時間軸 **`{progress}%`** 定位完成：\n👉 [點擊跳轉至該時期歷史訊息]({jump_url})",
            ephemeral=True
        )

    @app_commands.command(name="purge", description="批次清理指定使用者（含已退群 ID）在日期區間內的歷史發言")
    @app_commands.describe(
        user_id="目標成員的純數字 Snowflake User ID",
        start_date="起始日期 (格式: YYYY-MM-DD)",
        end_date="結束日期 (格式: YYYY-MM-DD)",
        channel="指定單一頻道清理（留空則掃描全伺服器文字頻道）"
    )
    @require_rbac("purge")
    async def purge_messages(
        self,
        interaction: discord.Interaction,
        user_id: str,
        start_date: str,
        end_date: str,
        channel: discord.TextChannel | None = None
    ):
        if not user_id.strip().isdigit():
            return await SafeResponse.send(interaction, "❌ `user_id` 必須為純數字 Snowflake ID。", ephemeral=True)

        target_uid = int(user_id.strip())
        try:
            start_sf, end_sf = date_str_to_snowflake_range(start_date.strip(), end_date.strip())
        except ValueError as e:
            return await SafeResponse.send(interaction, f"❌ 日期格式錯誤（請使用 YYYY-MM-DD）：{e}", ephemeral=True)

        # 頻道生命週期剪枝：排除建立時間晚於結束日期或最後發言早於起始日期的頻道
        raw_channels = [channel] if channel else list(interaction.guild.text_channels)
        target_channels = [
            ch for ch in raw_channels
            if ch.id <= end_sf and (ch.last_message_id is None or ch.last_message_id >= start_sf)
        ]

        view = PurgeControlView(interaction.user.id)
        embed = discord.Embed(
            title="🧹 批次歷史發言清理任務執行中",
            description=f"目標 ID：`{target_uid}` | 區間：`{start_date}` 至 `{end_date}`\n已剪枝篩選出 `{len(target_channels)}` 個有效頻道。",
            color=discord.Color.orange()
        )
        embed.add_field(name="已清理訊息數", value="0", inline=True)
        embed.add_field(name="進度狀態", value="掃描中...", inline=True)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

        deleted_count = 0
        bulk_cutoff = datetime.now(timezone.utc) - timedelta(days=13, hours=23)

        for idx, ch in enumerate(target_channels, start=1):
            if view.cancelled:
                break

            bulk_buffer: list[discord.Message] = []
            # 串流分批拉取（Async Generator），用完即丟不留記憶體快取
            try:
                async for msg in ch.history(
                    limit=None,
                    after=discord.Object(id=start_sf),
                    before=discord.Object(id=end_sf),
                    oldest_first=True
                ):
                    if view.cancelled:
                        break
                    if msg.author.id != target_uid:
                        continue

                    if msg.created_at > bulk_cutoff:
                        bulk_buffer.append(msg)
                        if len(bulk_buffer) >= 100:
                            await ch.delete_messages(bulk_buffer)
                            deleted_count += len(bulk_buffer)
                            bulk_buffer.clear()
                            await asyncio.sleep(1.1)
                    else:
                        await msg.delete()
                        deleted_count += 1
                        await asyncio.sleep(0.85)

                if bulk_buffer and not view.cancelled:
                    await ch.delete_messages(bulk_buffer)
                    deleted_count += len(bulk_buffer)
                    bulk_buffer.clear()
            except discord.Forbidden:
                continue

            embed.set_field_at(0, name="已清理訊息數", value=str(deleted_count), inline=True)
            embed.set_field_at(1, name="進度狀態", value=f"已完成 {idx}/{len(target_channels)} 頻道", inline=True)
            try:
                await interaction.edit_original_response(embed=embed, view=view)
            except discord.HTTPException:
                pass

        for item in view.children:
            item.disabled = True
        embed.color = discord.Color.red() if view.cancelled else discord.Color.green()
        embed.title = "🛑 清理任務已手動中斷" if view.cancelled else "✅ 批次歷史發言清理完成"
        embed.set_field_at(0, name="總計清理訊息數", value=str(deleted_count), inline=True)
        embed.set_field_at(1, name="最終狀態", value="已安全退出" if view.cancelled else "全部完成", inline=True)
        await interaction.edit_original_response(embed=embed, view=view)

async def setup(bot: commands.Bot):
    await bot.add_cog(ToolsCog(bot))

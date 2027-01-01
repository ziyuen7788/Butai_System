import os
from datetime import datetime, timezone
from dotenv import load_dotenv
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import is_core_admin, require_core_admin
from core.response import SafeResponse
from core.log_hub import LogHub


def _has_channel_manage_messages(
    member: discord.Member, channel: discord.abc.GuildChannel | discord.Thread
) -> tuple[bool, str]:
    """檢查成員在當前頻道（含頻道進階權限 Overwrites）是否擁有「管理訊息」權限"""
    if is_core_admin(member):
        return True, "👑 Core Administrator DC"

    perms = channel.permissions_for(member)
    if perms.manage_messages:
        granted_roles = []
        target_ch = channel.parent if isinstance(channel, discord.Thread) and channel.parent else channel
        if hasattr(target_ch, "overwrites"):
            for target, overwrite in target_ch.overwrites.items():
                if isinstance(target, discord.Role) and target in member.roles and overwrite.manage_messages is True:
                    granted_roles.append(f"@{target.name} (頻道進階權限)")
        if not granted_roles:
            for r in member.roles:
                if not r.is_default() and r.permissions.manage_messages:
                    granted_roles.append(f"@{r.name} (伺服器全域管理訊息)")
        label = ", ".join(granted_roles) if granted_roles else "頻道管理訊息權限"
        return True, label

    return False, ""


class MessageDeleteSelect(discord.ui.Select):
    def __init__(self, messages: list[discord.Message]):
        options = []
        for m in messages[:25]:
            author_name = m.author.display_name if m.author else "Unknown"
            preview = (m.content or "[圖片 / Embed 卡片]").replace("\n", " ")[:55]
            options.append(
                discord.SelectOption(
                    label=f"{author_name}: {preview}"[:100],
                    value=str(m.id),
                    description=f"ID: {m.id}",
                )
            )
        super().__init__(
            placeholder="請勾選要刪除的訊息（可複選多則，選完後需點擊確認刪除）...",
            min_values=1,
            max_values=len(options),
            options=options,
        )

    async def callback(self, interaction: discord.Interaction):
        view: MessageDeleteView = self.view
        if interaction.user.id != view.operator_id and not is_core_admin(interaction.user):
            return await SafeResponse.send(
                interaction,
                f"⛔ 僅限發起操作者（<@{view.operator_id}>）或 Core Admin 可操作此選單。",
                ephemeral=True,
            )

        view.selected_ids = list(self.values)
        preview_lines = []
        for mid in view.selected_ids:
            m = view.msg_map.get(mid)
            if m:
                snip = (m.content or "[[圖片 / Embed 卡片]]").replace("\n", " ")[:40]
                author_str = m.author.mention if m.author else "Unknown"
                preview_lines.append(f"• `{mid}` ({author_str})：{snip}")

        view.confirm_btn.disabled = False
        content = (
            f"⚠️ **已選中 `{len(view.selected_ids)}` 則訊息（尚未執行刪除）**：\n"
            + "\n".join(preview_lines)
            + f"\n\n👤 **操作者**：{interaction.user.mention} (`{interaction.user.id}`) ｜ 🛡️ **憑藉權限**：`{view.auth_source}`\n"
            + f"📝 **刪除原因**：`{view.reason}`\n"
            + "👇 請核對上方清單無誤後，點擊 **[✅ 確認執行刪除]** 或 **[❌ 取消操作]**："
        )
        await interaction.response.edit_message(content=content, embed=None, view=view)


class MessageDeleteView(discord.ui.View):
    def __init__(
        self,
        operator_id: int,
        messages: list[discord.Message],
        auth_source: str,
        reason: str,
        extra_channel_id: int | None,
    ):
        super().__init__(timeout=180)
        self.operator_id = operator_id
        self.msg_map = {str(m.id): m for m in messages}
        self.auth_source = auth_source
        self.reason = reason
        self.extra_channel_id = extra_channel_id
        self.selected_ids: list[str] = []
        self.add_item(MessageDeleteSelect(messages))

    @discord.ui.button(label="✅ 確認執行刪除", style=discord.ButtonStyle.danger, disabled=True, row=1)
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.operator_id and not is_core_admin(interaction.user):
            return await SafeResponse.send(
                interaction,
                f"⛔ 僅限發起操作者（<@{self.operator_id}>）或 Core Admin 可確認刪除。",
                ephemeral=True,
            )
        if not self.selected_ids:
            return await SafeResponse.send(interaction, "⚠️ 請先在上方選單勾選要刪除的訊息。", ephemeral=True)

        await interaction.response.defer()
        cog: ChannelModCog | None = interaction.client.get_cog("ChannelModCog")
        deleted_count = 0
        sent_targets: list[int] = []

        for mid in self.selected_ids:
            target_msg = self.msg_map.get(mid)
            if not target_msg:
                continue
            try:
                if hasattr(interaction.client, "ignored_delete_ids"):
                    interaction.client.ignored_delete_ids.add(target_msg.id)
                await target_msg.delete()
                deleted_count += 1
                if cog:
                    sent_targets = await cog._dispatch_deletion_logs(
                        interaction=interaction,
                        target_msg=target_msg,
                        auth_source=self.auth_source,
                        reason=self.reason,
                        extra_channel_id=self.extra_channel_id,
                    )
            except (discord.NotFound, discord.Forbidden):
                continue

        for item in self.children:
            item.disabled = True

        targets_str = "、".join(f"<#{cid}>" for cid in sent_targets) if sent_targets else "未設定執行日誌頻道"
        await interaction.message.edit(
            content=(
                f"✅ 已確認刪除 **`{deleted_count}`** 則訊息！\n"
                f"• 👤 **操作者**：{interaction.user.mention} (`{interaction.user.id}`) ｜ 🛡️ **憑藉權限**：`{self.auth_source}`\n"
                f"• 📝 **刪除原因**：`{self.reason}`（執法紀錄已發送至：{targets_str}）"
            ),
            view=self,
        )

    @discord.ui.button(label="❌ 取消操作", style=discord.ButtonStyle.secondary, row=1)
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.operator_id and not is_core_admin(interaction.user):
            return await SafeResponse.send(
                interaction,
                f"⛔ 僅限發起操作者（<@{self.operator_id}>）或 Core Admin 可取消操作。",
                ephemeral=True,
            )
        await interaction.response.edit_message(
            content=f"❎ **[已取消]** 操作者 {interaction.user.mention} (`{interaction.user.id}`) 已取消本次刪訊操作。",
            view=None,
        )


class ChannelModCog(commands.Cog):
    """頻道進階權限聯動訊息管理（原版大舞台執法紀錄三欄排版＋專責發送至 LOG_EXECUTION_ID 執行日誌）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        if not hasattr(self.bot, "ignored_delete_ids"):
            self.bot.ignored_delete_ids = set()

    async def cog_load(self) -> None:
        load_dotenv(override=True)
        if self.bot.db:
            with open("schemas/20_channel_mod_configs.sql", "r", encoding="utf-8") as f:
                await self.bot.db.execute(f.read())

    async def _get_extra_backup_channel(self, guild_id: int) -> int | None:
        if not self.bot.db:
            return None
        return await self.bot.db.fetchval(
            "SELECT backup_channel_id FROM channel_mod_configs WHERE guild_id = $1", guild_id
        )

    @staticmethod
    def _get_default_exec_channel_id() -> int | None:
        load_dotenv(override=True)
        val = os.getenv("LOG_EXECUTION_ID", "").strip()
        return int(val) if val.isdigit() else None

    async def _dispatch_deletion_logs(
        self,
        interaction: discord.Interaction,
        target_msg: discord.Message,
        auth_source: str,
        reason: str,
        extra_channel_id: int | None,
    ) -> list[int]:
        """
        依照原版大舞台「【執法紀錄】」三欄式標準排版，完整保留所有細節，
        專責發送至：1. .env 基準默認執行日誌頻道 (LOG_EXECUTION_ID)  2. 額外設定的頻道（若有）
        """
        now_utc = datetime.now(timezone.utc)
        default_exec_cid = self._get_default_exec_channel_id()

        target_cids: list[int] = []
        audit_cid = self._get_env_channel_id("LOG_AUDIT_ID")
        for cid in (default_exec_cid, extra_channel_id, audit_cid):
            if cid and cid not in target_cids:
                target_cids.append(cid)

        author_val = f"{target_msg.author.mention}\n`{target_msg.author.id}`" if target_msg.author else "Unknown"
        executor_val = f"{interaction.user.mention} (`{interaction.user.id}`)\n🛡️ `{auth_source}`"
        channel_val = f"{interaction.channel.mention}"

        msg_id_val = f"`{target_msg.id}`"
        time_val = discord.utils.format_dt(now_utc, "R")
        dest_mentions = "、".join(f"<#{cid}>" for cid in target_cids) if target_cids else "無"

        source_links = [f"[來源訊息]({target_msg.jump_url})"]
        if target_msg.attachments:
            for idx, att in enumerate(target_msg.attachments, start=1):
                source_links.append(f"[附件{idx}：{att.filename}]({att.url})")

        embed = discord.Embed(
            title="【執法紀錄】單頻道訊息刪除生效",
            color=discord.Color.red(),
            timestamp=now_utc,
        )
        embed.add_field(name="原訊息作者", value=author_val, inline=True)
        embed.add_field(name="執行管理者", value=executor_val, inline=True)
        embed.add_field(name="頻道", value=channel_val, inline=True)

        embed.add_field(name="訊息 ID", value=msg_id_val, inline=True)
        embed.add_field(name="執行時間", value=time_val, inline=True)
        embed.add_field(name="紀錄頻道", value=dest_mentions, inline=True)

        embed.add_field(name="原因", value=reason, inline=False)
        embed.add_field(name="來源", value=" ｜ ".join(source_links), inline=False)
        embed.add_field(
            name="📄 被刪除訊息完整內容備份",
            value=(target_msg.content or "*[純圖片 / Embed 卡片訊息]*")[:1024],
            inline=False,
        )

        delivered_cids = await LogHub.send(
            bot=self.bot,
            guild=interaction.guild,
            embed=embed,
            category="execution",
            extra_channel_ids=[extra_channel_id],
        )
        return delivered_cids

    @app_commands.command(name="channel_mod_setup", description="設定或清除額外追加的刪訊紀錄頻道（選填，留空則僅發送至 .env 默認執行頻道）")
    @app_commands.describe(extra_channel="額外追加接收刪訊執法紀錄的頻道或討論串（選填，留空則清除額外頻道）")
    @require_core_admin()
    async def channel_mod_setup(
        self,
        interaction: discord.Interaction,
        extra_channel: discord.TextChannel | discord.Thread | None = None,
    ):
        await interaction.response.defer()
        await self.bot.db.execute(
            """
            INSERT INTO channel_mod_configs (guild_id, backup_channel_id, updated_by, updated_at)
            VALUES ($1, $2, $3, NOW())
            ON CONFLICT (guild_id) DO UPDATE SET backup_channel_id = $2, updated_by = $3, updated_at = NOW()
            """,
            interaction.guild.id,
            extra_channel.id if extra_channel else None,
            interaction.user.id,
        )
        default_exec = self._get_default_exec_channel_id()
        env_note = f"<#{default_exec}>" if default_exec else "`.env` (`LOG_EXECUTION_ID` 尚未填入)"
        if extra_channel:
            msg = (
                f"✅ 已設定額外追加的刪訊紀錄頻道：{extra_channel.mention}！\n"
                f"• 👤 設定操作者：{interaction.user.mention} (`{interaction.user.id}`) ｜ 🛡️ 憑藉權限：👑 Core Administrator DC\n"
                f"• 📡 目前發送清單：基準默認執行頻道（{env_note}）＋ 額外頻道（{extra_channel.mention}）"
            )
        else:
            msg = (
                f"✅ 已清除額外頻道設定！\n"
                f"• 👤 設定操作者：{interaction.user.mention} (`{interaction.user.id}`) ｜ 🛡️ 憑藉權限：👑 Core Administrator DC\n"
                f"• 📡 目前發送清單：僅發送至基準默認執行頻道（{env_note}）"
            )
        await SafeResponse.send(interaction, msg, ephemeral=False)

    @app_commands.command(name="channel_select_delete", description="公開列出最近 25 則訊息供下拉勾選刪除（必填原因＋二次確認防誤刪＋發送至執行日誌）")
    @app_commands.describe(
        reason="【必填】刪除原因（將寫入公開通知與執行日誌頻道）",
        extra_channel="單次額外追加發送執法紀錄的頻道（選填，留空則依系統設定發送）",
    )
    async def channel_select_delete(
        self,
        interaction: discord.Interaction,
        reason: str,
        extra_channel: discord.TextChannel | discord.Thread | None = None,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await SafeResponse.send(interaction, "❌ 此指令僅限於伺服器頻道內使用。", ephemeral=True)

        allowed, auth_source = _has_channel_manage_messages(interaction.user, interaction.channel)
        if not allowed:
            return await SafeResponse.send(
                interaction,
                "⛔ **權限不足**：你目前持有的身分組在此頻道的「進階權限」中未獲准 **管理訊息 (Manage Messages)**。",
                ephemeral=True,
            )

        await interaction.response.defer(ephemeral=False)
        extra_id = extra_channel.id if extra_channel else await self._get_extra_backup_channel(interaction.guild.id)
        recent_msgs = [m async for m in interaction.channel.history(limit=25)]
        if not recent_msgs:
            return await SafeResponse.send(interaction, "📭 目前頻道沒有可刪除的近期訊息。", ephemeral=False)

        view = MessageDeleteView(
            operator_id=interaction.user.id,
            messages=recent_msgs,
            auth_source=auth_source,
            reason=reason.strip(),
            extra_channel_id=extra_id,
        )
        await interaction.followup.send(
            content=(
                f"🗑️ **頻道訊息清理面板（公開監督模式）**\n"
                f"• 👤 **操作者**：{interaction.user.mention} (`{interaction.user.id}`) ｜ 🛡️ **憑藉權限**：`{auth_source}`\n"
                f"• 📝 **刪除原因**：{reason.strip()}\n"
                "👇 請在下方選單勾選要刪除的訊息，核對預覽後再點擊確認按鈕："
            ),
            view=view,
            ephemeral=False,
        )

    @app_commands.command(name="channel_delete_msg", description="刪除指定訊息（輸入訊息 ID 或連結；強制填寫原因）")
    @app_commands.describe(
        reason="【必填】刪除原因（將寫入公開通知與執行日誌頻道）",
        message_id="要刪除的訊息 ID 或連結（可右鍵訊息「複製訊息連結」或「複製訊息 ID」貼上）",
        extra_channel="單次額外追加發送執法紀錄的頻道（選填，留空則依系統設定發送）",
    )
    async def channel_delete_msg(
        self,
        interaction: discord.Interaction,
        reason: str,
        message_id: str,
        extra_channel: discord.TextChannel | discord.Thread | None = None,
    ):
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return await SafeResponse.send(interaction, "❌ 此指令僅限於伺服器頻道內使用。", ephemeral=True)

        allowed, auth_source = _has_channel_manage_messages(interaction.user, interaction.channel)
        if not allowed:
            return await SafeResponse.send(
                interaction,
                "⛔ **權限不足**：你目前持有的身分組在此頻道的「進階權限」中未獲准 **管理訊息 (Manage Messages)**。",
                ephemeral=True,
            )

        clean_id = message_id.strip().split("/")[-1]
        if not clean_id.isdigit():
            return await SafeResponse.send(
                interaction, "❌ 請輸入有效的純數字訊息 ID 或訊息連結。", ephemeral=True
            )
        target_id = int(clean_id)

        await interaction.response.defer(ephemeral=False)
        extra_id = extra_channel.id if extra_channel else await self._get_extra_backup_channel(interaction.guild.id)
        try:
            target_msg = await interaction.channel.fetch_message(target_id)
            self.bot.ignored_delete_ids.add(target_msg.id)
            await target_msg.delete()
        except discord.NotFound:
            return await SafeResponse.send(
                interaction, "⚠️ 在當前頻道找不到該則訊息（可能已被刪除或不在本頻道）。", ephemeral=False
            )
        except discord.Forbidden:
            return await SafeResponse.send(
                interaction, "❌ 機器人本身在此頻道缺少 `Manage Messages` 權限。", ephemeral=False
            )

        delivered_cids = await self._dispatch_deletion_logs(
            interaction=interaction,
            target_msg=target_msg,
            auth_source=auth_source,
            reason=reason.strip(),
            extra_channel_id=extra_id,
        )
        targets_str = "、".join(f"<#{cid}>" for cid in delivered_cids) if delivered_cids else "未設定執行日誌頻道"
        await SafeResponse.send(
            interaction,
            (
                f"✅ 已成功刪除訊息 `{target_id}`！\n"
                f"• 👤 **操作者**：{interaction.user.mention} (`{interaction.user.id}`) ｜ 🛡️ **憑藉權限**：`{auth_source}`\n"
                f"• 📝 **刪除原因**：{reason.strip()}（執法紀錄已發送至：{targets_str}）"
            ),
            ephemeral=False,
        )

async def setup(bot: commands.Bot):
    await bot.add_cog(ChannelModCog(bot))

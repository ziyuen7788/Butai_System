import os
import sys
import glob
import importlib
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import require_core_admin, is_core_admin, get_execution_authority_label
from core.response import SafeResponse
from core.rbac_audit import record_rbac_audit
from core.rbac_migrations import migrate_legacy_rbac_keys

class RBACApprovalView(discord.ui.View):
    """持久化 Core Admin 核定按鈕卡片：機器人重啟後依然有效"""
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="核定生效 (Core Admin)",
        style=discord.ButtonStyle.success,
        custom_id="butai:rbac:approve"
    )
    async def approve_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not is_core_admin(interaction.user):
            return await SafeResponse.send(
                interaction, "⛔ 權限不足：僅限 Core Administrator DC 在客戶端內點擊核定。", ephemeral=True
            )

        await interaction.response.defer()

        embed = interaction.message.embeds[0]
        footer_text = embed.footer.text or ""
        parts = footer_text.split("|")
        if len(parts) != 3:
            return await SafeResponse.send(interaction, "⚠️ 無法解析提案資料格式。", ephemeral=False)

        guild_id, role_id, command_name = int(parts[0]), int(parts[1]), parts[2]
        bot = interaction.client

        async with bot.lock.acquire(f"rbac:approve:{guild_id}:{role_id}:{command_name}"):
            async with bot.db.acquire() as conn:
                async with conn.transaction():
                    updated = await conn.execute(
                        """
                        UPDATE rbac_permissions
                        SET status = 'ACTIVE', approved_by = $1, updated_at = NOW()
                        WHERE guild_id = $2 AND role_id = $3 AND command_name = $4 AND status = 'PENDING'
                        """,
                        interaction.user.id, guild_id, role_id, command_name
                    )
                    if updated == "UPDATE 0":
                        return await SafeResponse.send(interaction, "⚠️ 此提案已處理過或不存在。", ephemeral=False)

                    auth_label = await get_execution_authority_label(interaction, "rbac")
                    await record_rbac_audit(
                        conn,
                        guild_id=guild_id,
                        action="APPROVE",
                        role_id=role_id,
                        command_name=command_name,
                        operator_id=interaction.user.id,
                        authority_role=auth_label,
                    )

            if bot.redis:
                await bot.redis.delete(f"rbac:active:{guild_id}:{command_name}")

        embed.color = discord.Color.green()
        embed.add_field(name="核定狀態", value=f"✅ 已由 {interaction.user.mention} 核定生效", inline=False)
        for child in self.children:
            child.disabled = True
        await interaction.message.edit(embed=embed, view=self)

    @discord.ui.button(
        label="駁回提案",
        style=discord.ButtonStyle.danger,
        custom_id="butai:rbac:reject"
    )
    async def reject_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not is_core_admin(interaction.user):
            return await SafeResponse.send(
                interaction, "⛔ 權限不足：僅限 Core Administrator DC 執行駁回。", ephemeral=True
            )

        await interaction.response.defer()

        embed = interaction.message.embeds[0]
        parts = (embed.footer.text or "").split("|")
        if len(parts) == 3:
            guild_id, role_id, command_name = int(parts[0]), int(parts[1]), parts[2]
            bot = interaction.client
            async with bot.lock.acquire(f"rbac:reject:{guild_id}:{role_id}:{command_name}"):
                async with bot.db.acquire() as conn:
                    async with conn.transaction():
                        deleted = await conn.fetch(
                            "DELETE FROM rbac_permissions WHERE guild_id = $1 AND role_id = $2 AND command_name = $3 AND status = 'PENDING' RETURNING role_id, command_name",
                            guild_id, role_id, command_name
                        )
                        if deleted:
                            auth_label = await get_execution_authority_label(interaction, "rbac")
                            for row in deleted:
                                await record_rbac_audit(
                                    conn,
                                    guild_id=guild_id,
                                    action="REJECT",
                                    role_id=row["role_id"],
                                    command_name=row["command_name"],
                                    operator_id=interaction.user.id,
                                    authority_role=auth_label,
                                )

        embed.color = discord.Color.red()
        embed.add_field(name="核定狀態", value=f"❌ 已由 {interaction.user.mention} 駁回", inline=False)
        for child in self.children:
            child.disabled = True
        await interaction.message.edit(embed=embed, view=self)

class SystemAdminCog(commands.Cog):
    """系統微核心管理：外掛動態選單熱重載與動態 RBAC Core Admin 核定"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        if self.bot.db:
            for schema_path in (
                "schemas/12_rbac_audit_role.sql",
                "schemas/21_rbac_key_migrations.sql",
            ):
                with open(schema_path, "r", encoding="utf-8") as f:
                    await self.bot.db.execute(f.read())

            # 將舊版授權鍵展開為葉節點鍵；群組型舊鍵以遷移紀錄確保只執行一次。
            await migrate_legacy_rbac_keys(self.bot.db)

            if self.bot.redis:
                try:
                    keys = await self.bot.redis.keys("rbac:active:*")
                    if keys:
                        await self.bot.redis.delete(*keys)
                except Exception:
                    pass

        self.bot.add_view(RBACApprovalView())

    @staticmethod
    def _reload_services() -> list[str]:
        """強制刷新記憶體中所有 services.* 純邏輯子模組快取"""
        reloaded_svcs = []
        for mod_name, mod in list(sys.modules.items()):
            if mod_name.startswith("services.") and mod is not None:
                try:
                    importlib.reload(mod)
                    reloaded_svcs.append(mod_name)
                except ModuleNotFoundError:
                    sys.modules.pop(mod_name, None)
        return reloaded_svcs

    async def _log_plugin_failure(
        self, interaction: discord.Interaction, action_name: str, ext: str, err: Exception
    ) -> None:
        """當外掛熱重載或掛載失敗時，同步寫入審計日誌 (LOG_AUDIT_ID)"""
        audit_val = os.getenv("LOG_AUDIT_ID", "").strip()
        if not audit_val.isdigit():
            return
        cid = int(audit_val)
        ch = interaction.guild.get_channel_or_thread(cid) if interaction.guild else None
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(cid)
            except Exception:
                return
        if isinstance(ch, discord.Thread):
            try:
                await ch.join()
            except discord.HTTPException:
                pass
        embed = discord.Embed(
            title=f"🚨 外掛{action_name}失敗：`{ext}`",
            description=f"• **操作者**：{interaction.user.mention} (`{interaction.user.id}`)\n• **錯誤詳情**：\n```py\n{err}\n```",
            color=discord.Color.dark_red()
        )
        try:
            await ch.send(embed=embed)
        except discord.HTTPException:
            pass

    # ==========================================
    # 即時動態自動選單 (Autocomplete Providers)
    # ==========================================
    async def loaded_plugins_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """即時列出目前所有已掛載的外掛模組（供 reload / unload 點選）"""
        keyword = current.lower().strip()
        choices: list[app_commands.Choice[str]] = []
        for ext in sorted(self.bot.extensions.keys()):
            short_name = ext.replace("cogs.", "")
            if keyword in short_name.lower():
                label = f"🧩 {short_name}" + (" (核心管理)" if short_name == "system_admin" else "")
                choices.append(app_commands.Choice(name=label, value=short_name))
        return choices[:25]

    async def unloaded_plugins_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """即時掃描硬碟 cogs/ 目錄中尚未掛載的新外掛（供 load 點選）"""
        keyword = current.lower().strip()
        loaded_set = {ext.replace("cogs.", "") for ext in self.bot.extensions.keys()}
        choices: list[app_commands.Choice[str]] = []
        for path in sorted(glob.glob("cogs/*.py")):
            fname = os.path.basename(path)
            if fname.startswith("_"):
                continue
            mod_name = fname[:-3]
            if mod_name not in loaded_set and keyword in mod_name.lower():
                choices.append(app_commands.Choice(name=f"📦 {mod_name} (待掛載)", value=mod_name))
        return choices[:25]

    async def all_commands_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """即時掃描全系統所有葉節點斜線指令名稱（排除群組外殼，確保與守門鍵 100% 一致）"""
        keyword = current.lower().lstrip("/").strip()
        cmd_names: set[str] = set()

        def walk(items):
            for item in items:
                if isinstance(item, app_commands.Group):
                    walk(item.commands)
                elif isinstance(item, app_commands.Command):
                    cmd_names.add(item.qualified_name)

        walk(self.bot.tree.get_commands())
        choices = [
            app_commands.Choice(name=f"/{name}", value=name)
            for name in sorted(cmd_names)
            if keyword in name.lower()
        ]
        return choices[:25]

    # ==========================================
    # 指令群組 1：外掛模組熱插拔 (/plugin)
    # ==========================================
    plugin_group = app_commands.Group(name="plugin", description="外掛模組動態熱插拔管理 (Core Admin 專用)")

    @plugin_group.command(name="reload_all", description="一鍵不停機熱重載所有已掛載的功能外掛與底層邏輯")
    @require_core_admin()
    async def plugin_reload_all(self, interaction: discord.Interaction):
        await interaction.response.defer()
        self._reload_services()
        exts = [ext for ext in list(self.bot.extensions.keys()) if ext != "cogs.system_admin"]
        exts.append("cogs.system_admin")
        reloaded = []
        for ext in exts:
            try:
                await self.bot.reload_extension(ext)
                reloaded.append(ext.replace("cogs.", ""))
            except Exception as e:
                await self._log_plugin_failure(interaction, "全部熱重載", ext, e)
                return await SafeResponse.send(interaction, f"❌ 熱重載中斷於 `{ext}`：`{e}`", ephemeral=False)
        await self._sync_commands(interaction.guild)
        await SafeResponse.send(
            interaction,
            f"✅ 已一鍵熱重載全部 `{len(reloaded)}` 個外掛與底層邏輯：`{', '.join(reloaded)}`",
            ephemeral=False
        )

    @plugin_group.command(name="reload", description="不停機熱重載指定功能外掛（自動列出所有外掛選單）")
    @app_commands.describe(module_name="從選單點選要熱重載的外掛名稱")
    @app_commands.autocomplete(module_name=loaded_plugins_autocomplete)
    @require_core_admin()
    async def plugin_reload(self, interaction: discord.Interaction, module_name: str):
        await interaction.response.defer()
        ext = f"cogs.{module_name}" if not module_name.startswith("cogs.") else module_name
        try:
            self._reload_services()
            await self.bot.reload_extension(ext)
            await self._sync_commands(interaction.guild)
            await SafeResponse.send(interaction, f"✅ 外掛 `{ext}` 與底層邏輯已完成熱重載並同步指令。", ephemeral=False)
        except Exception as e:
            await self._log_plugin_failure(interaction, "熱重載", ext, e)
            await SafeResponse.send(interaction, f"❌ 熱重載失敗 `{ext}`：`{e}`", ephemeral=False)

    @plugin_group.command(name="load", description="動態掛載新外掛模組（自動掃描硬碟中尚未掛載的外掛）")
    @app_commands.describe(module_name="從選單點選要掛載的新外掛名稱")
    @app_commands.autocomplete(module_name=unloaded_plugins_autocomplete)
    @require_core_admin()
    async def plugin_load(self, interaction: discord.Interaction, module_name: str):
        await interaction.response.defer()
        ext = f"cogs.{module_name}" if not module_name.startswith("cogs.") else module_name
        try:
            self._reload_services()
            await self.bot.load_extension(ext)
            await self._sync_commands(interaction.guild)
            await SafeResponse.send(interaction, f"✅ 成功掛載新外掛 `{ext}`。", ephemeral=False)
        except Exception as e:
            await self._log_plugin_failure(interaction, "掛載", ext, e)
            await SafeResponse.send(interaction, f"❌ 掛載失敗 `{ext}`：`{e}`", ephemeral=False)

    @plugin_group.command(name="unload", description="動態卸載指定功能外掛（自動列出所有外掛選單）")
    @app_commands.describe(module_name="從選單點選要卸載的外掛名稱")
    @app_commands.autocomplete(module_name=loaded_plugins_autocomplete)
    @require_core_admin()
    async def plugin_unload(self, interaction: discord.Interaction, module_name: str):
        await interaction.response.defer()
        ext = f"cogs.{module_name}" if not module_name.startswith("cogs.") else module_name
        if ext == "cogs.system_admin":
            return await SafeResponse.send(interaction, "⛔ 安全保護：禁止卸載核心管理外掛 `system_admin`。", ephemeral=False)
        try:
            await self.bot.unload_extension(ext)
            await self._sync_commands(interaction.guild)
            await SafeResponse.send(interaction, f"✅ 已安全卸載外掛 `{ext}`。", ephemeral=False)
        except Exception as e:
            await SafeResponse.send(interaction, f"❌ 卸載失敗 `{ext}`：`{e}`", ephemeral=False)

    async def _sync_commands(self, guild: discord.Guild | None):
        test_guild_id = os.getenv("TEST_GUILD_ID")
        if test_guild_id and guild:
            self.bot.tree.copy_global_to(guild=guild)
            await self.bot.tree.sync(guild=guild)
        else:
            await self.bot.tree.sync()

    # ==========================================
    # 指令群組 2：動態指令授權與 Core Admin 核定 (/rbac)
    # ==========================================
    rbac_group = app_commands.Group(name="rbac", description="動態指令授權與核定管理")

    @rbac_group.command(name="propose", description="提案授權特定指令予指定身分組（自動列出所有指令選單）")
    @app_commands.describe(role="目標身分組", command_name="從選單點選要授權的指令名稱")
    @app_commands.autocomplete(command_name=all_commands_autocomplete)
    @require_core_admin()
    async def rbac_propose(self, interaction: discord.Interaction, role: discord.Role, command_name: str):
        await interaction.response.defer()
        clean_cmd = command_name.lstrip("/").strip()
        guild_id = interaction.guild.id

        async with self.bot.db.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """
                    INSERT INTO rbac_permissions (guild_id, role_id, command_name, status, proposed_by)
                    VALUES ($1, $2, $3, 'PENDING', $4)
                    ON CONFLICT (guild_id, role_id, command_name)
                    DO UPDATE SET status = 'PENDING', proposed_by = $4, approved_by = NULL, updated_at = NOW()
                    """,
                    guild_id, role.id, clean_cmd, interaction.user.id
                )
                auth_label = await get_execution_authority_label(interaction, "rbac")
                await record_rbac_audit(
                    conn,
                    guild_id=guild_id,
                    action="PROPOSE",
                    role_id=role.id,
                    command_name=clean_cmd,
                    operator_id=interaction.user.id,
                    authority_role=auth_label,
                )

        # B5：當既有 ACTIVE 權限被重新提案降級回 PENDING 時，立即清除 Redis 舊快取
        if getattr(self.bot, "redis", None):
            try:
                await self.bot.redis.delete(f"rbac:active:{guild_id}:{clean_cmd}")
            except Exception:
                pass

        embed = discord.Embed(
            title="⚖️ 動態指令權限授權提案",
            description="此變更尚未生效，須經由 **Core Administrator DC** 於客戶端點擊核定。",
            color=discord.Color.gold()
        )
        embed.add_field(name="目標身分組", value=role.mention, inline=True)
        embed.add_field(name="授權指令", value=f"`/{clean_cmd}`", inline=True)
        embed.add_field(name="提案人", value=interaction.user.mention, inline=False)
        embed.set_footer(text=f"{guild_id}|{role.id}|{clean_cmd}")

        await interaction.followup.send(embed=embed, view=RBACApprovalView())

    @rbac_group.command(name="inspect", description="檢視指定身分組的 Bot 動態授權指令與 Discord 原生權限")
    @require_core_admin()
    async def rbac_inspect(self, interaction: discord.Interaction, role: discord.Role):
        await interaction.response.defer()
        guild_id = interaction.guild.id
        rows = await self.bot.db.fetch(
            "SELECT command_name, status FROM rbac_permissions WHERE guild_id = $1 AND role_id = $2 ORDER BY command_name ASC",
            guild_id, role.id
        )
        active_cmds = [f"`/{r['command_name']}`" for r in rows if r["status"] == "ACTIVE"]
        pending_cmds = [f"`/{r['command_name']}`" for r in rows if r["status"] == "PENDING"]

        perm_names = {
            "administrator": "👑 管理員 (Administrator)",
            "manage_guild": "⚙️ 管理伺服器",
            "manage_roles": "🎭 管理身分組",
            "manage_channels": "📁 管理頻道",
            "kick_members": "👢 踢出成員",
            "ban_members": "🔨 封鎖成員",
            "moderate_members": "🔇 禁言成員 (Timeout)",
            "manage_messages": "🧹 管理訊息",
            "manage_threads": "🧵 管理討論串",
            "mention_everyone": "📢 提及 @everyone",
            "view_audit_log": "📜 檢視審計日誌",
            "mute_members": "🎙️ 語音強制靜音",
            "deafen_members": "🎧 語音強制拒聽",
            "move_members": "🔀 移動語音成員",
            "create_instant_invite": "🔗 建立邀請連結",
            "send_messages": "💬 發送訊息",
            "send_messages_in_threads": "💬 在討論串發送訊息",
            "embed_links": "🖼️ 嵌入連結",
            "attach_files": "📎 上傳檔案",
            "add_reactions": "👍 添加表情反應",
            "connect": "🔊 連接語音頻道",
            "speak": "🗣️ 語音說話",
        }
        native_perms = [
            label for attr, label in perm_names.items()
            if getattr(role.permissions, attr, False)
        ]

        embed = discord.Embed(
            title=f"🔍 身分組權限全面審查：{role.name}",
            description=f"身分組：{role.mention} | ID：`{role.id}` | 階層位置：`{role.position}` | 成員數：`{len(role.members)}`",
            color=role.color if role.color.value != 0 else discord.Color.blurple()
        )
        embed.add_field(
            name="✅ Bot 已核定生效指令 (ACTIVE)",
            value=", ".join(active_cmds) if active_cmds else "無",
            inline=False
        )
        if pending_cmds:
            embed.add_field(
                name="⏳ Bot 待核定提案指令 (PENDING)",
                value=", ".join(pending_cmds),
                inline=False
            )
        embed.add_field(
            name="🛡️ Discord 原生伺服器權限",
            value="\n".join(native_perms) if native_perms else "無特殊原生權限（僅基礎瀏覽）",
            inline=False
        )
        await SafeResponse.send(interaction, embed=embed, ephemeral=False)

    @rbac_group.command(name="revoke", description="立即撤銷指定身分組的指令執行權限（自動列出所有指令選單）")
    @app_commands.describe(role="目標身分組", command_name="從選單點選要撤銷的指令名稱")
    @app_commands.autocomplete(command_name=all_commands_autocomplete)
    @require_core_admin()
    async def rbac_revoke(self, interaction: discord.Interaction, role: discord.Role, command_name: str):
        await interaction.response.defer()
        clean_cmd = command_name.lstrip("/").strip()
        guild_id = interaction.guild.id

        async with self.bot.db.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    "DELETE FROM rbac_permissions WHERE guild_id = $1 AND role_id = $2 AND command_name = $3",
                    guild_id, role.id, clean_cmd
                )
                auth_label = await get_execution_authority_label(interaction, "rbac")
                await record_rbac_audit(
                    conn,
                    guild_id=guild_id,
                    action="REVOKE",
                    role_id=role.id,
                    command_name=clean_cmd,
                    operator_id=interaction.user.id,
                    authority_role=auth_label,
                )

        if self.bot.redis:
            await self.bot.redis.delete(f"rbac:active:{guild_id}:{clean_cmd}")

        await SafeResponse.send(
            interaction,
            f"🛑 已立即撤銷 {role.mention} 執行 `/{clean_cmd}` 的權限，並已清除快取與寫入審計日誌。",
            ephemeral=False
        )

async def setup(bot: commands.Bot):
    await bot.add_cog(SystemAdminCog(bot))

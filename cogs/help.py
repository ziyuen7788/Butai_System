import os
import inspect
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import get_command_rbac_key, is_core_admin

CATEGORY_MAP: dict[str, str] = {
    "cogs.system_admin": "⚙️ 系統核心與權限管理",
    "cogs.election": "🏛️ 選舉自動化系統",
    "cogs.onboarding": "👋 入群階梯審核系統",
    "cogs.ticket": "🎫 行政與申訴工單",
    "cogs.channel_mod": "🛡️ 頻道訊息管理",
    "cogs.sticky_roles": "🛡️ 成員與身分組治理",
    "cogs.batch_governance": "🛡️ 成員與身分組治理",
    "cogs.welcome": "🛡️ 成員與身分組治理",
    "cogs.economy": "💰 經濟與積分系統",
    "cogs.poll": "📊 投票與民意調查",
    "cogs.ai_moderator": "🤖 AI 內容審查",
    "cogs.config_viewer": "🧰 實用與查詢工具",
    "cogs.ping": "🧰 實用與查詢工具",
    "cogs.tools": "🧰 實用與查詢工具",
    "cogs.help": "🧰 實用與查詢工具",
}

CATEGORY_ORDER: list[str] = [
    "⚙️ 系統核心與權限管理",
    "🏛️ 選舉自動化系統",
    "👋 入群階梯審核系統",
    "🎫 行政與申訴工單",
    "🛡️ 頻道訊息管理",
    "🛡️ 成員與身分組治理",
    "💰 經濟與積分系統",
    "📊 投票與民意調查",
    "🤖 AI 內容審查",
    "🧰 實用與查詢工具",
    "📦 其他外掛模組",
]

NATIVE_PERM_LABELS: dict[str, str] = {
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
}

class DynamicHelpCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    def _collect_all_commands(self) -> list[tuple[str, app_commands.Command]]:
        results: list[tuple[str, app_commands.Command]] = []
        def walk(items):
            for item in items:
                if isinstance(item, app_commands.Group):
                    walk(item.commands)
                elif isinstance(item, app_commands.Command):
                    results.append((item.qualified_name, item))
        walk(self.bot.tree.get_commands())
        return sorted(results, key=lambda x: x[0])

    @staticmethod
    def _extract_permission_rule(cmd: app_commands.Command) -> tuple[str, str]:
        callback = cmd.callback
        if getattr(callback, "__butai_core_admin__", False):
            return "core_admin", ""
        rbac_key = get_command_rbac_key(cmd)
        if rbac_key:
            return "rbac", rbac_key
        try:
            src = inspect.getsource(callback)
            if "@require_core_admin" in src:
                return "core_admin", ""
            for line in src.splitlines():
                line = line.strip()
                if line.startswith("@require_rbac("):
                    key = line.split("(", 1)[1].split(")", 1)[0].strip().strip("\"'")
                    return "rbac", key
        except Exception:
            pass
        return "public", ""

    @staticmethod
    def _get_category_name(cmd: app_commands.Command) -> str:
        mod = getattr(cmd.callback, "__module__", "") or ""
        return CATEGORY_MAP.get(mod, "📦 其他外掛模組")

    @staticmethod
    def _summarize_native_perms(perms: discord.Permissions) -> str:
        granted = [label for attr, label in NATIVE_PERM_LABELS.items() if getattr(perms, attr, False)]
        return "、".join(granted) if granted else "無特殊伺服器原生管理權限"

    async def _send_grouped_embeds(
        self,
        interaction: discord.Interaction,
        target_name: str,
        base_title: str,
        color: discord.Color,
        grouped_items: dict[str, list[str]],
        empty_text: str,
        native_summary: str | None = None,
    ) -> None:
        total_count = sum(len(v) for v in grouped_items.values())
        if total_count == 0:
            embed = discord.Embed(
                title=f"{base_title}（共 0 項）",
                description=empty_text,
                color=color,
            )
            if native_summary:
                embed.add_field(name="🛡️ 伺服器原生權限並列摘要", value=native_summary, inline=False)
            embed.set_footer(text=f"審查對象：{target_name}｜操作者：{interaction.user.display_name}")
            await interaction.followup.send(embed=embed)
            return

        sections: list[str] = []
        for cat in CATEGORY_ORDER:
            items = grouped_items.get(cat, [])
            if items:
                sections.append(f"**{cat}**\n" + "\n".join(items))

        pages: list[str] = []
        current_chunk: list[str] = []
        current_len = 0
        for sec in sections:
            if current_len + len(sec) + 2 > 3600 and current_chunk:
                pages.append("\n\n".join(current_chunk))
                current_chunk = [sec]
                current_len = len(sec)
            else:
                current_chunk.append(sec)
                current_len += len(sec) + 2
        if current_chunk:
            pages.append("\n\n".join(current_chunk))


        total_pages = len(pages)
        for idx, content in enumerate(pages, start=1):
            page_suffix = f"｜第 {idx}/{total_pages} 頁" if total_pages > 1 else ""
            embed = discord.Embed(
                title=f"{base_title}（共 {total_count} 項{page_suffix}）",
                description=content,
                color=color,
            )
            if native_summary and idx == total_pages:
                embed.add_field(name="🛡️ 伺服器原生權限並列摘要", value=native_summary, inline=False)
            embed.set_footer(text=f"審查對象：{target_name}｜操作者：{interaction.user.display_name}｜並列 RBAC 最低可行使身分組與原生權限")
            await interaction.followup.send(embed=embed)

    @app_commands.command(name="help", description="列出自己、指定成員或指定身分組的「RBAC 最低可行使身分組」與「伺服器原生權限」並列指令清單")
    @app_commands.describe(
        role="指定要審查權限的伺服器身分組（選填，優先於 member）",
        member="指定要查詢權限的伺服器成員（選填，留空則查詢你自己）"
    )
    async def dynamic_help(
        self,
        interaction: discord.Interaction,
        role: discord.Role | None = None,
        member: discord.Member | None = None
    ):
        await interaction.response.defer()
        guild = interaction.guild
        core_env = os.getenv("CORE_ADMIN_ROLE_ID", "").strip()
        core_rid = int(core_env) if core_env.isdigit() else None

        if role is not None:
            target_name = f"身分組 @{role.name}"
            has_native_admin = role.permissions.administrator
            is_core_role = bool(core_rid and role.id == core_rid)
            target_is_core = has_native_admin or is_core_role
            target_role_ids = {role.id}
            native_summary = self._summarize_native_perms(role.permissions)
        else:
            target_member = member or (interaction.user if isinstance(interaction.user, discord.Member) else None)
            target_name = f"成員 {target_member.display_name}" if target_member else interaction.user.display_name
            has_native_admin = bool(target_member and target_member.guild_permissions.administrator)
            is_core_role = bool(target_member and core_rid and any(r.id == core_rid for r in target_member.roles))
            target_is_core = has_native_admin or is_core_role
            target_role_ids = {r.id for r in target_member.roles if not r.is_default()} if target_member else set()
            native_summary = self._summarize_native_perms(target_member.guild_permissions) if target_member else "無"

        rbac_map: dict[str, set[int]] = {}
        if self.bot.db and guild:
            rows = await self.bot.db.fetch(
                "SELECT command_name, role_id FROM rbac_permissions WHERE guild_id = $1 AND status = 'ACTIVE'",
                guild.id,
            )
            for r in rows:
                cmd_key = r["command_name"].lstrip("/").strip()
                rbac_map.setdefault(cmd_key, set()).add(r["role_id"])

        allowed_grouped: dict[str, list[str]] = {cat: [] for cat in CATEGORY_ORDER}
        denied_grouped: dict[str, list[str]] = {cat: [] for cat in CATEGORY_ORDER}

        all_cmds = self._collect_all_commands()
        for qname, cmd in all_cmds:
            desc = cmd.description or "無描述"
            cat = self._get_category_name(cmd)
            rule_type, rbac_key = self._extract_permission_rule(cmd)
            root_cmd = qname.split()[0]
            roles_str = "尚未開放給一般身分組"
            matched_role_objs: list[discord.Role] = []

            if rule_type == "core_admin":
                can_use = target_is_core
                if can_use:
                    src_parts = []
                    if is_core_role and core_rid:
                        src_parts.append(f"RBAC 核心身分組 <@&{core_rid}>")
                    if has_native_admin:
                        src_parts.append("原生 Administrator 權限")
                    badge = f"👑 {' ＋ '.join(src_parts)}"
                else:
                    badge = "👑 僅限 Core Administrator DC（或原生 Administrator）"

            elif rule_type == "rbac":
                allowed_rids = (
                    rbac_map.get(qname, set())
                    | rbac_map.get(rbac_key, set())
                    | rbac_map.get(root_cmd, set())
                )
                matched_rids = target_role_ids & allowed_rids
                can_use = target_is_core or bool(matched_rids)

                if allowed_rids:
                    all_mentions = [
                        (guild.get_role(rid).mention if (guild and guild.get_role(rid)) else f"`Role:{rid}`")
                        for rid in allowed_rids
                    ]
                    roles_str = ", ".join(all_mentions)

                if can_use:
                    matched_role_objs = [
                        guild.get_role(rid) for rid in matched_rids
                        if guild and guild.get_role(rid) is not None
                    ]
                    matched_role_objs.sort(key=lambda r: r.position)

                    rbac_note = (
                        f"🛡️ RBAC 最低可行使身分組：{matched_role_objs[0].mention} (階層 `{matched_role_objs[0].position}`)"
                        if matched_role_objs
                        else f"🛡️ RBAC 授權：無直接授權（全服已授權：{roles_str}）"
                    )
                    native_notes = []
                    if is_core_role and core_rid:
                        native_notes.append(f"<@&{core_rid}>")
                    if has_native_admin:
                        native_notes.append("原生 Administrator")
                    native_note = f"｜👑 原生權限：{'、'.join(native_notes)}" if native_notes else "｜⚪ 原生權限：無豁免"
                    badge = f"{rbac_note}{native_note}"
                else:
                    badge = f"🔒 需具備 RBAC 身分組：{roles_str}（或原生 Administrator）"

            else:
                can_use = True
                badge = "🌐 全伺服器成員公開可用（無需 RBAC 或原生權限）"

            entry = f"• **`/{qname}`** — {desc}\n  └ {badge}"
            if can_use:
                allowed_grouped[cat].append(entry)
            else:
                denied_grouped[cat].append(entry)

        await self._send_grouped_embeds(
            interaction=interaction,
            target_name=target_name,
            base_title=f"✅ {target_name} 目前可以使用的指令",
            color=discord.Color.green(),
            grouped_items=allowed_grouped,
            empty_text=f"{target_name} 目前沒有任何可用的指令。",
            native_summary=native_summary,
        )
        await self._send_grouped_embeds(
            interaction=interaction,
            target_name=target_name,
            base_title=f"🔒 {target_name} 目前無權限使用的指令",
            color=discord.Color.red(),
            grouped_items=denied_grouped,
            empty_text=f"🎉 {target_name} 已擁有全系統所有指令的執行權限！",
        )

async def setup(bot: commands.Bot):
    await bot.add_cog(DynamicHelpCog(bot))

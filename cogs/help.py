import inspect
import discord
from discord import app_commands
from discord.ext import commands

from core.guards import is_core_admin

CATEGORY_MAP: dict[str, str] = {
    "cogs.system_admin": "⚙️ 系統核心與權限管理",
    "cogs.election": "🏛️ 選舉自動化系統",
    "cogs.ticket": "🎫 行政與申訴工單",
    "cogs.sticky_roles": "🛡️ 成員與身分組治理",
    "cogs.batch_governance": "🛡️ 成員與身分組治理",
    "cogs.welcome": "🛡️ 成員與身分組治理",
    "cogs.economy": "💰 經濟與積分系統",
    "cogs.poll": "📊 投票與民意調查",
    "cogs.ai_moderator": "🤖 AI 內容審查",
    "cogs.tools": "🧰 實用與查詢工具",
    "cogs.help": "🧰 實用與查詢工具",
}

CATEGORY_ORDER: list[str] = [
    "⚙️ 系統核心與權限管理",
    "🏛️ 選舉自動化系統",
    "🎫 行政與申訴工單",
    "🛡️ 成員與身分組治理",
    "💰 經濟與積分系統",
    "📊 投票與民意調查",
    "🤖 AI 內容審查",
    "🧰 實用與查詢工具",
    "📦 其他外掛模組",
]

class DynamicHelpCog(commands.Cog):
    """全系統動態指令分類與個人/指定成員權限對照引擎"""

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
        rbac_key = getattr(callback, "__butai_rbac_key__", None)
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

    async def _send_grouped_embeds(
        self,
        interaction: discord.Interaction,
        target_name: str,
        base_title: str,
        color: discord.Color,
        grouped_items: dict[str, list[str]],
        empty_text: str,
    ) -> None:
        total_count = sum(len(v) for v in grouped_items.values())
        if total_count == 0:
            embed = discord.Embed(
                title=f"{base_title}（共 0 項）",
                description=empty_text,
                color=color,
            )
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
            if current_len + len(sec) + 2 > 3800 and current_chunk:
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
            embed.set_footer(text=f"審查對象：{target_name}｜操作者：{interaction.user.display_name}｜即時核對 RBAC 資料庫")
            await interaction.followup.send(embed=embed)

    @app_commands.command(name="help", description="自動讀取全系統指令並依分類區隔自己或指定成員「可用」與「不可用」的指令")
    @app_commands.describe(member="指定要查詢權限的伺服器成員（選填，留空則查詢你自己）")
    async def dynamic_help(self, interaction: discord.Interaction, member: discord.Member | None = None):
        await interaction.response.defer()

        guild = interaction.guild
        target_member = member or (interaction.user if isinstance(interaction.user, discord.Member) else None)
        target_name = target_member.display_name if target_member else interaction.user.display_name
        target_is_core = bool(target_member and is_core_admin(target_member))
        target_role_ids = {r.id for r in target_member.roles if not r.is_default()} if target_member else set()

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

            if rule_type == "core_admin":
                can_use = target_is_core
                badge = "👑 憑藉 Core Admin 權限" if can_use else "👑 僅限 Core Administrator DC"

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
                else:
                    roles_str = "尚未開放給一般身分組"

                if can_use:
                    if matched_rids:
                        my_mentions = [
                            guild.get_role(rid).mention
                            for rid in matched_rids
                            if guild and guild.get_role(rid)
                        ]
                        badge = f"🛡️ 憑藉身分組：{', '.join(my_mentions)}"
                    else:
                        badge = f"👑 憑藉 Core Admin（已授權身分組：{roles_str}）"
                else:
                    badge = f"🔒 需具備身分組：{roles_str} 或 Core Admin"

            else:
                can_use = True
                badge = "🌐 全伺服器成員公開可用"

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

import json
import math
import hmac
import hashlib
import asyncio
import logging
from datetime import datetime, timedelta, timezone
import discord
from discord import app_commands
from discord.ext import commands, tasks

from core.guards import require_rbac, is_core_admin, get_or_fetch_member, get_execution_authority_label
from core.election_secret import get_election_hmac_secret
from core.response import SafeResponse
from core.log_hub import LogHub
from services.election_logic import (
    tally_election_votes,
    number_to_chinese_label,
    render_vote_progress_bar,
)

logger = logging.getLogger("ButaiDCBot.Election")

def _compute_voter_hash(election_id: int, voter_id: int) -> str:
    env_secret = get_election_hmac_secret()
    msg = f"election:{election_id}:voter:{voter_id}".encode("utf-8")
    return hmac.new(env_secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()

def _parse_role_ids(row, json_col: str, legacy_col: str) -> list[int]:
    raw = row.get(json_col)
    if isinstance(raw, str):
        ids = json.loads(raw)
    elif isinstance(raw, list):
        ids = list(raw)
    else:
        ids = []
    if not ids and row.get(legacy_col):
        ids = [row[legacy_col]]
    return [int(x) for x in ids]

class BallotBoxSelect(discord.ui.Select):
    def __init__(self, election_id: int, max_votes: int, options: list[discord.SelectOption]):
        super().__init__(
            placeholder=f"請選擇最多 {max_votes} 位候選人（假名制投票）",
            min_values=1,
            max_values=min(max_votes, len(options)),
            options=options,
            custom_id=f"butai:ballot:select:{election_id}"
        )
        self.election_id = election_id

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        bot = interaction.client
        voter_id = interaction.user.id
        selected_cids = [int(v) for v in self.values]
        v_hash = _compute_voter_hash(self.election_id, voter_id)

        async with bot.lock.acquire(f"election:{self.election_id}:vote:{voter_id}", wait_timeout_ms=0):
            election = await bot.db.fetchrow(
                "SELECT status, voter_role_id, voter_role_ids, ends_at, max_votes FROM elections WHERE id = $1",
                self.election_id
            )
            if not election or election["status"] != "ACTIVE":
                return await SafeResponse.send(interaction, "⚠️ 本場選舉尚未開始或已結束投票。", ephemeral=True)

            if election["ends_at"] and datetime.now(timezone.utc) >= election["ends_at"]:
                return await SafeResponse.send(interaction, "⏰ 投票截止時間已到，票匭已封存！", ephemeral=True)

            allowed_voter_rids = set(_parse_role_ids(election, "voter_role_ids", "voter_role_id"))
            if allowed_voter_rids and isinstance(interaction.user, discord.Member):
                user_rids = {r.id for r in interaction.user.roles}
                if not user_rids.intersection(allowed_voter_rids):
                    mentions = "、".join(f"<@&{rid}>" for rid in allowed_voter_rids)
                    return await SafeResponse.send(
                        interaction, f"⛔ 投票資格不符：僅限持有 {mentions} 任一身分組的選民投票。", ephemeral=True
                    )

            if len(selected_cids) > election["max_votes"]:
                return await SafeResponse.send(interaction, f"❌ 最多僅能投給 {election['max_votes']} 位候選人。", ephemeral=True)

            async with bot.db.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        """
                        INSERT INTO election_voter_records (election_id, voter_id, voted_at)
                        VALUES ($1, $2, NOW())
                        ON CONFLICT (election_id, voter_id) DO UPDATE SET voted_at = NOW()
                        """,
                        self.election_id, voter_id
                    )
                    await conn.execute(
                        "DELETE FROM election_ballots WHERE election_id = $1 AND voter_hash = $2",
                        self.election_id, v_hash
                    )
                    for cid in selected_cids:
                        await conn.execute(
                            "INSERT INTO election_ballots (election_id, candidate_id, voter_hash) VALUES ($1, $2, $3)",
                            self.election_id, cid, v_hash
                        )

            cand_rows = await bot.db.fetch(
                "SELECT user_id, candidate_number FROM election_candidates WHERE election_id = $1 AND user_id = ANY($2::bigint[])",
                self.election_id, selected_cids
            )
            labels = []
            for r in cand_rows:
                m = await get_or_fetch_member(interaction.guild, r["user_id"])
                name_tag = m.display_name if m else str(r["user_id"])
                labels.append(f"{number_to_chinese_label(r['candidate_number'])}（{name_tag}）")

        await SafeResponse.send(
            interaction,
            f"✅ 假名制投票成功！您已投給：**{'、'.join(labels)}**（期限前可隨時重新選擇改票或點擊撤銷）。",
            ephemeral=True
        )

class RevokeVoteButton(discord.ui.Button):
    def __init__(self, election_id: int):
        super().__init__(
            label="無（撤銷投票）",
            style=discord.ButtonStyle.secondary,
            custom_id=f"butai:ballot:revoke:{election_id}"
        )
        self.election_id = election_id

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        bot = interaction.client
        voter_id = interaction.user.id
        v_hash = _compute_voter_hash(self.election_id, voter_id)

        async with bot.lock.acquire(f"election:{self.election_id}:vote:{voter_id}", wait_timeout_ms=0):
            election = await bot.db.fetchrow("SELECT status, ends_at FROM elections WHERE id = $1", self.election_id)
            if not election or election["status"] != "ACTIVE":
                return await SafeResponse.send(interaction, "⚠️ 本場選舉已結束，無法撤銷投票。", ephemeral=True)

            if election["ends_at"] and datetime.now(timezone.utc) >= election["ends_at"]:
                return await SafeResponse.send(interaction, "⏰ 投票期限已過，無法撤銷投票。", ephemeral=True)

            async with bot.db.acquire() as conn:
                async with conn.transaction():
                    deleted = await conn.execute(
                        "DELETE FROM election_ballots WHERE election_id = $1 AND voter_hash = $2",
                        self.election_id, v_hash
                    )
                    await conn.execute(
                        "DELETE FROM election_voter_records WHERE election_id = $1 AND voter_id = $2",
                        self.election_id, voter_id
                    )

            if deleted == "DELETE 0":
                return await SafeResponse.send(interaction, "ℹ️ 您目前尚未投出任何選票。", ephemeral=True)

        await SafeResponse.send(interaction, "↩️ 已成功撤銷您在本場選舉的所有選票！", ephemeral=True)

class BallotBoxView(discord.ui.View):
    def __init__(self, election_id: int, max_votes: int, candidates_with_names: list[tuple[int, int, str]]):
        super().__init__(timeout=None)
        if candidates_with_names:
            options = [
                discord.SelectOption(
                    label=f"{number_to_chinese_label(c_num)}｜{display_name}"[:100],
                    value=str(uid)
                )
                for uid, c_num, display_name in sorted(candidates_with_names, key=lambda x: x[1])[:25]
            ]
            self.add_item(BallotBoxSelect(election_id, max_votes, options))
        self.add_item(RevokeVoteButton(election_id))

class VoterAuditPaginationView(discord.ui.View):
    def __init__(self, operator_id: int, election_id: int, rows: list, page: int = 1, page_size: int = 20):
        super().__init__(timeout=180)
        self.operator_id = operator_id
        self.election_id = election_id
        self.rows = rows
        self.page = page
        self.page_size = page_size
        self.total_pages = max(1, math.ceil(len(rows) / page_size))
        self.prev_btn.disabled = self.page <= 1
        self.next_btn.disabled = self.page >= self.total_pages

    def build_embed(self) -> discord.Embed:
        start = (self.page - 1) * self.page_size
        chunk = self.rows[start : start + self.page_size]
        lines = [
            f"`{idx}.` <@{r['voter_id']}> (`{r['voter_id']}`) — {discord.utils.format_dt(r['voted_at'], 't')}"
            for idx, r in enumerate(chunk, start=start + 1)
        ]
        return discord.Embed(
            title=f"📋 選舉 #{self.election_id} 已投票選民名冊（第 {self.page}/{self.total_pages} 頁，共 {len(self.rows)} 人）",
            description="\n".join(lines),
            color=discord.Color.blurple(),
        )

    @discord.ui.button(label="⬅️ 上一頁", style=discord.ButtonStyle.secondary)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.operator_id and not is_core_admin(interaction.user):
            return await SafeResponse.send(interaction, "⛔ 僅限查閱操作者或 Core Administrator DC 可切換分頁。", ephemeral=True)
        self.page = max(1, self.page - 1)
        self.prev_btn.disabled = self.page <= 1
        self.next_btn.disabled = self.page >= self.total_pages
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    @discord.ui.button(label="下一頁 ➡️", style=discord.ButtonStyle.secondary)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.operator_id and not is_core_admin(interaction.user):
            return await SafeResponse.send(interaction, "⛔ 僅限查閱操作者或 Core Administrator DC 可切換分頁。", ephemeral=True)
        self.page = min(self.total_pages, self.page + 1)
        self.prev_btn.disabled = self.page <= 1
        self.next_btn.disabled = self.page >= self.total_pages
        await interaction.response.edit_message(embed=self.build_embed(), view=self)


class ElectionArchiveView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="📋 管理員分頁查看投票名單", style=discord.ButtonStyle.secondary, custom_id="butai:election:voters_audit")
    async def view_voters(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not is_core_admin(interaction.user):
            return await SafeResponse.send(interaction, "⛔ 僅限 Core Administrator DC 查閱投票名冊。", ephemeral=True)

        footer = interaction.message.embeds[0].footer.text or ""
        if not footer.startswith("ELECTION_ID:"):
            return await SafeResponse.send(interaction, "⚠️ 無法解析選舉編號。", ephemeral=True)
        election_id = int(footer.split(":")[1].strip())

        rows = await interaction.client.db.fetch(
            "SELECT voter_id, voted_at FROM election_voter_records WHERE election_id = $1 ORDER BY voted_at ASC", election_id
        )
        if not rows:
            return await SafeResponse.send(interaction, "📭 本場選舉無投票紀錄。", ephemeral=True)

        pager = VoterAuditPaginationView(interaction.user.id, election_id, rows)
        await SafeResponse.send(interaction, embed=pager.build_embed(), view=pager, ephemeral=False)

class ElectionCog(commands.Cog):
    """假名制編號投票所引擎（非完全匿名；單一論壇合併＋強制複數參選身分組＋複數投票身分組）"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self) -> None:
        if self.bot.db:
            for sql_file in (
                "schemas/09_election_roles.sql",
                "schemas/10_election_timer.sql",
                "schemas/11_election_forum_tag.sql",
                "schemas/13_election_ballot_box.sql",
                "schemas/14_election_auto_thread.sql",
                "schemas/15_election_multi_voter_and_pos_tag.sql",
                "schemas/16_election_multi_candidate_roles.sql",
            ):
                with open(sql_file, "r", encoding="utf-8") as f:
                    await self.bot.db.execute(f.read())

            active_rows = await self.bot.db.fetch("SELECT id, guild_id, max_votes FROM elections WHERE status = 'ACTIVE'")
            for r in active_rows:
                guild = self.bot.get_guild(r["guild_id"])
                cands = await self.bot.db.fetch(
                    "SELECT user_id, candidate_number FROM election_candidates WHERE election_id = $1 ORDER BY candidate_number ASC",
                    r["id"]
                )
                named_cands = []
                for idx, c in enumerate(cands, start=1):
                    m = (await get_or_fetch_member(guild, c["user_id"])) if guild else None
                    dname = f"{m.display_name} (@{m.name})" if m else str(c["user_id"])
                    named_cands.append((c["user_id"], c["candidate_number"] or idx, dname))
                self.bot.add_view(BallotBoxView(r["id"], r["max_votes"], named_cands))

        self.bot.add_view(ElectionArchiveView())
        self.auto_finalize_watcher.start()

    async def cog_unload(self) -> None:
        self.auto_finalize_watcher.cancel()

    async def _log_election_event(self, guild: discord.Guild, embed: discord.Embed) -> None:
        await LogHub.send(self.bot, guild, embed, category="thread")

    async def _resolve_candidate_names(self, guild: discord.Guild, cand_rows) -> list[tuple[int, int, str, str | None]]:
        results = []
        for idx, r in enumerate(cand_rows, start=1):
            uid = r["user_id"]
            c_num = r["candidate_number"] or idx
            manifesto = r["manifesto"] if "manifesto" in r else None
            member = await get_or_fetch_member(guild, uid)
            if member:
                name_label = f"{member.display_name} (@{member.name})" if member.display_name != member.name else f"@{member.name}"
            else:
                name_label = f"{uid}"
            results.append((uid, c_num, name_label, manifesto))
        return results

    def _build_ballot_embed(
        self,
        row,
        candidates_info: list[tuple[int, int, str, str | None]],
        ballot_counts: dict[int, int] | None = None
    ) -> discord.Embed:
        lines: list[str] = []
        is_closed = ballot_counts is not None
        total_votes = sum(ballot_counts.values()) if is_closed else 0

        if is_closed:
            lines.append(f"📊 總票數：{total_votes}")

        for uid, c_num, name_label, _ in sorted(candidates_info, key=lambda x: x[1]):
            label = number_to_chinese_label(c_num)
            if is_closed:
                v = ballot_counts.get(uid, 0)
                bar, pct = render_vote_progress_bar(v, total_votes)
                lines.append(f"{label}（{name_label}）  {v} 票 • {pct}%\n{bar}")
            else:
                lines.append(f"{label}（{name_label}）")

        if not candidates_info:
            lines.append("（暫無已登記參選人，可透過政見標籤自動登記或選務提名）")

        voter_rids = _parse_role_ids(row, "voter_role_ids", "voter_role_id")
        voter_text = "、".join(f"<@&{rid}>" for rid in voter_rids) if voter_rids else "@everyone"
        ends_at = row["ends_at"]
        deadline_line = (
            f"⏲️ 期限為 {discord.utils.format_dt(ends_at, 'F')}（{discord.utils.format_dt(ends_at, 'R')}）"
            if ends_at else "⏲️ 期限為 手動截止"
        )
        rules_block = (
            f"\n📥 僅限 {voter_text} 投票\n"
            f"{deadline_line}\n"
            f"🔢 僅投給 {row['max_votes']} 位\n"
            f"勝選名額：{row['elector_number']} 位\n"
            f"↩️ 允許改票\n"
            f"㊙️ 假名制投票（非完全匿名）"
        )
        embed = discord.Embed(
            title="🗳️ 投票所",
            description="\n".join(lines) + "\n" + rules_block,
            color=discord.Color.green() if is_closed else discord.Color.dark_theme(),
            timestamp=ends_at or datetime.now(timezone.utc)
        )
        embed.set_footer(text=f"ELECTION_ID:{row['id']}")
        return embed

    def _render_roster_text(self, candidates_info: list[tuple[int, int, str, str | None]]) -> str:
        if not candidates_info:
            return "📋 參選人編號對照表：（尚未有參選人登記）"
        lines: list[str] = []
        for uid, c_num, name_label, manifesto in sorted(candidates_info, key=lambda x: x[1]):
            label = number_to_chinese_label(c_num)
            if manifesto and manifesto.startswith("http"):
                lines.append(f"{label}（{name_label}）：{manifesto}")
            else:
                lines.append(f"{label}（{name_label}）")
        return "\n".join(lines)

    async def _refresh_live_ballot_messages(self, guild: discord.Guild, election_id: int) -> None:
        row = await self.bot.db.fetchrow("SELECT * FROM elections WHERE id = $1", election_id)
        if not row or row["status"] != "ACTIVE" or not row["channel_id"]:
            return
        ch = guild.get_channel_or_thread(row["channel_id"])
        if not isinstance(ch, (discord.TextChannel, discord.Thread)):
            return
        cand_rows = await self.bot.db.fetch(
            "SELECT user_id, candidate_number, manifesto FROM election_candidates WHERE election_id = $1 ORDER BY candidate_number ASC",
            election_id
        )
        cands_info = await self._resolve_candidate_names(guild, cand_rows)
        select_items = [(uid, c_num, name_label.replace("`", "")) for uid, c_num, name_label, _ in cands_info]

        if row["roster_message_id"]:
            try:
                r_msg = await ch.fetch_message(row["roster_message_id"])
                await r_msg.edit(content=self._render_roster_text(cands_info), embed=None)
            except discord.HTTPException:
                pass
        if row["panel_message_id"]:
            try:
                p_msg = await ch.fetch_message(row["panel_message_id"])
                embed = self._build_ballot_embed(row, cands_info, ballot_counts=None)
                await p_msg.edit(embed=embed, view=BallotBoxView(election_id, row["max_votes"], select_items))
            except discord.HTTPException:
                pass

    async def _try_register_candidate(self, guild: discord.Guild, election_row, candidate_id: int, manifesto: str | None = None) -> tuple[bool, str]:
        election_id = election_row["id"]
        if election_row["status"] not in ("DRAFT", "ACTIVE"):
            return False, f"⛔ 衝突攔截：選舉 #{election_id} 目前狀態為 {election_row['status']}（已開票歸檔或作廢），不可再新增參選人！"
        if election_row["ends_at"] and datetime.now(timezone.utc) >= election_row["ends_at"]:
            return False, "⏰ 選舉時間已截止，無法再新增候選人。"

        member = await get_or_fetch_member(guild, candidate_id)
        if not member or member.bot:
            return False, "❌ 找不到該成員或目標為機器人帳號。"

        allowed_cand_rids = set(_parse_role_ids(election_row, "candidate_role_ids", "candidate_role_id"))
        if allowed_cand_rids:
            user_rids = {r.id for r in member.roles}
            if not user_rids.intersection(allowed_cand_rids):
                mentions = "、".join(f"<@&{rid}>" for rid in allowed_cand_rids)
                return False, f"⛔ 資格審查未通過：{member.mention} 未持有規定的參選身分組（{mentions}）。"

        async with self.bot.lock.acquire(f"election:{election_id}:reg_seq", wait_timeout_ms=2000):
            exists = await self.bot.db.fetchval(
                "SELECT 1 FROM election_candidates WHERE election_id = $1 AND user_id = $2",
                election_id, candidate_id
            )
            if exists:
                return False, f"⚠️ {member.mention} 已經在選舉 #{election_id} 的候選人名單中。"

            current_count = await self.bot.db.fetchval(
                "SELECT COUNT(*) FROM election_candidates WHERE election_id = $1",
                election_id
            )
            if current_count >= 25:
                return False, "⛔ 報名已額滿：受限於 Discord 選單容量上限，單場選舉最多僅能登記 `25` 位候選人。"

            next_num = await self.bot.db.fetchval(
                "SELECT COALESCE(MAX(candidate_number), 0) + 1 FROM election_candidates WHERE election_id = $1",
                election_id
            )
            await self.bot.db.execute(
                "INSERT INTO election_candidates (election_id, user_id, candidate_number, manifesto) VALUES ($1, $2, $3, $4)",
                election_id, candidate_id, next_num, manifesto
            )

        await self._refresh_live_ballot_messages(guild, election_id)
        label = number_to_chinese_label(next_num)
        return True, f"✅ 資格審查通過！{member.mention} 已編為 **{label}** 並同步更新至選舉 #{election_id}（{election_row['title']}）投票所名單。"

    async def _remove_candidate_from_election(
        self, guild: discord.Guild, election_id: int, candidate_id: int, reason_note: str = "選務手動移除"
    ) -> tuple[bool, str]:
        affected_voter_ids: list[int] = []
        async with self.bot.lock.acquire(f"election:{election_id}:reg_seq", wait_timeout_ms=2000):
            row = await self.bot.db.fetchrow(
                "SELECT * FROM elections WHERE id = $1 AND guild_id = $2", election_id, guild.id
            )
            if not row:
                return False, f"⚠️ 找不到選舉編號 #{election_id}。"
            if row["status"] not in ("DRAFT", "ACTIVE"):
                return False, f"⛔ 衝突攔截：選舉 #{election_id} 目前狀態為 {row['status']}（已開票歸檔或作廢），歷史定案不可再移除參選人！"

            async with self.bot.db.acquire() as conn:
                async with conn.transaction():
                    deleted = await conn.execute(
                        "DELETE FROM election_candidates WHERE election_id = $1 AND user_id = $2",
                        election_id, candidate_id
                    )
                    if deleted == "DELETE 0":
                        return False, f"⚠️ <@{candidate_id}> 不在選舉 #{election_id} 的候選人名單中。"

                    affected_ballots = await conn.fetch(
                        "SELECT DISTINCT voter_hash FROM election_ballots WHERE election_id = $1 AND candidate_id = $2 AND voter_hash IS NOT NULL",
                        election_id, candidate_id
                    )
                    target_hashes = {r["voter_hash"] for r in affected_ballots}

                    if target_hashes:
                        all_voters = await conn.fetch(
                            "SELECT voter_id FROM election_voter_records WHERE election_id = $1",
                            election_id
                        )
                        for vr in all_voters:
                            if _compute_voter_hash(election_id, vr["voter_id"]) in target_hashes:
                                affected_voter_ids.append(vr["voter_id"])

                    await conn.execute(
                        "DELETE FROM election_ballots WHERE election_id = $1 AND candidate_id = $2",
                        election_id, candidate_id
                    )

                    for vid in affected_voter_ids:
                        vh = _compute_voter_hash(election_id, vid)
                        rem_votes = await conn.fetchval(
                            "SELECT COUNT(*) FROM election_ballots WHERE election_id = $1 AND voter_hash = $2",
                            election_id, vh
                        )
                        if rem_votes == 0:
                            await conn.execute(
                                "DELETE FROM election_voter_records WHERE election_id = $1 AND voter_id = $2",
                                election_id, vid
                            )

                    rem_rows = await conn.fetch(
                        "SELECT user_id FROM election_candidates WHERE election_id = $1 ORDER BY candidate_number ASC, registered_at ASC",
                        election_id
                    )
                    for idx, r in enumerate(rem_rows, start=1):
                        await conn.execute(
                            "UPDATE election_candidates SET candidate_number = $1 WHERE election_id = $2 AND user_id = $3",
                            idx, election_id, r["user_id"]
                        )

        await self._refresh_live_ballot_messages(guild, election_id)

        notified_count = 0
        if row["status"] == "ACTIVE" and affected_voter_ids:
            ch = guild.get_channel_or_thread(row["channel_id"]) if row["channel_id"] else None
            base_url = "https://discord.com" + "/channels/"
            jump_url = ch.jump_url if ch else f"{base_url}{guild.id}"
            cand_member = await get_or_fetch_member(guild, candidate_id)
            cand_name = f"{cand_member.display_name} (@{cand_member.name})" if cand_member else str(candidate_id)

            dm_embed = discord.Embed(
                title="📢 選舉異動通知｜您支持的參選人已退選／取消資格",
                description=(
                    f"您在 **{guild.name}** 參與的選舉「**{row['title']}**」（編號 `#{election_id}`）發生候選人異動：\n\n"
                    f"• **退選／被移除參選人**：{cand_name}\n"
                    f"• **原因說明**：{reason_note}\n"
                    f"• **選票處理**：您原先投給該參選人的選票已自動作廢並退回投票額度。\n\n"
                    f"[👉 點擊此處立即前往投票所重新投票]({jump_url})"
                ),
                color=discord.Color.orange()
            )
            for vid in affected_voter_ids:
                voter_member = await get_or_fetch_member(guild, vid)
                if voter_member and not voter_member.bot:
                    if await SafeResponse.safe_dm(voter_member, embed=dm_embed):
                        notified_count += 1
                    await asyncio.sleep(0.6)

        log_embed = discord.Embed(
            title=f"🗑️ 選舉 #{election_id} 移除參選人紀錄",
            description=(
                f"• 選舉名稱：{row['title']}\n"
                f"• 被移除參選人：<@{candidate_id}> (`{candidate_id}`)\n"
                f"• 操作來源：{reason_note}\n"
                f"• 受影響選票：已自動退回並私信通知 **{notified_count}/{len(affected_voter_ids)}** 位受影響選民重新投票"
            ),
            color=discord.Color.orange()
        )
        await self._log_election_event(guild, log_embed)

        notify_text = f"並已私信通知 **{notified_count}** 位受影響的選民重新投票。" if affected_voter_ids else "（目前尚無選民投給該參選人）。"
        return True, f"🗑️ 已將 <@{candidate_id}> 移出選舉 #{election_id} 名單，已自動重新編號、更新投票所面板，{notify_text}"

    @staticmethod
    def _matches_election_tags(election_row, tag_set: set[str]) -> bool:
        action_tag = (election_row["reg_tag_name"] or "").strip()
        pos_tag = (election_row["position_tag_name"] or "").strip()
        if not action_tag or action_tag not in tag_set:
            return False
        if pos_tag and pos_tag not in tag_set:
            return False
        return True

    async def _check_forum_thread_registration(self, thread: discord.Thread) -> None:
        if not isinstance(thread.parent, discord.ForumChannel) or not self.bot.db or not thread.owner_id:
            return
        rows = await self.bot.db.fetch(
            "SELECT * FROM elections WHERE guild_id = $1 AND reg_forum_id = $2 AND status IN ('DRAFT', 'ACTIVE')",
            thread.guild.id, thread.parent.id
        )
        applied_tag_names = {t.name.strip() for t in thread.applied_tags}
        for election_row in rows:
            if election_row["channel_id"] == thread.id:
                continue
            if not self._matches_election_tags(election_row, applied_tag_names):
                continue
            _, msg = await self._try_register_candidate(thread.guild, election_row, thread.owner_id, manifesto=thread.jump_url)
            try:
                await thread.send(msg)
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_thread_create(self, thread: discord.Thread):
        await self._check_forum_thread_registration(thread)

    @commands.Cog.listener()
    async def on_thread_update(self, before: discord.Thread, after: discord.Thread):
        if before.applied_tags == after.applied_tags:
            return
        await self._check_forum_thread_registration(after)
        if not isinstance(after.parent, discord.ForumChannel) or not self.bot.db or not after.owner_id:
            return
        before_tags = {t.name.strip() for t in before.applied_tags}
        after_tags = {t.name.strip() for t in after.applied_tags}
        rows = await self.bot.db.fetch(
            "SELECT * FROM elections WHERE guild_id = $1 AND reg_forum_id = $2 AND status IN ('DRAFT', 'ACTIVE')",
            after.guild.id, after.parent.id
        )
        for r in rows:
            if self._matches_election_tags(r, before_tags) and not self._matches_election_tags(r, after_tags):
                ok, msg = await self._remove_candidate_from_election(
                    after.guild, r["id"], after.owner_id, reason_note="論壇貼文已移除參選或職位標籤（自動退選）"
                )
                if ok:
                    try:
                        await after.send(msg)
                    except discord.HTTPException:
                        pass

    async def _finalize_election(self, guild: discord.Guild, election_id: int, auto_triggered: bool = False, executor_reason: str = "Auto-timer expired") -> bool:
        async with self.bot.lock.acquire(f"election:state:{election_id}", wait_timeout_ms=0):
            row = await self.bot.db.fetchrow(
                "SELECT * FROM elections WHERE id = $1 AND guild_id = $2", election_id, guild.id
            )
            if not row or row["status"] != "ACTIVE":
                return False

            cand_rows = await self.bot.db.fetch(
                "SELECT user_id, candidate_number, manifesto FROM election_candidates WHERE election_id = $1 ORDER BY candidate_number ASC",
                election_id
            )
            ballot_rows = await self.bot.db.fetch("SELECT candidate_id FROM election_ballots WHERE election_id = $1", election_id)
            cands_info = await self._resolve_candidate_names(guild, cand_rows)
            candidate_ids = [item[0] for item in cands_info]
            num_lookup = {item[0]: item[1] for item in cands_info}
            ballot_ids = [r["candidate_id"] for r in ballot_rows]

            winners, ranking, tie_logs = tally_election_votes(candidate_ids, ballot_ids, row["elector_number"])
            ballot_counts = {cid: votes for cid, votes in ranking}

            # 1. 先執行當選者身分組頒發／移除並追蹤失敗名單
            winner_role = guild.get_role(row["winner_role_id"])
            remove_role = guild.get_role(row["remove_role_id"]) if row["remove_role_id"] else None
            failed_winners: list[str] = []
            for wid in winners:
                member = await get_or_fetch_member(guild, wid)
                if not member:
                    failed_winners.append(f"<@{wid}> (已離群)")
                    continue
                if not winner_role:
                    failed_winners.append(f"<@{wid}> (當選身分組不存在)")
                    continue
                try:
                    if winner_role not in member.roles:
                        await member.add_roles(winner_role, reason=f"Election #{election_id} winner | {executor_reason}"[:450])
                    if remove_role and remove_role in member.roles:
                        await member.remove_roles(remove_role, reason=f"Election #{election_id} winner | {executor_reason}"[:450])
                    await asyncio.sleep(0.5)
                except discord.HTTPException as e:
                    failed_winners.append(f"<@{wid}> ({e.status})")
                    logger.warning(f"⚠️ 選舉 #{election_id} 頒發當選身分組予 {wid} 失敗: {e}")

            # 2. 更新投票所開票結果進度條（如實反映授與狀態）
            ch = guild.get_channel_or_thread(row["channel_id"]) if row["channel_id"] else None
            if isinstance(ch, (discord.TextChannel, discord.Thread)):
                if isinstance(ch, discord.Thread):
                    try:
                        await ch.join()
                    except discord.HTTPException:
                        pass

                final_embed = self._build_ballot_embed(row, cands_info, ballot_counts=ballot_counts)
                winner_mentions = ", ".join(
                    f"{number_to_chinese_label(num_lookup[w])}（<@{w}>）" for w in winners
                ) if winners else "無"
                role_status_title = (
                    "🎉 正式當選名單（已自動授與身分組）"
                    if not failed_winners
                    else "⚠️ 正式當選名單（部分成員身分組授與失敗，請管理員手動補發）"
                )
                final_embed.add_field(name=role_status_title, value=winner_mentions, inline=False)
                if failed_winners:
                    final_embed.add_field(name="❌ 身分組授與失敗明細", value="、".join(failed_winners), inline=False)
                if tie_logs:
                    final_embed.add_field(name="🎲 平票抽籤紀錄", value="\n".join(tie_logs), inline=False)

                jump_url = ""
                if row["panel_message_id"]:
                    try:
                        p_msg = await ch.fetch_message(row["panel_message_id"])
                        await p_msg.edit(embed=final_embed, view=ElectionArchiveView())
                        jump_url = p_msg.jump_url
                    except discord.HTTPException:
                        sent_msg = await ch.send(embed=final_embed, view=ElectionArchiveView())
                        jump_url = sent_msg.jump_url
                else:
                    sent_msg = await ch.send(embed=final_embed, view=ElectionArchiveView())
                    jump_url = sent_msg.jump_url

                arch_log = discord.Embed(
                    title=f"📜 選舉開票歸檔｜{row['title']}",
                    description=(
                        f"• 投票所在貼文／頻道：{ch.name}（[👉 點擊查閱開票進度條]({jump_url})）\n"
                        f"• 正式當選名單：{winner_mentions}"
                    ),
                    color=discord.Color.green()
                )
                await self._log_election_event(guild, arch_log)

            # 3. 所有外部操作完成後，最後才正式將資料庫狀態標記為 ARCHIVED
            await self.bot.db.execute("UPDATE elections SET status = 'ARCHIVED' WHERE id = $1", election_id)
        return True

    @tasks.loop(seconds=15)
    async def auto_finalize_watcher(self):
        if not self.bot.db:
            return
        expired_rows = await self.bot.db.fetch(
            "SELECT id, guild_id FROM elections WHERE status = 'ACTIVE' AND ends_at IS NOT NULL AND ends_at <= NOW()"
        )
        for row in expired_rows:
            guild = self.bot.get_guild(row["guild_id"])
            if guild:
                try:
                    await self._finalize_election(guild, row["id"], auto_triggered=True)
                except Exception as e:
                    logger.warning(f"⚠️ 自動結算選舉 #{row['id']} 略過: {e}")

    @auto_finalize_watcher.before_loop
    async def before_watcher(self):
        await self.bot.wait_until_ready()

    async def _query_election_choices(
        self, interaction: discord.Interaction, current: str, statuses: tuple[str, ...]
    ) -> list[app_commands.Choice[int]]:
        if not self.bot.db or not interaction.guild:
            return []
        rows = await self.bot.db.fetch(
            """
            SELECT id, title, status, channel_id, original_channel_name, ballot_forum_id
            FROM elections
            WHERE guild_id = $1 AND status = ANY($2::text[])
            ORDER BY id DESC LIMIT 25
            """,
            interaction.guild.id, list(statuses)
        )
        kw = current.lower().strip()
        status_zh = {"DRAFT": "草稿", "ACTIVE": "進行中"}
        choices: list[app_commands.Choice[int]] = []
        for r in rows:
            loc_name = r["original_channel_name"] or r["title"]
            if r["channel_id"]:
                ch = interaction.guild.get_channel_or_thread(r["channel_id"])
                if ch:
                    loc_name = f"#{ch.name}"
            elif r["ballot_forum_id"]:
                forum = interaction.guild.get_channel(r["ballot_forum_id"])
                loc_name = f"#{forum.name if forum else '論壇'}➔{r['title']}"

            st = status_zh.get(r["status"], r["status"])
            label = f"#{r['id']}｜{r['title']}｜📍{loc_name}｜[{st}]"[:100]
            if not kw or kw in label.lower():
                choices.append(app_commands.Choice(name=label, value=r["id"]))
        return choices[:25]

    async def draft_election_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        return await self._query_election_choices(interaction, current, ("DRAFT",))

    async def open_election_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[int]]:
        return await self._query_election_choices(interaction, current, ("DRAFT", "ACTIVE"))

    @app_commands.command(name="election", description="建立選舉配置（單一論壇合併監聽與自動開帖＋強制複數參選身分組）")
    @app_commands.describe(
        title="選舉名稱（同時作為自動建立投票所貼文的標題）",
        elector_number="勝選名額數量",
        winner_role="勝選後自動賦予的身分組",
        forum="選舉所在論壇（同時監聽政見帖標籤，並於啟動時自動在此論壇開投票所貼文）",
        candidate_role_1="【強制】允許登記參選的資格身分組 1",
        candidate_role_2="允許登記參選的資格身分組 2（選填，可用 /election_add_candidate_role 再追加）",
        max_votes="每位選民最多可投幾位候選人（預設 1 位）",
        voter_role_1="允許投票的選民身分組 1（選填，留空則全服皆可投）",
        voter_role_2="允許投票的選民身分組 2（選填，可用 /election_add_voter_role 再追加）",
        reg_tag_name="第一重動作標籤名稱（例如：參選，選填）",
        position_tag_name="第二重職位標籤名稱（例如：行政長官、公共大廳廳長，選填）",
        remove_role="勝選後自動移除的舊身分組（選填）"
    )
    @require_rbac("election")
    async def election_setup(
        self,
        interaction: discord.Interaction,
        title: str,
        elector_number: app_commands.Range[int, 1, 50],
        winner_role: discord.Role,
        forum: discord.ForumChannel,
        candidate_role_1: discord.Role,
        candidate_role_2: discord.Role | None = None,
        max_votes: app_commands.Range[int, 1, 25] = 1,
        voter_role_1: discord.Role | None = None,
        voter_role_2: discord.Role | None = None,
        reg_tag_name: str | None = None,
        position_tag_name: str | None = None,
        remove_role: discord.Role | None = None
    ):
        await interaction.response.defer()
        cand_rids: list[int] = [candidate_role_1.id]
        if candidate_role_2 and candidate_role_2.id not in cand_rids:
            cand_rids.append(candidate_role_2.id)

        voter_rids: list[int] = []
        for vr in (voter_role_1, voter_role_2):
            if vr and vr.id not in voter_rids:
                voter_rids.append(vr.id)

        row = await self.bot.db.fetchrow(
            """
            INSERT INTO elections (
                guild_id, title, elector_number, max_votes, channel_id, original_channel_name,
                winner_role_id, remove_role_id, voter_role_id, voter_role_ids,
                candidate_role_id, candidate_role_ids,
                reg_forum_id, reg_tag_name, position_tag_name, ballot_forum_id, ballot_thread_title, created_by
            )
            VALUES ($1, $2, $3, $4, NULL, $5, $6, $7, $8, $9::jsonb, $10, $11::jsonb, $12, $13, $14, $12, $5, $15)
            RETURNING id
            """,
            interaction.guild.id, title, elector_number, max_votes, title,
            winner_role.id, remove_role.id if remove_role else None,
            voter_rids[0] if voter_rids else None, json.dumps(voter_rids),
            cand_rids[0], json.dumps(cand_rids),
            forum.id,
            reg_tag_name.strip() if reg_tag_name else None,
            position_tag_name.strip() if position_tag_name else None,
            interaction.user.id
        )
        cand_desc = "、".join(f"<@&{rid}>" for rid in cand_rids)
        voter_desc = "、".join(f"<@&{rid}>" for rid in voter_rids) if voter_rids else "全伺服器成員"
        tag_desc = "僅限選務手動提名"
        if reg_tag_name:
            tag_desc = f"於 {forum.mention} 掛上標籤 `{reg_tag_name.strip()}`"
            if position_tag_name:
                tag_desc += f" ＋ 職位標籤 `{position_tag_name.strip()}`"

        await SafeResponse.send(
            interaction,
            (
                f"✅ 選舉配置已建立！編號：**#{row['id']}**（{title}）\n"
                f"• 所屬選舉論壇：{forum.mention}（監聽政見帖並於啟動時自動開投票所貼文）\n"
                f"• 勝選名額：{elector_number} 位｜每人可投：{max_votes} 位｜當選身分組：{winner_role.mention}\n"
                f"• 允許參選身分組：{cand_desc}（可用 `/election_add_candidate_role` 再追加）\n"
                f"• 允許投票身分組：{voter_desc}（可用 `/election_add_voter_role` 再追加）\n"
                f"• 政見帖自動審查條件：{tag_desc}\n"
                f"請先完成候選人提名（或透過政見標籤自動登記），再執行 `/election_start` 開啟投票所。"
            ),
            ephemeral=False
        )

    @app_commands.command(name="election_add_candidate_role", description="為指定選舉追加更多允許登記參選的資格身分組（支援無限多個身分組並存）")
    @app_commands.describe(election_id="從選單點選目標選舉", candidate_role="要追加允許參選的資格身分組")
    @app_commands.autocomplete(election_id=open_election_autocomplete)
    @require_rbac("election_add_candidate_role")
    async def election_add_candidate_role(self, interaction: discord.Interaction, election_id: int, candidate_role: discord.Role):
        await interaction.response.defer()
        row = await self.bot.db.fetchrow(
            "SELECT * FROM elections WHERE id = $1 AND guild_id = $2", election_id, interaction.guild.id
        )
        if not row or row["status"] not in ("DRAFT", "ACTIVE"):
            return await SafeResponse.send(interaction, "⚠️ 找不到該選舉或已結束歸檔。", ephemeral=False)

        rids = _parse_role_ids(row, "candidate_role_ids", "candidate_role_id")
        if candidate_role.id not in rids:
            rids.append(candidate_role.id)
            await self.bot.db.execute(
                "UPDATE elections SET candidate_role_ids = $1::jsonb, candidate_role_id = $2 WHERE id = $3",
                json.dumps(rids), rids[0], election_id
            )
        mentions = "、".join(f"<@&{rid}>" for rid in rids)
        await SafeResponse.send(
            interaction,
            f"✅ 已將 {candidate_role.mention} 加入選舉 #{election_id} 參選資格名單！目前允許參選身分組：{mentions}",
            ephemeral=False
        )

    @app_commands.command(name="election_add_voter_role", description="為指定選舉追加更多允許投票的身分組（支援無限多個身分組並存）")
    @app_commands.describe(election_id="從選單點選目標選舉", voter_role="要追加允許投票的身分組")
    @app_commands.autocomplete(election_id=open_election_autocomplete)
    @require_rbac("election_add_voter_role")
    async def election_add_voter_role(self, interaction: discord.Interaction, election_id: int, voter_role: discord.Role):
        await interaction.response.defer()
        row = await self.bot.db.fetchrow(
            "SELECT * FROM elections WHERE id = $1 AND guild_id = $2", election_id, interaction.guild.id
        )
        if not row or row["status"] not in ("DRAFT", "ACTIVE"):
            return await SafeResponse.send(interaction, "⚠️ 找不到該選舉或已結束歸檔。", ephemeral=False)

        rids = _parse_role_ids(row, "voter_role_ids", "voter_role_id")
        if voter_role.id not in rids:
            rids.append(voter_role.id)
            await self.bot.db.execute(
                "UPDATE elections SET voter_role_ids = $1::jsonb, voter_role_id = $2 WHERE id = $3",
                json.dumps(rids), rids[0], election_id
            )
            await self._refresh_live_ballot_messages(interaction.guild, election_id)

        mentions = "、".join(f"<@&{rid}>" for rid in rids)
        await SafeResponse.send(
            interaction,
            f"✅ 已將 {voter_role.mention} 加入選舉 #{election_id} 投票資格名單！目前允許投票身分組：{mentions}",
            ephemeral=False
        )

    @app_commands.command(name="election_add_candidate", description="選務人員手動將指定成員登記為候選人（未填連結則自動抓取當前所在貼文）")
    @app_commands.describe(
        election_id="從選單點選目標選舉（含地點預覽）",
        candidate="要登記為候選人的成員",
        manifesto_url="參選政見貼文連結（選填，留空則自動抓取當前執行指令所在的貼文連結）"
    )
    @app_commands.autocomplete(election_id=open_election_autocomplete)
    @require_rbac("election_add_candidate")
    async def election_add_candidate(
        self,
        interaction: discord.Interaction,
        election_id: int,
        candidate: discord.Member,
        manifesto_url: str | None = None
    ):
        await interaction.response.defer()
        row = await self.bot.db.fetchrow(
            "SELECT * FROM elections WHERE id = $1 AND guild_id = $2", election_id, interaction.guild.id
        )
        if not row:
            return await SafeResponse.send(interaction, "⚠️ 找不到該選舉編號。", ephemeral=False)

        if manifesto_url and manifesto_url.strip().startswith("http"):
            final_url = manifesto_url.strip()
        elif interaction.channel and interaction.channel.id != row["channel_id"]:
            final_url = interaction.channel.jump_url
        else:
            final_url = None

        _, msg = await self._try_register_candidate(interaction.guild, row, candidate.id, manifesto=final_url)
        await SafeResponse.send(interaction, msg, ephemeral=False)

    @app_commands.command(name="election_remove_candidate", description="選務人員將指定參選人移出選舉名單（自動退還受影響選票並私信通知重新投票）")
    @app_commands.describe(
        election_id="從選單點選目標選舉",
        candidate="要移除的參選人",
        reason="移除原因（選填）"
    )
    @app_commands.autocomplete(election_id=open_election_autocomplete)
    @require_rbac("election_remove_candidate")
    async def election_remove_candidate(
        self,
        interaction: discord.Interaction,
        election_id: int,
        candidate: discord.Member,
        reason: str = "選務人員手動取消資格"
    ):
        await interaction.response.defer()
        auth_label = await get_execution_authority_label(interaction, "election_remove_candidate")
        note = f"{reason}｜執行者：{interaction.user.mention}（憑藉身分組：{auth_label}）"
        _, msg = await self._remove_candidate_from_election(interaction.guild, election_id, candidate.id, reason_note=note)
        await SafeResponse.send(interaction, msg, ephemeral=False)

    @app_commands.command(name="election_start", description="正式啟動指定選舉並於論壇自動建立投票所貼文")
    @app_commands.autocomplete(election_id=draft_election_autocomplete)
    @app_commands.describe(
        election_id="從選單點選要啟動的草稿選舉",
        duration_hours="自動停止倒數（小時，選填）",
        duration_minutes="自動停止倒數（分鐘，選填）"
    )
    @require_rbac("election_start")
    async def election_start(
        self,
        interaction: discord.Interaction,
        election_id: int,
        duration_hours: app_commands.Range[int, 0, 720] = 0,
        duration_minutes: app_commands.Range[int, 0, 1440] = 0
    ):
        await interaction.response.defer()
        total_minutes = (duration_hours * 60) + duration_minutes
        ends_at = (datetime.now(timezone.utc) + timedelta(minutes=total_minutes)) if total_minutes > 0 else None

        async with self.bot.lock.acquire(f"election:state:{election_id}", wait_timeout_ms=0):
            row = await self.bot.db.fetchrow(
                "SELECT * FROM elections WHERE id = $1 AND guild_id = $2", election_id, interaction.guild.id
            )
            if not row or row["status"] != "DRAFT":
                return await SafeResponse.send(interaction, "⚠️ 找不到該選舉或狀態非草稿（DRAFT）。", ephemeral=False)

            row = dict(row)
            row["ends_at"] = ends_at

            cand_rows = await self.bot.db.fetch(
                "SELECT user_id, candidate_number, manifesto FROM election_candidates WHERE election_id = $1 ORDER BY candidate_number ASC",
                election_id
            )
            cands_info = await self._resolve_candidate_names(interaction.guild, cand_rows)
            select_items = [(uid, c_num, name_label.replace("`", "")) for uid, c_num, name_label, _ in cands_info]
            roster_text = self._render_roster_text(cands_info)

            ballot_embed = self._build_ballot_embed(row, cands_info, ballot_counts=None)
            ballot_view = BallotBoxView(election_id, row["max_votes"], select_items)

            forum_id = row["ballot_forum_id"] or row["reg_forum_id"]
            forum = interaction.guild.get_channel(forum_id) if forum_id else None
            if not isinstance(forum, discord.ForumChannel):
                return await SafeResponse.send(interaction, "❌ 找不到指定的選舉論壇頻道（選舉仍保留為 DRAFT 可重試）。", ephemeral=False)

            post_title = row["title"][:100]
            created = await forum.create_thread(name=post_title, content=roster_text)
            target_ch = created.thread
            roster_msg = created.message
            try:
                panel_msg = await target_ch.send(embed=ballot_embed, view=ballot_view)
                await self.bot.db.execute(
                    """
                    UPDATE elections
                    SET status = 'ACTIVE', ends_at = $1, channel_id = $2, roster_message_id = $3, panel_message_id = $4
                    WHERE id = $5
                    """,
                    ends_at, target_ch.id, roster_msg.id, panel_msg.id, election_id
                )
            except Exception:
                try:
                    await target_ch.delete()
                except discord.HTTPException:
                    pass
                raise

            await SafeResponse.send(
                interaction,
                f"🚀 選舉 #{election_id} 已正式啟動！已於 {forum.mention} 自動建立投票所：{target_ch.mention}",
                ephemeral=False
            )

            log_embed = discord.Embed(
                title=f"🚀 選舉 #{election_id} 已正式啟動並發布面板！",
                description=(
                    f"• 選舉名稱：{row['title']}\n"
                    f"• 所在投票所：{target_ch.name}（[👉 點擊前往投票所]({panel_msg.jump_url})）\n"
                    f"• 操作執行者：{interaction.user.mention} ({interaction.user.id})"
                ),
                color=discord.Color.gold()
            )
            await self._log_election_event(interaction.guild, log_embed)

    @app_commands.command(name="election_file", description="結束指定選舉（若已啟動則開票並更新進度條；若尚未啟動則直接終止作廢）")
    @app_commands.describe(election_id="從選單點選要結算開票或終止作廢的選舉")
    @app_commands.autocomplete(election_id=open_election_autocomplete)
    @require_rbac("election_file")
    async def election_file(self, interaction: discord.Interaction, election_id: int):
        await interaction.response.defer()
        row = await self.bot.db.fetchrow(
            "SELECT * FROM elections WHERE id = $1 AND guild_id = $2", election_id, interaction.guild.id
        )
        if not row:
            return await SafeResponse.send(interaction, f"⚠️ 找不到選舉編號 #{election_id}。", ephemeral=False)

        if row["status"] == "DRAFT":
            await self.bot.db.execute("UPDATE elections SET status = 'CANCELLED' WHERE id = $1", election_id)
            log_embed = discord.Embed(
                title=f"🛑 未啟動選舉 #{election_id} 已終止作廢",
                description=f"• 選舉名稱：{row['title']}\n• 執行者：{interaction.user.mention} ({interaction.user.id})",
                color=discord.Color.red()
            )
            await self._log_election_event(interaction.guild, log_embed)
            return await SafeResponse.send(interaction, f"🛑 選舉 #{election_id}（{row['title']}）尚未啟動，已直接終止作廢！", ephemeral=False)

        auth_label = await get_execution_authority_label(interaction, "election_file")
        exec_info = f"Manual by {interaction.user.id} | Role: {auth_label}"
        success = await self._finalize_election(interaction.guild, election_id, auto_triggered=False, executor_reason=exec_info)
        if not success:
            return await SafeResponse.send(interaction, f"⚠️ 選舉 #{election_id} 已經結算或作廢（狀態：{row['status']}）。", ephemeral=False)
        await SafeResponse.send(interaction, f"✅ 選舉 #{election_id} 已手動完成計票、進度條更新與歸檔！", ephemeral=False)

    @app_commands.command(name="election_list", description="查看伺服器內所有選舉編號、目前狀態與候選人數總覽")
    @app_commands.choices(filter_status=[
        app_commands.Choice(name="僅看未結束 (DRAFT + ACTIVE)", value="OPEN"),
        app_commands.Choice(name="全部歷史紀錄 (ALL)", value="ALL"),
    ])
    async def election_list(self, interaction: discord.Interaction, filter_status: app_commands.Choice[str] | None = None):
        await interaction.response.defer()
        mode = filter_status.value if filter_status else "OPEN"
        query = (
            "SELECT e.id, e.title, e.status, e.elector_number, e.ends_at, e.channel_id, e.ballot_forum_id, "
            "(SELECT COUNT(*) FROM election_candidates c WHERE c.election_id = e.id) AS cand_cnt "
            "FROM elections e WHERE e.guild_id = $1 "
            + ("AND e.status IN ('DRAFT', 'ACTIVE') " if mode == "OPEN" else "")
            + "ORDER BY e.id DESC LIMIT 20"
        )
        rows = await self.bot.db.fetch(query, interaction.guild.id)
        if not rows:
            return await SafeResponse.send(interaction, "📭 目前沒有符合條件的選舉紀錄。", ephemeral=False)

        status_badges = {
            "DRAFT": "📝 草稿未啟動 (DRAFT)",
            "ACTIVE": "🗳️ 投票進行中 (ACTIVE)",
            "ARCHIVED": "📜 已開票歸檔 (ARCHIVED)",
            "CANCELLED": "🛑 已終止作廢 (CANCELLED)",
        }
        lines: list[str] = []
        for r in rows:
            badge = status_badges.get(r["status"], r["status"])
            deadline = f"｜截止：{discord.utils.format_dt(r['ends_at'], 'R')}" if r["ends_at"] and r["status"] == "ACTIVE" else ""
            loc_str = f"<#{r['channel_id']}>" if r["channel_id"] else (f"<#{r['ballot_forum_id']}> (待自動開帖)" if r["ballot_forum_id"] else "未指定")
            lines.append(
                f"• **#{r['id']}** {r['title']} — {badge}\n  └ 📍 投票所：{loc_str}｜應選 {r['elector_number']} 席｜已登記 {r['cand_cnt']} 人{deadline}"
            )
        embed = discord.Embed(title="🏛️ 鍵政大舞台｜選舉清單總覽", description="\n".join(lines), color=discord.Color.blurple())
        await SafeResponse.send(interaction, embed=embed, ephemeral=False)

async def setup(bot: commands.Bot):
    await bot.add_cog(ElectionCog(bot))

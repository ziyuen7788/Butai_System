import secrets
from collections import Counter

_CN_DIGITS = ["零", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十"]

def number_to_chinese_label(num: int) -> str:
    """將 1, 2, 3... 轉換為「一號參選人」、「二號參選人」"""
    if 1 <= num <= 10:
        cn = _CN_DIGITS[num]
    elif 11 <= num <= 19:
        cn = f"十{_CN_DIGITS[num - 10]}"
    elif 20 <= num <= 99:
        tens, ones = divmod(num, 10)
        cn = f"{_CN_DIGITS[tens]}十{_CN_DIGITS[ones] if ones else ''}"
    else:
        cn = str(num)
    return f"{cn}號參選人"

def render_vote_progress_bar(votes: int, total_votes: int, length: int = 10) -> tuple[str, int]:
    """渲染綠黑方塊進度條與整數百分比"""
    if total_votes <= 0:
        return "⬛" * length, 0
    pct = round((votes / total_votes) * 100)
    filled = round((votes / total_votes) * length)
    filled = max(0, min(length, filled))
    bar = ("🟩" * filled) + ("⬛" * (length - filled))
    return bar, pct

def tally_election_votes(
    candidate_ids: list[int],
    ballot_candidate_ids: list[int],
    elector_number: int
) -> tuple[list[int], list[tuple[int, int]], list[str]]:
    if not candidate_ids or elector_number <= 0:
        return [], [], []

    counts = Counter(ballot_candidate_ids)
    score_map = {cid: counts.get(cid, 0) for cid in candidate_ids}

    grouped_by_votes: dict[int, list[int]] = {}
    for cid, votes in score_map.items():
        grouped_by_votes.setdefault(votes, []).append(cid)

    sorted_vote_tiers = sorted(grouped_by_votes.keys(), reverse=True)
    rng = secrets.SystemRandom()

    winners: list[int] = []
    full_ranking: list[tuple[int, int]] = []
    tie_logs: list[str] = []

    for votes in sorted_vote_tiers:
        tied_group = list(grouped_by_votes[votes])
        remaining_slots = elector_number - len(winners)

        if remaining_slots > 0 and len(tied_group) > remaining_slots:
            rng.shuffle(tied_group)
            drawn_winners = tied_group[:remaining_slots]
            winners.extend(drawn_winners)
            tie_logs.append(
                f"🎲 得票 `{votes}` 票區間發生平票（共 {len(tied_group)} 人爭奪 {remaining_slots} 席），經隨機抽籤選出中籤者。"
            )
        elif remaining_slots > 0:
            winners.extend(tied_group)

        for cid in tied_group:
            full_ranking.append((cid, votes))

    return winners, full_ranking, tie_logs

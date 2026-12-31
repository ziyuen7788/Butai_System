import re

_URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)

def calculate_message_points(content: str, attachment_count: int) -> tuple[int, list[str]]:
    """
    純商業邏輯：計算單則發言應獲得的積分與加分明細（嚴禁引入 discord 物件）
    還原截圖規則：基礎分 + High quality content (+3) + Contains link (+2) + Contains image (+3)
    """
    clean_text = content.strip()
    if len(clean_text) < 2 and attachment_count == 0:
        return 0, []

    total_points = 4  # 基礎有效發言分
    reasons: list[str] = []

    if attachment_count > 0:
        total_points += 3
        reasons.append("Contains image +3.")

    if _URL_PATTERN.search(clean_text):
        total_points += 2
        reasons.append("Contains link +2.")

    # 字數達標視為高品質長文討論
    if len(clean_text) >= 40:
        total_points += 3
        reasons.append("High quality content +3.")

    return total_points, reasons

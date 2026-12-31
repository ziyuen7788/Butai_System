from datetime import datetime, timedelta, timezone

COOLDOWN_DAYS = 3
AUTO_CLOSE_DAYS = 7

def check_can_open_ticket(
    has_open_ticket: bool,
    last_closed_at: datetime | None,
    now_utc: datetime | None = None
) -> tuple[bool, str]:
    """純商業邏輯：判斷使用者是否符合開立工單資格（嚴禁引入 discord 物件）"""
    if has_open_ticket:
        return False, "❌ 你目前已有正在處理中的工單，每人同時僅限開啟一筆。"

    if last_closed_at is not None:
        now = now_utc or datetime.now(timezone.utc)
        if last_closed_at.tzinfo is None:
            last_closed_at = last_closed_at.replace(tzinfo=timezone.utc)
        unlock_time = last_closed_at + timedelta(days=COOLDOWN_DAYS)
        if now < unlock_time:
            remaining = unlock_time - now
            hours = int(remaining.total_seconds() // 3600)
            return False, f"⏳ 工單冷卻中：關閉工單後需冷卻 {COOLDOWN_DAYS} 天（剩餘約 {hours} 小時）。"

    return True, "OK"

def is_ticket_expired(created_at: datetime, now_utc: datetime | None = None) -> bool:
    """純商業邏輯：判斷工單是否已超過 7 天自動結案期限"""
    now = now_utc or datetime.now(timezone.utc)
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return now >= (created_at + timedelta(days=AUTO_CLOSE_DAYS))

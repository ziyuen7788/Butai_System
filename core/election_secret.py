"""選舉選票雜湊密鑰的單一讀取入口。"""

import os

SECRET_ENV_VAR = "ELECTION_HMAC_SECRET"
INSECURE_PLACEHOLDER = "butai_election_secret_key_change_me"


def get_election_hmac_secret() -> str:
    """取得獨立且非範例值的選舉密鑰；缺失時拒絕啟動，不回退 DISCORD_TOKEN。"""
    secret = os.getenv(SECRET_ENV_VAR, "").strip()
    if not secret:
        raise RuntimeError(
            f"環境變數缺少 {SECRET_ENV_VAR}；選舉投票不得回退使用 DISCORD_TOKEN，"
            "請設定高熵且固定不變的獨立密鑰。"
        )
    if secret == INSECURE_PLACEHOLDER:
        raise RuntimeError(
            f"{SECRET_ENV_VAR} 仍為範例預設值；請改為高熵隨機字串後再啟動。"
        )
    return secret

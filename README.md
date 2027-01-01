# ButaiDCBot (Python Modular Edition) 🤖

為大型公共討論社群（「鍵政大舞台」）設計的 Discord 機器人。本專案以 **Python (`discord.py`)** 重構，採用「微核心＋可熱插拔外掛（Cogs）」架構，在完整保留原版所有功能指令與反應體驗的前提下，引入更嚴謹的底層分權與動態權限審核機制。

## 🌟 核心架構與安全設計

1. **無縫功能替代**：所有對外指令（論壇投票、迎新、工單、選舉、歷史跳轉與批次清理）的操作流程、介面與反應速度與原版一致，並透過非同步連線池與串流快取控制消除記憶體洩漏風險。
2. **微核心＋外掛熱插拔（Hot-Reload）**：所有功能模組皆封裝為獨立外掛（`cogs/`），支援不停機動態載入、卸載與更新，單一模組維護絕不影響主程式運行。
3. **三層職責劃分與動態授權（RBAC）**：
   * **職責隔離**：將管理體系劃分為負責底層安全核定的 `Core Administrator DC` 與負責日常執行的 `Server Bot Mod`，杜絕單一帳號遭盜用或私相授受的風險。
   * **三層權限制度**：全域管理指令一律納入動態 RBAC 資料庫控管（新增或提升權限須經 `Core Administrator DC` 於 Discord 客戶端點擊核定；撤銷與重設則由 Core Admin 即時生效並寫入審計表）；頻道層級治理指令（如頻道刪訊）直接對齊 Discord 頻道進階權限覆寫（`Manage Messages`）；公開唯讀查詢指令開放全服查詢，內建高危元件限定 Core Admin 操作。

> **選舉隱私邊界**：本系統的投票為「可反查假名制」，並非密碼學意義上的完全匿名。`ELECTION_HMAC_SECRET` 為啟動必填密鑰；持有密鑰與資料庫者仍可將選票關聯回選民。完整威脅模型與密鑰輪換限制見 [docs/ELECTION_PRIVACY.md](docs/ELECTION_PRIVACY.md)。

## 📚 文件導覽

- [貢獻者入門](docs/ONBOARDING.md)
- [系統架構](docs/ARCHITECTURE.md)
- [貢獻指南](CONTRIBUTING.md)
- [維護者指南](docs/MAINTAINER_GUIDE.md)
- [選舉隱私邊界](docs/ELECTION_PRIVACY.md)
- [文件索引](docs/README.md)

## 🚀 快速開始

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .exampleenv .env
# 編輯 .env 填入必要變數；ELECTION_HMAC_SECRET 必填且不得沿用範例值
python main.py
```
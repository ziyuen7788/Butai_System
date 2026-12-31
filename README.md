---
title: Butai System
emoji: ⚖️
sdk: docker
app_port: 7860
---

# ButaiDCBot (Python Modular Edition) 🤖

為大型公共討論社群（「鍵政大舞台」）設計的 Discord 機器人。本專案以 **Python (`discord.py`)** 重構，採用「微核心＋可熱插拔外掛（Cogs）」架構，在完整保留原版所有功能指令與反應體驗的前提下，引入更嚴謹的底層分權與動態權限審核機制。

## 🌟 核心架構與安全設計

1. **無縫功能替代**：所有對外指令（論壇投票、迎新、工單、選舉、歷史跳轉與批次清理）的操作流程、介面與反應速度與原版一致，並透過非同步連線池與串流快取控制消除記憶體洩漏風險。
2. **微核心＋外掛熱插拔（Hot-Reload）**：所有功能模組皆封裝為獨立外掛（`cogs/`），支援不停機動態載入、卸載與更新，單一模組維護絕不影響主程式運行。
3. **雙層職責劃分與動態授權（RBAC）**：
   * **職責隔離**：將管理體系劃分為負責底層安全核定的 `Core Administrator DC` 與負責日常執行的 `Server Bot Mod`，杜絕單一帳號遭盜用或私相授受的風險。
   * **動態指令授權與雙人複核**：指令使用權的分配均納入動態 RBAC 資料庫管理，任何權限變更提案皆須經由 `Core Administrator DC` 在 Discord 客戶端內點擊核定確認後，方才正式寫入資料庫生效。

## 🚀 快速開始

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .exampleenv .env
python main.py
```

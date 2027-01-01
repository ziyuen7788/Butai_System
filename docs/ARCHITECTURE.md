# 系統架構與演進藍圖（ARCHITECTURE）

本文件說明 `ButaiDCBot` 的現況架構、目標演進架構、模組依賴邊界、核心業務流程以及已知設計限制，作為 Lead Maintainer 與 Contributors 開發與審查的統一技術依據。

---

## 1. 系統邊界

`ButaiDCBot` 是為大型公共討論社群（「鍵政大舞台」）設計的模組化 Discord 治理機器人，由以下外部系統與內部模組構成：

- **外部互動端**：Discord Gateway / REST API（斜線指令、持久化按鈕與選單、論壇討論串與語音事件）。
- **持久化層**：PostgreSQL（透過 `asyncpg` 連線池管理 RBAC 權限、審計日誌、選舉與匿名選票、入群階梯審核、黏著身分組、工單、積分與迎新資料）。
- **快取與分散式協調層**：Redis（儲存 RBAC 授權熱快取、防刷分冷卻鍵與分散式鎖；未啟用或斷線時自動降級為 PostgreSQL 顧問鎖與本地記憶體 TTL）。
- **外部推論服務**：OpenAI 相容 LLM API（供 `ai_moderator` 執行語意風險評估，未設定金鑰時處於靜默待命模式）。

---

## 2. 現況架構圖

目前系統採用「微核心（`main.py` + `core/`）＋ 可熱插拔外掛（`cogs/`）＋ 純邏輯服務（`services/`）」的架構：

```text
                           ┌──────────────────────────┐
                           │ Discord 客戶端 / Gateway │
                           │ slash / button / event   │
                           └─────────────┬────────────┘
                                         │
┌────────────────────────────────────────▼─────────────────────────────────────┐
│ cogs/  （17 個 Cog）                                                         │
│ command｜View｜listener｜background task｜embed                             │
│ 承擔：Discord 適配、業務規則編排、資料驗證、SQL 交易、授權與日誌呼叫            │
└──┬───────────────┬────────────────┬───────────────┬───────────────┬──────────┘
   │               │                │               │               │
   ▼               ▼                ▼               ▼               ▼
 core/guards   core/redis_lock   services/ (4)   core/log_hub   core/response
 RBAC 與       混合鎖            純邏輯          集中日誌入口   SafeResponse
 Core Admin     │                 │
                ├─ Redis          └─ election_logic, points_logic
                └─ PostgreSQL        snowflake_math, ticket_rules
   │
   ▼
 rbac_* tables 與其他 schema tables
        ▲
        │ asyncpg / Redis
        │
┌───────┴──────────────────────────────────────────────────────────────────────┐
│ main.py（Composition Root，啟動與組合根）                                    │
│ env → ELECTION_HMAC_SECRET → asyncpg pool → 全部 schemas 自動執行             │
│ → Redis → HybridLockManager → load cogs → sync commands                      │
└──────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. 目標演進架構圖（四層單向依賴）

隨著功能模組持續擴充（如頻道治理、語音執法、禁言處分與委派權限），系統的演進目標是將責任逐步拆分為四層：

```text
                           ┌──────────────────────────┐
                           │ Discord API / Gateway    │
                           └─────────────┬────────────┘
                                         │
┌────────────────────────────────────────▼─────────────────────────────────────┐
│ cogs/ ── Interface / Adapter 層                                              │
│ commands｜Views｜listeners｜embeds｜Discord 權限讀取                         │
│ 只負責：解析互動 → 呼叫 application → 呈現結果                                │
└────────────────────────────────────────┬─────────────────────────────────────┘
                                         │
┌────────────────────────────────────────▼─────────────────────────────────────┐
│ application/ ── Use Case 層（目標演進層，視複雜度逐步引入）                   │
│ 投票、報名、結算、處分、核定與跨表交易編排（不 import discord）               │
└───────────────┬─────────────────────────────────────────┬────────────────────┘
                │                                         │
                ▼                                         ▼
┌──────────────────────────────┐          ┌────────────────────────────────────┐
│ services/ ── Domain 層       │          │ repositories/ ── Persistence 層     │
│ 純規則、驗證、計票、政策      │          │ SQL、asyncpg、資料映射              │
│ 僅依賴 Python 標準庫         │          │ 不 import discord                   │
└──────────────┬───────────────┘          └────────────────┬───────────────────┘
               │                                         │
               └─────────────────────┬───────────────────┘
                                     ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│ core/ ── Cross-cutting Infrastructure                                        │
│ guards / RBAC、lock、secret、audit、log_hub、response                        │
└────────────────────────────────────────┬─────────────────────────────────────┘
                                         ▼
                  PostgreSQL / Redis / Discord channels / AI API
```

> **演進原則**：目前無需一次性推翻重寫現有 17 個 Cog；每次新增功能或重構高變動模組時，優先將可獨立測試的規則抽入 `services/`，並逐步將跨表交易與 SQL 查詢抽離，最終以 `application/` 作為聯結層。

---

## 4. 依賴規則與過渡期例外

目標架構的依賴方向是：

**`cogs/ → application/ → services/ / repositories/ → core/ → 外部系統`**

| 目錄層級 | 允許依賴 | 嚴格禁止 |
| :--- | :--- | :--- |
| **`cogs/`**（Interface） | `application/`、`core/`（Discord 相關基礎設施）、`discord` | 直接 `import services/` 或 `repositories/`；互相 `import` 其他 Cog；寫死個人 ID 或硬編碼頻道 ID |
| **`application/`**（目標 Use Case 層） | `services/`、`repositories/`、`core/`（非 Discord 基礎設施） | 匯入 `discord` 型別或操作 UI 元件 |
| **`services/`**（Domain） | Python 標準庫（`math`、`re`、`datetime`、`secrets`、`hashlib` 等） | 匯入 `discord`、`asyncpg`、`redis`、`aiohttp` 或執行任何網路／檔案 I/O |
| **`repositories/`**（目標層） | `asyncpg`、`core/` | 匯入 `discord` 或處理訊息回覆 |
| **`core/`**（Cross-cutting） | `discord`、`asyncpg`、`redis`、Python 標準庫 | 反向匯入 `cogs/`、`application/` 或 `services/` |
| **`main.py`** | 負責啟動初始化、組裝依賴與掛載外掛（Composition Root） | 包含具體業務邏輯或指令實作 |

### 過渡期暫時例外（現況債務，不是目標架構）

以下情況目前仍存在，屬遷移期間的暫時例外；**新功能不得再沿用**，並應在修改相關模組時逐步收斂：

1. **Cog 直接 import `services/`**：例如選舉、積分、Snowflake 與工單規則目前由 Cog 直接呼叫。目標是由 `application/` 呼叫 `services/`，Cog 只呼叫 `application/`。
2. **Cog 直接使用 `bot.db`／SQL 與 `bot.redis`**：目前多數資料存取仍寫在 Cog 中。目標是由 `repositories/` 集中資料存取，並由 `application/` 組合交易。
3. **View 透過 `get_cog("...")` 取得 Cog**：目前部分 View 以字串名稱查找所屬 Cog。目標是透過 `application/` 提供的服務或明確依賴注入取得能力，不依賴 Cog 名稱。
4. **`application/` 與 `repositories/` 尚未建立**：目前多數流程仍直接在 Cog 中編排；這些目錄只是已定義的演進目標，不代表已存在。
5. **部分日誌路徑直接 `channel.send()`**：詳見第 7 節；接手相關模組時應改用 `LogHub`，而不是新增直接發送。

Lead Maintainer 若要特許新的例外，必須在 Pull Request 中明確標明原因、範圍與預計移除時間；未標明的直接依賴應視為架構違規。

---

## 5. 核心業務流程

### 5.1 論壇階梯審核與結算（Onboarding）
1. 新成員進群觸發 `on_member_join`：若無黏著身分組快照，自動賦予默認臨時身分組。
2. 成員於指定論壇發帖觸發 `on_thread_create`：建立 `PENDING` 申請紀錄、設定截止期限並掛載持久化審核按鈕。
3. 審核員點擊「通過／拒絕」時，透過 `HybridLockManager` 鎖定 `onboard_app:{app_id}` 更新淨票數（允許負數淨票，期限屆滿前不提前核定）。
4. 期限屆滿（背景巡檢）或管理員執行 `/onboarding_file` 時，先執行成員身分組頒發／移除，確認成功後寫入 `APPROVED` / `EXPIRED`（若頒發失敗則標記 `ROLE_FAILED` 供 `/onboarding_retry` 補發）。

### 5.2 假名制選舉與開票（Election）
1. 建立選舉草稿（`DRAFT`）後，透過論壇標籤自動登記或選務手動提名（單場上限 25 位候選人）。
2. `/election_start` 先於論壇建立投票所貼文與投票箱面板（失敗則自動刪除孤立貼文），全部成功後才寫入 `ACTIVE` 狀態。
3. 選民投票時以 `ELECTION_HMAC_SECRET` 計算 `voter_hash`，將「已投票名冊（`election_voter_records`）」與「假名選票（`election_ballots`）」分表寫入同一個資料庫交易，支援改票與候選人退選自動退票。
4. 到期或 `/election_file` 結算時，依得票排序與隨機抽籤決定當選名單、頒發身分組、更新開票進度條並記錄任何頒發失敗明細。

### 5.3 RBAC 動態授權與審計閉環
1. `/rbac propose` 寫入 `PENDING` 提案，若覆寫既有 `ACTIVE` 授權則立即清除 Redis 快取，並寫入 `PROPOSE` 審計紀錄。
2. `Core Administrator DC` 點擊核定後更新為 `ACTIVE`、清除快取並寫入 `APPROVE` 審計紀錄；點擊駁回則刪除提案並寫入 `REJECT` 審計紀錄。
3. `/rbac revoke` 與 `/config_status` 一鍵重設即時刪除權限、清除快取，並寫入 `REVOKE` / `RESET` 審計紀錄。

---

## 6. 三層權限模型

系統依照操作影響範圍採用三層權限判定機制（詳見 `CONTRIBUTING.md` 與 `docs/MAINTAINER_GUIDE.md`）：

1. **全域管理指令（RBAC + Core Admin）**：掛載 `@require_rbac("<葉節點指令名稱>")` 或 `@require_core_admin()`。`Core Administrator DC`（含具備原生 `Administrator` 權限之角色）為最高權力層；一般身分組須經資料庫 `ACTIVE` 授權方可執行。
2. **頻道級治理指令（Discord 原生頻道覆寫）**：如 `/channel_delete_msg`、`/channel_select_delete`，直接檢查執行者在目標頻道的 `Channel Overwrites` 是否具備 `Manage Messages` 權限。
3. **公開唯讀查詢指令**：如 `/config_status`、`/help`、`/ping`、`/points`、`/back_to_top`、`/election_list`、`/sticky_inspect`，開放全服檢視；內部破壞性互動元件（如配置重設選單）於回調層強制驗證 `Core Administrator DC`。

---

## 7. 資料模型、Migration 與日誌規範

- **Schema 管理**：所有建表語句存放於 `schemas/01_*.sql` 至 `schemas/21_*.sql`，由 `main.py` 啟動時依檔名順序自動執行（使用 `CREATE TABLE IF NOT EXISTS` 與 `ADD COLUMN IF NOT EXISTS` 降低重複執行風險）。
- **資料遷移**：涉及既有資料轉換的升級（如 `core/rbac_migrations.py`）必須透過 `rbac_key_migrations` 記錄執行狀態以確保只執行一次，且所有變動必須寫入對應審計表。
- **日誌分發的目標與現況**：目標上，所有跨頻道日誌與執法紀錄統一透過 `core/log_hub.py`（`LogHub.send`）發送至對應專責頻道（`LOG_EXECUTION_ID`、`LOG_ROLES_ID`、`LOG_MEMBER_ID`、`LOG_EVENTS_ID`、`LOG_THREAD_ID`、`LOG_FINANCIAL_ID`），並無條件同步抄送一份至 `LOG_AUDIT_ID`。**目前仍有部分模組直接呼叫 `channel.send()` 發送日誌或通知**（例如 economy、batch_governance、config_viewer、ai_moderator、system_admin 的部分路徑），這些屬待收斂的過渡狀況；新程式不得新增直接跨頻道日誌發送。

---

## 8. 已知限制與設計取捨

1. **選舉假名制邊界**：選票採用受控假名制以支援改票與退選退票，並非密碼學完全匿名；持有 `ELECTION_HMAC_SECRET` 與資料庫讀取權限者仍可關聯選民（詳見 `docs/ELECTION_PRIVACY.md`）。
2. **單場選舉候選人上限**：受限於 Discord `SelectMenu` 單次最多 25 個選項的 API 限制，單場選舉最多登記 25 位候選人。
3. **無 Redis 降級模式**：未配置 `REDIS_URL` 時，分散式鎖自動降級為 PostgreSQL `pg_try_advisory_lock`，防洗版冷卻降級為單進程本地記憶體 TTL（多實例橫向擴展時建議啟用 Redis）。
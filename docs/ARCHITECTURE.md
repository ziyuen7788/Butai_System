# 系統架構與設計藍圖（ARCHITECTURE）

本文件說明 `ButaiDCBot` 的系統架構、模組依賴邊界、核心業務流程以及已知設計限制，作為 Lead Maintainer 與 Contributors 開發與審查的統一技術依據。

---

## 1. 系統邊界

`ButaiDCBot` 是為大型公共討論社群（「鍵政大舞台」）設計的模組化 Discord 治理機器人，由以下外部系統與內部模組構成：

- **外部互動端**：Discord Gateway / REST API（斜線指令、持久化按鈕與選單、論壇討論串與語音事件）。
- **持久化層**：PostgreSQL（透過 `asyncpg` 連線池管理 RBAC 權限、審計日誌、選舉與匿名選票、入群階梯審核、黏著身分組、工單、積分與迎新資料）。
- **快取與分散式協調層**：Redis（儲存 RBAC 授權熱快取、防刷分冷卻鍵與分散式鎖；未啟用或斷線時自動降級為 PostgreSQL 顧問鎖與本地記憶體 TTL）。
- **外部推論服務**：OpenAI 相容 LLM API（供 `ai_moderator` 執行語意風險評估，未設定金鑰時處於靜默待命模式）。

---

## 2. 系統架構圖

本專案採用「微核心（`main.py` + `core/`）＋ 可熱插拔外掛（`cogs/`）＋ 純邏輯服務（`services/`）」的架構：

```mermaid
flowchart TB
    subgraph EXT["外部系統"]
        D["Discord Gateway / REST API"]
        PG[("PostgreSQL")]
        RD[("Redis")]
        LLM["OpenAI 相容 LLM API"]
    end

    subgraph APP["ButaiDCBot"]
        MAIN["main.py<br/>Composition Root"]
        SCHEMAS["schemas/<br/>資料庫 migration"]

        subgraph COGS["cogs/（Discord 介面與流程編排）"]
            CMD["斜線指令"]
            UI["Views｜按鈕｜選單"]
            EVT["事件監聽"]
            TASK["背景排程"]
        end

        subgraph SERVICES["services/（純商業規則）"]
            S1["election_logic"]
            S2["points_logic"]
            S3["snowflake_math"]
            S4["ticket_rules"]
        end

        subgraph CORE["core/（跨模組基礎設施）"]
            G["guards / RBAC"]
            L["redis_lock"]
            R["response"]
            LH["log_hub"]
            AUD["rbac_audit"]
            MIG["rbac_migrations"]
            SEC["election_secret"]
        end
    end

    D --> CMD
    D --> UI
    D --> EVT
    D --> TASK

    MAIN --> COGS
    MAIN --> CORE
    MAIN --> SCHEMAS
    MAIN --> PG
    MAIN --> RD

    COGS --> SERVICES
    COGS --> CORE
    COGS --> PG
    COGS --> RD
    COGS --> LLM

    CORE --> PG
    CORE --> RD
    CORE --> D
```

---

## 3. 分層責任與依賴規則

**本專案由 `cogs/`、`services/` 與 `core/` 三個主要程式層組成。** `cogs/` 負責 Discord 介面與流程編排；`services/` 保存可獨立測試的純商業規則；`core/` 提供權限、鎖、密鑰、審計、日誌與 migration 等跨模組基礎設施。

```mermaid
flowchart LR
    subgraph CONTRIB["Contributors 可修改"]
        COGS["cogs/<br/>Discord 介面與流程編排<br/>可 import discord"]
        SERVICES["services/<br/>純商業規則<br/>只依賴 Python 標準庫"]
        TESTS["tests/<br/>對應測試"]
        DOCS["docs/<br/>相關文件"]
    end

    subgraph LEAD["Lead Maintainer 管理"]
        MAIN["main.py<br/>啟動與組裝"]
        CORE["core/<br/>guards、鎖、密鑰、審計、日誌"]
        SCHEMAS["schemas/<br/>資料庫 migration"]
    end

    subgraph EXT["外部系統"]
        D["Discord API"]
        DB[("PostgreSQL")]
        RD[("Redis")]
        AI["LLM API"]
    end

    COGS --> SERVICES
    COGS --> CORE
    COGS --> D
    COGS --> DB
    COGS --> RD
    COGS --> AI

    MAIN --> COGS
    MAIN --> CORE
    MAIN --> SCHEMAS

    CORE --> D
    CORE --> DB
    CORE --> RD

    TESTS -. 測試 .-> COGS
    TESTS -. 測試 .-> SERVICES
    DOCS -. 說明 .-> COGS
```

**Contributors 的修改範圍如下：** Contributors 的產品程式碼修改以 `cogs/` 與 `services/` 為限；與該功能直接相關的 `tests/`、`docs/` 可一併提交。`schemas/`、`main.py`、`core/`、`cogs/system_admin.py` 與 `requirements.txt` 由 Lead Maintainer 管理，Contributors 不應自行修改。

**Discord 的依賴邊界如下：** 在 Contributors 可修改的程式碼範圍內，只有 `cogs/` 可以 import Discord 相關套件；`services/` 不得 import `discord`、`asyncpg`、`redis` 或 `aiohttp`。`main.py` 與 `core/` 屬 Lead Maintainer 的啟動與 Discord 基礎設施，可以使用 Discord 型別；這項基礎設施例外不屬於 Contributors 的業務程式碼範圍。

**Cog 可以直接使用 `services/`、`bot.db` 與 `bot.redis`。** Cog 在單一流程中編排 Discord 互動、業務規則與資料庫交易，是本專案的既定設計；不需要另外建立額外的分層目錄。可獨立測試的規則應放入 `services/`，Discord 介面與流程編排留在 `cogs/`。

**Cog 之間不得互相 import。** 跨模組功能應透過 `services/`、`core/` 或 `bot.dispatch()` 協作。目前少數 View 透過 `get_cog("...")` 取得所屬 Cog；這屬於目前的實作方式，重構時可改為依賴注入，但不改變本專案的分層模型。

---

## 4. 核心業務流程

```mermaid
sequenceDiagram
    actor User as Discord 使用者
    participant D as Discord
    participant Cog as cogs/ Cog
    participant Guard as core/guards
    participant Cache as Redis
    participant DB as PostgreSQL
    participant Svc as services/
    participant Log as core/log_hub

    User->>D: 執行斜線指令
    D->>Cog: Interaction
    Cog->>Guard: require_rbac("指令鍵")
    alt Redis 有快取
        Guard->>Cache: GET rbac:active:{guild}:{key}
        Cache-->>Guard: allowed role IDs
    else 快取未命中
        Guard->>DB: SELECT rbac_permissions WHERE status = 'ACTIVE'
        DB-->>Guard: allowed role IDs
        Guard->>Cache: SET cache (TTL 300s)
    end
    Guard-->>Cog: 允許，或 GovernanceAccessError
    Cog->>Svc: 呼叫純規則
    Svc-->>Cog: 計算結果
    Cog->>DB: 交易與查詢
    Cog->>D: 回應 Interaction
    Cog->>Log: LogHub.send(...)
    Log->>D: 發送日誌
```

### 4.1 論壇階梯審核與結算（Onboarding）
1. 新成員進群觸發 `on_member_join`：若無黏著身分組快照，自動賦予默認臨時身分組。
2. 成員於指定論壇發帖觸發 `on_thread_create`：建立 `PENDING` 申請紀錄、設定截止期限並掛載持久化審核按鈕。
3. 審核員點擊「通過／拒絕」時，透過 `HybridLockManager` 鎖定 `onboard_app:{app_id}` 更新淨票數（允許負數淨票，期限屆滿前不提前核定）。
4. 期限屆滿（背景巡檢）或管理員執行 `/onboarding_file` 時，先執行成員身分組頒發／移除，確認成功後寫入 `APPROVED` / `EXPIRED`（若頒發失敗則標記 `ROLE_FAILED` 供 `/onboarding_retry` 補發）。

### 4.2 假名制選舉與開票（Election）
1. 建立選舉草稿（`DRAFT`）後，透過論壇標籤自動登記或選務手動提名（單場上限 25 位候選人）。
2. `/election_start` 先於論壇建立投票所貼文與投票箱面板（失敗則自動刪除孤立貼文），全部成功後才寫入 `ACTIVE` 狀態。
3. 選民投票時以 `ELECTION_HMAC_SECRET` 計算 `voter_hash`，將「已投票名冊（`election_voter_records`）」與「假名選票（`election_ballots`）」分表寫入同一個資料庫交易，支援改票與候選人退選自動退票。
4. 到期或 `/election_file` 結算時，依得票排序與隨機抽籤決定當選名單、頒發身分組、更新開票進度條並記錄任何頒發失敗明細。

### 4.3 RBAC 動態授權與審計閉環
1. `/rbac propose` 寫入 `PENDING` 提案，若覆寫既有 `ACTIVE` 授權則立即清除 Redis 快取，並寫入 `PROPOSE` 審計紀錄。
2. `Core Administrator DC` 點擊核定後更新為 `ACTIVE`、清除快取並寫入 `APPROVE` 審計紀錄；點擊駁回則刪除提案並寫入 `REJECT` 審計紀錄。
3. `/rbac revoke` 與 `/config_status` 一鍵重設即時刪除權限、清除快取，並寫入 `REVOKE` / `RESET` 審計紀錄。

---

## 5. 三層權限模型

系統依照操作影響範圍採用三層權限判定機制（詳見 `CONTRIBUTING.md` 與 `docs/MAINTAINER_GUIDE.md`）：

1. **全域管理指令（RBAC + Core Admin）**：掛載 `@require_rbac("<葉節點指令名稱>")` 或 `@require_core_admin()`。`Core Administrator DC`（含具備原生 `Administrator` 權限之角色）為最高權力層；一般身分組須經資料庫 `ACTIVE` 授權方可執行。
2. **頻道級治理指令（Discord 原生頻道覆寫）**：如 `/channel_delete_msg`、`/channel_select_delete`，直接檢查執行者在目標頻道的 `Channel Overwrites` 是否具備 `Manage Messages` 權限。
3. **公開唯讀查詢指令**：如 `/config_status`、`/help`、`/ping`、`/points`、`/back_to_top`、`/election_list`、`/sticky_inspect`，開放全服檢視；內部破壞性互動元件（如配置重設選單）於回調層強制驗證 `Core Administrator DC`。

---

## 6. 資料模型、Migration 與日誌規範

- **Schema 管理**：所有建表語句存放於 `schemas/01_*.sql` 至 `schemas/21_*.sql`，由 `main.py` 啟動時依檔名順序自動執行（使用 `CREATE TABLE IF NOT EXISTS` 與 `ADD COLUMN IF NOT EXISTS` 降低重複執行風險）。
- **資料遷移**：涉及既有資料轉換的升級（如 `core/rbac_migrations.py`）必須透過 `rbac_key_migrations` 記錄執行狀態以確保只執行一次，且所有變動必須寫入對應審計表。
- **日誌分發的目標與現況**：目標上，所有跨頻道日誌與執法紀錄統一透過 `core/log_hub.py`（`LogHub.send`）發送至對應專責頻道（`LOG_EXECUTION_ID`、`LOG_ROLES_ID`、`LOG_MEMBER_ID`、`LOG_EVENTS_ID`、`LOG_THREAD_ID`、`LOG_FINANCIAL_ID`），並無條件同步抄送一份至 `LOG_AUDIT_ID`。**目前仍有部分模組直接呼叫 `channel.send()` 發送日誌或通知**（例如 economy、batch_governance、config_viewer、ai_moderator、system_admin 的部分路徑），這些屬待收斂的過渡狀況；新程式不得新增直接跨頻道日誌發送。

---

## 7. 已知限制與設計取捨

1. **選舉假名制邊界**：選票採用受控假名制以支援改票與退選退票，並非密碼學完全匿名；持有 `ELECTION_HMAC_SECRET` 與資料庫讀取權限者仍可關聯選民（詳見 `docs/ELECTION_PRIVACY.md`）。
2. **單場選舉候選人上限**：受限於 Discord `SelectMenu` 單次最多 25 個選項的 API 限制，單場選舉最多登記 25 位候選人。
3. **無 Redis 降級模式**：未配置 `REDIS_URL` 時，分散式鎖自動降級為 PostgreSQL `pg_try_advisory_lock`，防洗版冷卻降級為單進程本地記憶體 TTL（多實例橫向擴展時建議啟用 Redis）。
4. **Cog 直接存取資料庫與 Redis**：`cogs/` 直接使用 `bot.db`、SQL 與 `bot.redis` 是本專案的既定設計；`services/` 只負責純規則，不承擔任何資料存取或 Discord 互動。
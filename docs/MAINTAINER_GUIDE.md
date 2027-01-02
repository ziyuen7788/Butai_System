# 維護者指南（MAINTAINER_GUIDE）

本文件說明本專案的開發職位、權限邊界與維運紀律。`Core Administrator DC` 與 `Server Bot Mod` 是 Discord 運行角色，不屬於開發職位，名稱保持不變。

## 角色與分工

本專案由 Lead Maintainer 建立基礎架構，之後以 Contributors 共同參與的模式維護。

- **Lead Maintainer**：負責架構決策、最終合併、正式環境設定、發布與指派 Contributors 的權限，並對外代表專案。
- **Contributors（貢獻者）**：所有其他開發參與者。Contributors 的產品程式碼修改以 `cogs/` 與 `services/` 為限；同一功能的 `tests/` 與 `docs/` 可一併提交。Contributors 可依 Lead Maintainer 指派參與審查，最終合併由 Lead Maintainer 決定。

程式碼與文件以專案名義共同維護，不以個人作者身分歸屬。

## 權限與治理原則

1. **最高權力層**：`Core Administrator DC` 是最高權力層。Core Admin 可以即時撤銷權限；撤銷不需要第二人核定，但必須留下審計紀錄。
2. **以角色為授權主體（三層權限邊界）**：機械人全域管理權限一律以 Discord 身分組（`role_id`）授權，不以個人（`user_id`）授權。其中**頻道級治理指令**（如頻道刪訊）直接採認 Discord 頻道進階權限（`Manage Messages`），**公開唯讀查詢指令**（如 `/config_status`、`/help`）開放全服查詢但內部高危重設元件限定 Core Admin，其餘所有管理指令皆須經 `@require_rbac` 或 `@require_core_admin` 控管。
3. **新增與提升權限**：RBAC 權限的新增與提升必須經 Discord 客戶端內的「核定生效」流程，不得直接手動修改 `rbac_permissions`。
4. **即時失效**：權限狀態變更後，必須立即清除相關 RBAC 快取，不可等待快取逾時。
5. **委派管理（未來擴充原則）**：若未來引入可管理其他身分組機械人權限的職能，該職能本身必須由 Core Admin 核定授予。獲授權角色只能操作比自身最高身分組低的對象，且只能在其被授予的權限範圍內操作，不得藉此擴大自身權限或繞過審計。
6. **可追溯性**：所有權限操作，包括提案、核定、駁回、撤銷、重設與資料遷移，都必須留下可追溯的紀錄。
7. **不可私改**：除經審批的 migration 外，禁止手動修改權限資料表或在程式碼加入個人後門。`main` 分支應開啟保護，這項規則同樣適用於 Lead Maintainer。

## 核心與變更紀律

1. 修改 `core/` 時必須保持向後相容，修改後必須執行 `pytest tests/test_resilience.py`。
2. 修改 `core/`、`services/` 或 `main.py` 後必須整機重啟，不可只使用 `/reload`。
3. 不得寫死個人 Discord ID；需要固定識別時使用環境變數或資料庫設定。
4. 資料庫升級採用只增不減（Additive-Only）的新增 `.sql` migration，不得以破壞性方式覆寫既有資料。
5. 正式環境與測試環境必須使用不同的 Discord Token 與資料庫；密鑰只存放在部署環境，不得提交至版本控制。

## 責任分層

- `cogs/`：Discord 指令、UI、事件監聽、embed、權限互動與資料庫流程編排；可 import `services/`、`core/` 與 `discord`。
- `services/`：可獨立測試的純商業規則，不得 import `discord`、`asyncpg`、`redis`，也不進行網絡呼叫。
- `core/`：跨模組基礎設施，例如 guards、鎖、密鑰、RBAC migration 與 logging；可使用 Discord、PostgreSQL 與 Redis 型別。

## Pull Request 審查檢查清單

- 未修改由 Lead Maintainer 管理的路徑，或已取得 Lead Maintainer 明確同意。
- 沒有寫死個人 ID、憑證或密鑰。
- 管理指令已使用正確的 `@require_rbac` 葉節點指令名稱。
- 權限變更後有清除相關快取。
- 高併發按鈕有加鎖，批次流程有節流。
- 已附上 `pytest` 結果，且全部通過。
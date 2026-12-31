# 總長自我開發與維運憲章 (MAINTAINER_GUIDE)

1. **自我限權鐵律**：所有權限變更必須走 Discord 客戶端內 `[核定生效]` 按鈕程序，嚴禁手動修改資料庫 `rbac_permissions` 或在程式碼加入個人後門；對自己同樣開啟 `main` 分支保護。
2. **微核心修改紀律**：修改 `core/` 必須保持向後相容、修改後必跑 `pytest tests/test_resilience.py`；修改 `core/`、`services/` 或 `main.py` 後必須整機重啟（不可僅用 `/reload`）。
3. **雙環境物理隔離**：嚴格區分測試機（Dev）與正式機（Prod）的 Token 與資料庫；資料庫升級採用只增不減（Additive-Only）的新增 `.sql` 遷移檔方式。
4. **審查協作者 PR 黃金檢查法**：檢查異動清單未觸及紅燈區 -> 掃描無寫死 17-19 位數字 ID -> 核對 `@require_rbac` 裝飾器 -> 查驗節流與測試通過紀錄。

# 貢獻指南（CONTRIBUTING）

本文件說明 Contributors 參與本專案的方式。使用 AI 輔助開發時，請先閱讀本文件與 `README.md`。

## 角色

本專案由 Lead Maintainer 維護，所有其他開發參與者統稱 **Contributors（貢獻者）**。Contributors 透過 Pull Request、Issue、文件與測試參與；程式碼與文件以專案名義共同維護，不以個人作者身分標示。Contributors 可依 Lead Maintainer 指派進行審查，最終合併由 Lead Maintainer 決定。

## 檔案異動邊界

- **主要程式碼範圍**：`cogs/` 與 `services/`。Contributors 的產品程式碼修改以這兩個目錄為限。
- **配套修改**：與該功能直接相關的 `tests/` 與 `docs/` 可在同一個 Pull Request 中一併更新。
- **由 Lead Maintainer 管理的路徑**：`schemas/`、`main.py`、`core/`、`cogs/system_admin.py`、`requirements.txt`。Contributors 不應自行修改；如確有需要，請先開 Issue 或在 Draft PR 中討論，由 Lead Maintainer 實作或明確同意後才可變更。

## 程式碼設計規則

1. **三層權限制度與動態 RBAC**：不得寫死身分組或使用者 ID。全系統管理指令依適用範圍分為三類：
   - **全伺服器管理指令**：一律掛載 `@require_rbac("<葉節點指令名稱>")`（例如 `@require_rbac("election_start")`）或 `@require_core_admin()`；鍵值不得使用父層、群組名稱、自訂別名或個人 ID。
   - **頻道層級治理指令（明確豁免 RBAC 表）**：如 `/channel_delete_msg`、`/channel_select_delete`，直接對齊 Discord 頻道進階權限覆寫（Channel Overwrites 中的 `Manage Messages`）進行頻道級判定，不額外受限於全域 RBAC 表。
   - **公開／唯讀查詢指令（明確豁免 RBAC 表）**：如 `/config_status`、`/help`、`/ping`、`/points`、`/back_to_top`、`/election_list`、`/sticky_inspect`，允許全服成員查詢；若內含破壞性互動元件（如 `/config_status` 的一鍵重設選單），須在互動回調中強制驗證 `Core Administrator DC`。
2. **高併發按鈕加鎖**：涉及投票、登記或狀態變更的按鈕必須使用 `async with interaction.client.lock.acquire(...)` 防止連點。
3. **外掛零耦合**：`cogs/` 之間不得互相 `import`；跨模組連動優先透過 `services/`、`core/` 或 `bot.dispatch()`，不得依賴其他 cog 的內部實作。
4. **分層純淨化**：`services/` 只能放純函式與商業規則，不得 `import discord`、`asyncpg`、`redis`，也不得進行網絡 I/O。在 Contributors 可修改的程式碼範圍內，只有 `cogs/` 可以 import Discord；`main.py` 與 `core/` 屬 Lead Maintainer 的啟動及基礎設施範圍，可以使用 Discord 型別。
5. **防風控與記憶體安全**：回覆與私信統一使用 `SafeResponse`；批次操作必須使用串流與節流，不得將大量訊息存入全域列表。

## 提交與審查

- Contributors 以 Pull Request 提交，並簡要說明動機、變更範圍與測試結果。
- PR 應拆分為可獨立審查的小變更；不相關的修改不要放在同一個 PR。
- Pull Request 必須通過 CI 測試，並由 Lead Maintainer 或受指派的 Contributors 審查；最終合併由 Lead Maintainer 決定。
- 若修改涉及權限、密鑰或資料遷移，審查時必須確認已留下審計紀錄，並已清除相關快取。
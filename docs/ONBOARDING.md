# 貢獻者入門指南（ONBOARDING）

本文件協助新加入的 Contributors 在最短時間內理解本專案、完成環境設定並提交第一個 Pull Request。

## 1. 你的角色

本專案由 Lead Maintainer 維護。所有其他開發參與者統稱 **Contributors（貢獻者）**。Contributors 以 `cogs/` 與 `services/` 的程式碼修改為主，並可為同一功能更新相關的 `tests/` 與 `docs/`；程式碼與文件以專案名義共同維護，不以個人作者身分標示。最終合併由 Lead Maintainer 決定。

## 2. 第一天閱讀順序

1. `README.md`：專案用途、快速開始與文件導覽。
2. `CONTRIBUTING.md`：檔案邊界、程式規則與提交流程。
3. `docs/ARCHITECTURE.md`：目前架構、分層依賴規則與核心流程。
4. `docs/MAINTAINER_GUIDE.md`：權限與治理原則。
5. 涉及選舉功能時，再閱讀 `docs/ELECTION_PRIVACY.md`。

## 3. 專案架構速覽

- `cogs/`：Discord 指令、View、事件監聽、embed 與背景排程；屬於 Discord 適配與流程編排層。
- `services/`：純商業規則，不 import `discord`、`asyncpg`、`redis`，亦不進行網絡 I/O。
- `core/`：權限守門、鎖、密鑰、審計、日誌與 migration 等跨模組基礎設施。
- `schemas/`：按編號執行的資料庫 migration。
- `tests/`：pytest 測試；目前單元測試主要使用假 DB／Redis，不需要連接正式環境。

在 Contributors 可修改的程式碼範圍內，只有 `cogs/` 可以 import Discord；`services/` 必須保持純邏輯。`main.py` 與 `core/` 屬 Lead Maintainer 的基礎設施，會使用 Discord 型別，這不屬於 Contributors 的程式碼範圍。

## 4. 本地環境

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .exampleenv .env
pytest -q
```

測試一般不需要連接正式資料庫或正式 Discord；如需實際啟動機器人，才需要在 `.env` 填入 Discord Token、資料庫與 Redis 設定。`ELECTION_HMAC_SECRET` 是啟動必要變數，不得使用公開範例值或提交到版本控制。

## 5. 你可以修改的地方

- `cogs/`：新增或修改功能模組。
- `services/`：新增純商業規則。
- `tests/`：為同一功能的修改新增或補強測試。
- `docs/` 與文件：同步修正相關說明。

## 6. 由 Lead Maintainer 管理的路徑

以下路徑由 Lead Maintainer 管理，Contributors 不應自行修改：

- `main.py`
- `core/`
- `cogs/system_admin.py`
- `schemas/`
- `requirements.txt`

如確有需要，請先開 Issue 或在 Draft PR 中與 Lead Maintainer 討論；由 Lead Maintainer 實作或明確同意後才可變更。`cogs/` 之間不得互相 import，也不得依賴其他 Cog 的內部方法。

## 7. 第一個 PR 建議

第一個 PR 應以低風險、易審查為原則，例如：

- 為現有行為補測試，特別是失敗路徑與邊界條件。
- 修正文件與程式不一致之處。
- 把一個小型純規則由 `cogs/` 抽到 `services/`，並補上單元測試。
- 將現有 Cog 的流程拆出可獨立測試的規則，並保持原有 Discord 介面不變。

第一個 PR 不應直接改動權限模型、正式環境設定、`core/`、`schemas/` 或 `cogs/system_admin.py`。

## 8. 提交與審查流程

1. 先確認 Issue 或需求範圍，再從最新的 `main` 建立分支，例如 `feat/add-test`。
2. 盡早開 Draft PR，說明動機、變更範圍與測試結果。
3. 確保 `pytest` 全部通過，並確認沒有修改受保護路徑。
4. 由 Lead Maintainer 或受指派的 Contributors 審查。
5. 依審查意見修正後，由 Lead Maintainer 合併。

## 9. 完成標準（Definition of Done）

- 有測試覆蓋新增或修改的行為。
- 沒有寫死個人 ID、憑證、密鑰或頻道 ID。
- 沒有修改由 Lead Maintainer 管理的路徑。
- 涉及權限或資料變更時，已留下審計紀錄並在需要時清除相關快取。
- PR 說明清楚，變更範圍可以獨立審查。
- 已在本地執行測試，並在 PR 中附上結果。

## 10. 安全邊界

- 不得分享 Token、密鑰或正式資料庫憑證。
- 不得直接修改 `rbac_permissions` 或其他權限資料；權限操作使用既有流程。
- 不得繞過 RBAC、Core Admin 或頻道權限檢查。
- 不得把任何人的權限改為以個人 `user_id` 授權；機械人權限以 Discord 身分組為單位。
- 如發現安全、權限或資料外洩問題，應立即通知 Lead Maintainer，不要在公開 Issue 中貼出憑證。

## 11. 有問題時怎樣處理

若對需求、權限或架構有疑問，先開 Issue 或在 Draft PR 中提出問題，並附上：

- 你想達成的目標；
- 你已閱讀的文件或已嘗試的做法；
- 相關的日誌、測試結果或錯誤訊息。

不要在公開 Issue 或 PR 中貼出 Token、密鑰、正式資料庫連線字串或私人訊息內容。

## 12. 新人 48 小時檢查清單

- [ ] 已閱讀 `README.md`、`CONTRIBUTING.md` 與 `docs/ARCHITECTURE.md`。
- [ ] 已建立本地虛擬環境並成功執行 `pytest -q`。
- [ ] 已了解 `cogs/`、`services/`、`core/`、`schemas/` 與 `tests/` 的分工。
- [ ] 已確認哪些路徑由 Lead Maintainer 管理。
- [ ] 已選定一個低風險的第一個 Issue 或 PR。
- [ ] 已知道遇到權限、安全或架構問題時要找 Lead Maintainer。
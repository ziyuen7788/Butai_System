# 協作者開發與功能提交流程規範 (CONTRIBUTING)

**⚠️ 重要提示：若你使用 AI 輔助寫程式，請務必先將本文件與 `README.md` 完整餵給 AI 閱讀。違反以下紅線的 PR 將直接退回不予合併。**

## 一、 檔案異動邊界
* **✅ 綠燈區（允許新增與修改）**：`cogs/` 新增外掛、`services/` 新增純邏輯、`schemas/` 新增獨立資料表、`tests/` 新增測試。
* **⛔ 紅燈區（嚴禁修改）**：`main.py`、`core/`、`cogs/system_admin.py`、`schemas/01_rbac.sql`、`requirements.txt`。

## 二、 程式碼設計 5 大鐵律
1. **權限接入動態 RBAC**：嚴禁寫死任何身分組或使用者 ID，所有管理指令必須掛載 `@require_rbac("指令名稱")`。
2. **高併發按鈕加鎖**：凡涉及投票、登記或狀態變更的按鈕，必須使用 `async with interaction.client.lock.acquire(...)` 防連點。
3. **外掛模組零耦合**：`cogs/` 之間嚴禁互相 `import`，跨模組連動一律透過 `bot.dispatch()` 廣播。
4. **商業邏輯純淨化**：`services/` 內嚴禁 `import discord`，僅限使用純基礎型別。
5. **防風控與記憶體安全**：回覆與私信統一使用 `SafeResponse`；批次操作必須使用串流與節流，嚴禁將大量訊息存入全域列表。

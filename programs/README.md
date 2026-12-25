# 現行程式與一鍵入口

`D:\stock\programs` 只放目前仍受支援的入口、程式、測試、設定與程式文件。正式
行情、模型、輸出與報告由各自的 canonical owner 管理，不因清理而在這裡建立複本。

## 一般使用者選單

雙擊：

```text
D:\stock\programs\STOCK_TOOLS.cmd
```

選單目前的責任如下：

| 選項 | 實際目標 | 性質 |
|---|---|---|
| `N` | `D:\stock\TWNextDayTop10\RUN_TOP10.cmd` | 次日 Top10（H1 預設開盤前版，C0 備援） |
| `1` | `D:\MIX All\02_MIX_ALL正式報告.cmd` | MIX 全市場正式分析 |
| `2` | `single_stock_analysis\tools\RUN_SINGLE_STOCK_3M_ANALYSIS.cmd` | D-stock 單股 H63 三個月相對強弱（U7，ADR-0009） |
| `3` | `single_stock_analysis\tools\RUN_SINGLE_STOCK_TOMORROW_OPEN.cmd` | D-stock 單股 H1 收盤估計（預設開盤前版，C0 備援） |
| `A` | `D:\TWStockData\services\market_update\一鍵更新.cmd` | Central owner 手動更新，會連網寫入 |
| `S` | `D:\TWStockData\services\workflow_scheduler\RUN_WORKFLOW_SCHEDULER.cmd` | 舊版 v1 工作流（Central→MIX→三竹）；現行每日流程是 Windows 工作排程，定義在 `shared\preopen_schedule` 與 `shared\h63_xs_schedule` |
| `T1`／`T2` | `telegram_report_delivery\RUN_COMMAND_BOT.cmd`／`CHECK_COMMAND_BOT_STATUS.cmd` | Bot 啟動／狀態 |
| `T3`／`T4` | `telegram_report_delivery\RUN_SEND_MIX_REPORT.cmd`／`SHOW_MIX_WEEKDAY_0800_TASK.cmd` | MIX 傳送／排程唯讀檢查 |
| `6` | `cross_system_validation\RUN_ACCEPTANCE_CHECKS.cmd --structure-only` | 跨系統唯讀驗收（Central 目前資料、MIX、單股、Telegram、排程），不寫檔 |
| `7`／`8` | `VERIFY_RUNTIME_DATA_PATHS.cmd`／`VERIFY_STABLE_PROGRAM_PATHS.cmd` | 共用資料路徑／固定程式路徑驗證 |
| `V1`／`V3` | `D:\TWStockData\services\market_update\market_update.cmd verify`／`VERIFY_MARKET_UPDATE.cmd` | Central owner 的唯讀驗證：目前正式資料／runtime、quota 與環境契約 |
| `9` | `RUN_ALL_TESTS.cmd` | 保留程式與支援契約測試 |
| `M1`（`E` 相同） | `environment_setup\STOCK_SETUP_MANAGER.cmd` | 環境安裝與修復選單 |
| `P` | 不執行其他程式 | 顯示固定入口、pointer 與報告路徑是否存在 |
| `Q` | 不執行其他程式 | 離開選單 |

選單會先檢查目標與工作目錄；找不到目標時停止並顯示實際路徑。`A` 與 `S` 是外部
owner 的入口，D-stock 不複製它們。`N` 的目標位於 `programs` 之外的
`D:\stock\TWNextDayTop10`。

## 目前資料夾

| 資料夾 | 責任 | 主要入口 |
|---|---|---|
| `single_stock_analysis` | 個股 H1 收盤估計與 H63 三個月相對強弱報告、測試 | `1_執行個股分析與產生報告.cmd`、`tools\RUN_*.cmd` |
| `telegram_report_delivery` | Telegram 個股 Bot、MIX 報告傳送、服務與排程定義 | `RUN_COMMAND_BOT.cmd`、`RUN_SEND_MIX_REPORT.cmd` |
| `shared` | 共用路徑、中央資料讀取、來源介面、環境偵測，以及 C0 共用模型、開盤前版 H1 模型（ADR-0008）與 H63 U7 模型（ADR-0009） | `CHECK_ENV.cmd`、`find_python.cmd`、`RUN_PREOPEN_DAILY.cmd`、`RUN_H63_XS_DAILY.cmd` |
| `shared_data_management` | 共用資料路徑驗證；歷史基準與舊版 v1 receipt 的稽核工具 | `VERIFY_SHARED_REFERENCE_DATA.ps1` |
| `environment_setup` | Python 與 Windows 環境；外部 GitHub 研究來源分類說明（不下載） | `STOCK_SETUP_MANAGER.cmd` |
| `cross_system_validation` | 跨系統唯讀 acceptance source／contract checks | `RUN_ACCEPTANCE_CHECKS.cmd` |
| `maintenance` | 清理計畫、schema 與受控維護工具 | `PLAN_CLEANUP.ps1`、`APPLY_CLEANUP.ps1` |

根層驗證與工具入口為 `VERIFY_RUNTIME_DATA_PATHS.cmd`、
`VERIFY_STABLE_PROGRAM_PATHS.cmd`、`VALIDATE_MARKET_DATA_QUALITY.cmd` 與
`RUN_ALL_TESTS.cmd`。現行程式及測試路徑只登錄於 `STABLE_PROGRAM_PATHS.txt`。

`programs` 之外另有 `D:\stock\TWNextDayTop10`（次日 Top10），一鍵入口為根目錄
`一鍵次日Top10.cmd`。它不登錄於 `STABLE_PROGRAM_PATHS.txt`（清單只登錄
`programs\` 路徑，驗證器的未登錄檢查只掃描 `programs\`；命名與路徑長度規則仍涵蓋
`TWNextDayTop10`）。`TWNextDayTop10\tests` 由 `RUN_ALL_TESTS.cmd` 以根 `.venv` 執行。

## 資料與環境邊界

- 正式共用行情唯一位於 `D:\TWStockData\shared_market_data`；設定登錄表是
  `D:\stock\config\shared_data_paths.json`。
- 報告集中在 `D:\TWStockData\report`：個股在 `個股分析\c0`，Telegram 個股查詢在
  `Telegram個股`，次日 Top10 在 `次日Top10`，MIX 在 `MIX`。個股的快取與狀態位於
  `D:\TWStockData\program_data\dstock_single`；MIX 程式與模型位於 `D:\MIX All`／其中央
  program-data。
- 開盤前版 H1 的模型指標、快照與前瞻帳冊位於
  `D:\TWStockData\program_data\stock_daily_preopen`；
  H63 U7 的模型指標、快照與前瞻紀錄位於 `D:\TWStockData\program_data\stock_h63_xs`。
- `environment_setup` 管理 `D:\stock\.venv` 與 Windows 使用者環境變數，不 clone 或
  更新 `D:\stock\GitHub\repos`。根 `.venv` 仍由執行中的 Telegram 服務直接使用，
  不能刪除或搬移。`TWNextDayTop10` 使用自己的 `TWNextDayTop10\.venv`，由其
  `SETUP_ENV.cmd` 明確建立，不替換根 `.venv`。
- `GitHub`、`GPTlogic` 僅作外部研究或方法參考，不是正式推薦資料來源。
- `.ENV`、Token、快取、模型、輸出、報告與日誌不得提交 Git；不得為了清理而改動
  `D:\TWStockData`、`D:\MIX All` 或 `D:\stock\GitHub`。

## 退役與歷史內容

`D:\stock\programs\full_market_analysis` 與
`D:\stock\programs\daily_analysis_scheduler` 均已退役且不存在，不能再作為入口。
全市場改由 `D:\MIX All` 負責，現行每日流程由 Windows 工作排程器執行，定義在
`programs\shared\preopen_schedule\PREOPEN_SCHEDULE_DEFINITION.json` 與
`programs\shared\h63_xs_schedule\H63_XS_SCHEDULE_DEFINITION.json`；
`D:\TWStockData\services\workflow_scheduler` 是舊版 v1 工作流。舊的
`programs\shared\UPDATE_GLOBAL_MARKETS.cmd` 已移出現行路徑，也不能重新加入選單或
固定路徑清單。

`D:\stock\logs\daily_analysis_scheduler` 已由 2026-08-30 live observation 確認目錄
不存在；清理前歷史摘要為 40 檔、552,595 bytes（32 log／8 json），過去刪除嘗試曾在
CreateProcess 前被執行政策拒絕。這些摘要不代表目前內容或待辦，也不是現行 scheduler。
`D:\stock\_DELETE_OLD_CONTENT_20260830` 只是歷史隔離區名稱；2026-08-30 live
observation 已確認該路徑不存在，不是入口、資料來源或復原目錄。

2026-08-30 live observation：User PATH 中舊的
`D:\stock\programs\full_market_analysis` segment 已移除 1 筆（35→34），target count
為 0；Machine PATH 未變更，其餘 segment 順序與文字保留。

## 驗證與完成條件

路徑變更後使用 `VERIFY_STABLE_PROGRAM_PATHS.cmd`；共用資料設定變更後使用
`VERIFY_RUNTIME_DATA_PATHS.cmd`。跨系統正式狀態以
`D:\TWStockData\services\acceptance\latest.json` 為準；`blocked`、`fail` 或
缺失時不得宣稱整體分析與發布已完成。

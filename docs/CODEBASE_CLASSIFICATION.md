# D:\stock 程式碼責任分類

本分類以 2026-08-30 工作區實際存在的目錄為準，並依 2026-10-27 納入 Git 的
`TWNextDayTop10` 與開盤前版 H1 程式、2026-11-02 部署的 H63 U7 程式補登。全市場分析與中央資料不是 D-stock
內部程式；它們的 owner 分別是 `D:\MIX All` 與 `D:\TWStockData`。分類文件不授權
搬移、刪除或重新啟用退役內容。

## 分類定義

| 類型 | 責任 | 不負責 |
|---|---|---|
| `analysis` | 個股特徵、模型、預測、校正與推薦排序 | 資料下載、報告排版、Telegram 傳送 |
| `reporting` | 讀取既有 payload，產生或驗證報告成品 | 偷改推薦、重新訓練或發布 |
| `data` | 路徑、receipt、來源資料介面、快取與品質檢查 | 取代 Central owner、直接決定推薦 |
| `delivery` | 傳送已驗證的個股或 MIX 報告 | 修改分析結果或建立第二份報告 |
| `runtime` | CMD、Python 尋找、環境設定與流程編排 | 模型公式或中央資料所有權 |
| `governance` | 固定路徑、文件、驗收與清理契約 | 執行市場計算 |
| `tests` | 單元、契約與跨系統驗證 | 正式資料、服務或報告發布 |
| `research` | GitHub、GPTlogic、研究快照與候選方法 | 正式推薦輸入 |
| `evidence` | 歷史 log、receipt、工作樹與發布證據 | 現行執行入口 |

## D-stock 現行路徑

### 分析與報告

| 路徑 | 分類 | 邊界 |
|---|---|---|
| `programs\single_stock_analysis\src` | `analysis`／`data`／`reporting` | 個股 H1 收盤估計與 H63 三個月相對強弱；只讀中央資料契約 |
| `programs\single_stock_analysis\tools` | `runtime`／`research` | 個股執行、稽核與研究快取工具 |
| `programs\single_stock_analysis\tests` | `tests` | 個股模型、PIT、報告與來源契約測試 |
| `programs\telegram_report_delivery` | `delivery`／`runtime` | Bot、MIX 報告傳送、狀態與排程定義 |
| `programs\telegram_report_delivery\tests` | `tests` | 傳送與服務契約測試 |
| `TWNextDayTop10` | `analysis`／`reporting`／`runtime` | 次日 Top10；只推論共用已採納模型，不下載、不訓練；報告寫入 `D:\TWStockData\report\次日Top10`（根層是 `<日期>.xlsx`，其餘在 `完整報告`），另寫入共用 C0 前瞻帳冊 `D:\TWStockData\program_data\stock_daily_c0\state\forward.sqlite3` |
| `TWNextDayTop10\tests` | `tests` | Top10 讀取完整性、開盤前版模型來源、各市場資料日與報告比較測試 |

個股固定入口為：

```text
programs\single_stock_analysis\1_執行個股分析與產生報告.cmd
programs\single_stock_analysis\tools\RUN_SINGLE_STOCK_3M_ANALYSIS.cmd
programs\single_stock_analysis\tools\RUN_SINGLE_STOCK_TOMORROW_OPEN.cmd
```

次日 Top10 入口為根目錄 `一鍵次日Top10.cmd`（轉呼叫 `TWNextDayTop10\RUN_TOP10.cmd`）；
它使用由 `TWNextDayTop10\SETUP_ENV.cmd` 明確建立的 `TWNextDayTop10\.venv`，位於
`programs` 之外，不登錄於 `STABLE_PROGRAM_PATHS.txt`（清單只登錄 `programs\` 路徑；
`VERIFY_STABLE_PROGRAM_PATHS.cmd` 的命名與路徑長度規則仍涵蓋它）。

MIX 傳送只處理既有成品；個股 Bot 依查詢執行單股分析，驗證後才傳送。主要入口為 `RUN_COMMAND_BOT.cmd`、
`CHECK_COMMAND_BOT_STATUS.cmd`、`RUN_SEND_LATEST_REPORT.cmd`、
`RUN_SEND_MIX_REPORT.cmd` 與 `SHOW_MIX_WEEKDAY_0800_TASK.cmd`。

### 共用資料與執行支援

| 路徑 | 分類 | 邊界 |
|---|---|---|
| `programs\shared` | `data`／`runtime` | 共用資料路徑、中央讀取介面、來源轉接與環境偵測 |
| `programs\shared\stock_daily_preopen*.py`、`RUN_PREOPEN_DAILY.cmd` | `analysis`／`runtime` | 開盤前版 H1 模型（ADR-0008，與 C0 並行）；只讀中央資料，寫入 `D:\TWStockData\program_data\stock_daily_preopen`；消費端只用 `stock_daily_preopen_reader.py` 唯讀取用 |
| `programs\shared\preopen_schedule` | `runtime` | 開盤前版每日排程定義與註冊／移除工具；註冊需 `-Register -ConfirmRegister`；`RUN_CENTRAL_UPDATE.ps1` 只供排程呼叫外部 `D:\TWStockUpdater` 更新中央資料，中央資料所有權仍屬 `D:\TWStockData` |
| `programs\shared\stock_h63_xs*.py`、`RUN_H63_XS_DAILY.cmd` | `analysis`／`runtime` | H63 U7 三個月相對強弱模型（ADR-0009）；只讀中央資料，寫入 `D:\TWStockData\program_data\stock_h63_xs`；單股只用 `stock_h63_xs_reader.py` 唯讀取用 |
| `programs\shared\h63_xs_schedule` | `runtime` | H63 U7 每日排程定義與註冊／移除工具；註冊需 `-Register -ConfirmRegister` |
| `programs\shared_data_management` | `data`／`governance` | 共用資料路徑驗證；歷史基準與舊版 v1 receipt 的稽核工具 |
| `programs\environment_setup` | `runtime` | Python 與 Windows 環境；`sources` 只保存外部 GitHub 來源分類說明，不下載 |
| `programs\cross_system_validation` | `governance`／`tests` | 只讀跨系統 acceptance source 與 contract checks |
| `programs\maintenance` | `runtime`／`governance` | 清理計畫、schema 與受控維護工具 |
| `programs\STOCK_TOOLS.cmd` | `runtime` | 只作現行入口選單，不複製外部程式 |
| `programs\STABLE_PROGRAM_PATHS.txt` | `governance` | 現行程式／測試固定路徑唯一清單 |

## 外部 owner 與資料責任

```text
D:\TWStockData\shared_market_data
    ↓ Central owner 的共用原始行情與參考資料
D:\MIX All
    ↓ 全市場分析、正式報告與 MIX 模型
D:\stock\programs\single_stock_analysis
    ↓ 個股分析與個股報告
D:\stock\programs\telegram_report_delivery
    ↓ 已驗證成品的 Telegram 傳送
```

開盤前版 H1 產製端（`programs\shared\stock_daily_preopen.py`）同樣只讀中央資料，
寫入 `D:\TWStockData\program_data\stock_daily_preopen`；`TWNextDayTop10`、單股與
MIX 透過唯讀 reader 取用 H1。快照較舊時照常產生報告：Top10 沿用並註記，單股改用 C0、
舊快照只列為歷史查核；快照不可用時都回退 C0 並標示原因。H63 U7 產製端（`programs\shared\stock_h63_xs.py`）也只讀
中央資料，寫入 `D:\TWStockData\program_data\stock_h63_xs`，只供單股 H63 顯示。

`D:\stock\config\shared_data_paths.json` 只登錄中央資料路徑；不得把根目錄本機
複本當成正式資料。`D:\stock\.venv` 是仍被 Telegram 服務使用的執行環境；
`D:\stock\GitHub`、`D:\stock\GPTlogic` 是研究／安裝來源；它們不直接成為正式
推薦模型的輸入。

## 根層資料、文件與證據

| 路徑 | 分類 | 說明 |
|---|---|---|
| `config` | `governance`／`data` | 共用資料路徑與執行設定 |
| `docs` | `governance` | HANDOFF、SOURCE_REGISTRY、ADR 與操作界線 |
| `logs\daily_analysis_scheduler` | `evidence` | 2026-08-30 live observation 已確認不存在；僅作歷史分類參考，不是目前排程或 live source |
| `record` | `evidence` | 歷程與保留證據 |
| `release_worktrees` | `evidence`／`research` | 發布工作樹；保留其現況與未提交變更 |
| `releases` | `evidence` | 發布與安裝包證據 |
| `_DELETE_OLD_CONTENT_20260830` | `evidence`／`retention` | 歷史隔離區名稱；2026-08-30 live observation 已確認不存在，不作入口 |

## 明確退役邊界

- `D:\stock\programs\full_market_analysis` 已退役且不存在；不屬於現行 D-stock 分類，
  全市場責任在 `D:\MIX All`。
- `D:\stock\programs\daily_analysis_scheduler` 已退役且不存在；現行每日流程由
  Windows 工作排程器執行，定義在 `programs\shared\preopen_schedule` 與
  `programs\shared\h63_xs_schedule`（H63）。
  `D:\TWStockData\services\workflow_scheduler` 是舊版 v1 工作流。
- `programs\shared\UPDATE_GLOBAL_MARKETS.cmd` 已移出現行路徑，不得恢復為共用核心
  或選單入口。
- `logs\daily_analysis_scheduler` 曾屬歷史 `evidence`；2026-08-30 live observation
  已確認不存在，不是現行 scheduler、恢復來源或清理待辦。
- `_DELETE_OLD_CONTENT_20260830` 只屬歷史隔離區名稱；2026-08-30 live observation
  已確認不存在，不得作為入口或恢復來源。

## 依賴方向與驗收

允許的主要方向為：

```text
中央來源／source adapter → data → analysis → reporting → delivery
                                  ↑
                         runtime 只負責編排
governance、tests、evidence 只做規則與證據，不成為推薦輸入
research 只供人工採納，不直接進入正式流程
```

固定程式路徑使用 `programs\VERIFY_STABLE_PROGRAM_PATHS.cmd` 驗證，共用資料設定
使用 `programs\VERIFY_RUNTIME_DATA_PATHS.cmd` 驗證。跨系統正式狀態以
`D:\TWStockData\services\acceptance\latest.json` 為準；`blocked`、`fail` 或缺失
時維持未完成，不以文件或 exit code=0 取代正式驗收。

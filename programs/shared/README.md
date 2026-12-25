# 共用核心

本資料夾只放會被多套現行程式共同引用的檔案；不在此保留第二份行情、
模型或全市場執行器。

## 資料 owner 與 refresh 邊界

- 正式共用行情唯一由中央 owner `D:\TWStockData` 維護，canonical root 為
  `D:\TWStockData\shared_market_data`。此資料夾的 reader／adapter 只能讀取中央已發布的
  head（`_metadata\stock_data_current.json`）、其 `_manifests`、`_objects`，以及已驗證的交易日曆 `_calendar`，
  不能自行建立或發布另一份資料。
- `stock_daily_contract.py`：單股、MIX、Top10 與 Telegram 共用的 C0 已發布輸入讀取、模型綁定與
  forward 橋接。版本／綁定差異只記 `version_labels`，報告帶 `data_time`（以實際讀到的資料時間為準）；
  各市場以自己的資料日與 253 日窗推論（`panel_by_market`、`predict_c0_by_market`），不排除落後市場。
  完整性與竄改仍 raise `C0IntegrityError`；寫入 forward 時訊號日晚於該市場分析資料日會 raise
  `c0_forward_prediction_after_market_asof`（防前視）。
- `stock_daily_linear.py`（C0 收盤至收盤基準模型）、`stock_daily_forward.py`（forward 帳本）、
  `stock_daily_price_quality.py`、`stock_daily_calendar*.py`、`stock_daily_application_scope.py`、
  `stock_daily_contract_adoption.py`、`stock_daily_active_evidence.py`：C0 的模型、帳本、價格品質、
  日曆、scope 與 adoption 驗證。
- 開盤前版 H1（ADR-0008，與 C0 並行）：
  - `stock_daily_preopen.py` 是產製端，指令有 train、calibrate、predict、settle、status。它只讀中央不可變 object，寫入 `D:\TWStockData\program_data\stock_daily_preopen`（模型指標、快照、`state\forward.sqlite3`）。
  - 配方：v1 `h1pre_final_nogc_xs` 與 v2 `h1pre_v2_ens` 並存，模組預設仍是 v1；2026-10-22 起正式資料根啟用 v2（研究 `D:\TWStockData\program_data\stock_daily_c0\candidates\h1_improve_20261021\`，使用者核准）。每月例行重訓沿用「目前啟用模型」的配方；換配方必須 `train --recipe <名稱> --force --authorization "<核准內容>"`，缺任一項即拒絕。v2 的校準種子在 `models\seeds\`，使用前驗證 sha256。快照 manifest 與 `models\current.json` 記錄 `recipe`（`name`、`frozen_sha256`），消費端依此選擇揭露文字。回復 v1：`train --recipe h1pre_final_nogc_xs --force --authorization "回復 v1"`（約 40 秒）。
  - `stock_daily_preopen_data.py` 負責讀中央資料、把 5 年歷史 head 與最新 head 拼接，並判斷美股休市或缺漏。產製端改用 `stock_daily_preopen_data_v2.py`：先核對前者的 SHA-256，再沿用同一份公式，只替換讀檔方式，因此能讀中央依交易日分割的日行情，重用快取前也會核對筆數、不符就重建；`stock_daily_preopen_data.py` 是固定雜湊的公式來源，內容不可變更。沒有 `stock_daily_preopen_data_v2.py` 的舊版會把分割後的日行情讀成 0 列而不報錯，所以不可把 `D:\stock` 切回那些版本。
  - `stock_daily_preopen_features.py` 是逐行移植自校正研究的特徵程式，`tests\test_stock_daily_preopen.py` 有一致性測試（需設 `PREOPEN_PARITY=1`）。
  - `stock_daily_preopen_reader.py` 是消費端唯一可用的唯讀 API，不依賴 sklearn；`with_report_ranks()` 在讀出的副本上依上漲機率→預估漲幅→每張預估獲利重排名次並保留原名次，不改快照檔。`stock_daily_preopen_fixture.py` 只供測試。
  - `RUN_PREOPEN_DAILY.cmd` 是每日入口，依序執行 settle、月度 train（未滿 21 個交易日自動跳過）、predict；安排在中央更新之後、08:30 之前執行；前一晚美股若仍缺漏，照常以缺值推論並標示。
  - 前一晚美股缺漏時，predict 預設沿用缺值推論並發布，manifest 保留 `us_overnight` 日期與 `degraded=true`；`describe()` 顯示美股資料最新日期（YYYYMMDD，無資料為「未提供」）。`--allow-missing-us` 保留接受以相容舊命令，不改變發布行為。
  - t 日籌碼（法人、融資券、當沖、本益比、外資持股）任一路由的中央最新日期早於訊號日或無法取得時，predict 仍會發布，但在快照 manifest（`latest.json` 與 `<run>.json`）寫入 `chips_freshness`（`status=stale`、`stale_routes`、各路由日期與中央狀態 `route_status`）並設 `degraded=true`，讀取器 `describe()` 會加註最新資料到幾號，例如「t 日籌碼未更新：融資券最新到 20261015（以舊值推論，準確度可能下降）」。使用者裁示（20261018）：不設覆蓋率門檻、有資料就可用，不是最新就在報告顯示最新資料到幾號；`--require-fresh-chips` 保留接受以相容舊命令，不再阻擋 stale 發布。中央標示 PARTIAL（資料不完整）的路由不算 stale、不阻擋，只在說明文字顯示成功／應有數量（例如「t 日籌碼資料不完整（中央回報成功/應有）：法人 100/1215」）；manifest 的 `chips_freshness` 另有 `coverage` 與 `partial_routes`。單股 H1 區塊（`chips_note_zh`）與 Telegram 個股訊息會顯示同一段說明。
  - 日曆註記（使用者裁示 20261101：舊資料不阻擋執行與發布）：predict 用中央已驗證日曆、交易所公告休市日與 `config\announced_closures.json`（或 `--closed-day`）核對訊號日與目標日，結果寫入快照 manifest 的 `calendar_gate`（`status`、`reasons`、`note_zh`）；不是 `ok` 時設 `degraded=true`，仍照常更新 `latest.json`。只有手動 QA 用的 `--strict-calendar` 會拒絕發布並寫 `predictions\latest_refusal.json`，每日入口不使用。
  - 結算（settle）：逐列更新 `state\forward.sqlite3`，以已驗證日曆算出訊號日到目標日相隔幾個交易日。相隔 1 個為 `settled_h1`，只有這種列計分；相隔多個為 `settled_multi_session`，保留報酬但不計分；訊號日或目標日不是交易日為 `void_*`，不保留報酬；日曆或價格未到為 `pending`；價格來源缺收盤價的舊列為 `legacy_unverified`，保留舊值但不計分。預設只處理未結算的列，`--resettle` 重算全部；訊號日早於日曆窗口（約一年）的列無法重新核對，維持原狀。已驗證日曆不可用或價格檔讀取失敗時略過結算、保留原狀，原因寫入摘要的 `settle_skipped`。
  - 摘要 v2（`state\summary.json`，schema `tw-stock-preopen-forward-summary-v2`）：只計目標日開盤前發布的 `settled_h1` 列，分「最後可計分發布」與「最早可計分發布」兩種口徑，各有逐日表、依模型、依美股狀態與以日為單位的 90% 區間；未計分的列數列在 `excluded`。計分日少於 21 天時標 `days_insufficient=true`。逐日表另存 `state\forward_daily.csv`。
- H63 U7 三個月相對強弱（ADR-0009，供單股 H63 顯示）：
  - `stock_h63_xs.py` 是產製端，指令有 supplement-build、supplement-verify、train、predict、settle、review、daily、status、rollback。它只讀中央不可變 object，寫入 `D:\TWStockData\program_data\stock_h63_xs`（可用環境變數 `STOCK_H63_XS_ROOT` 改寫）。
  - `stock_h63_xs_core.py` 是純計算；`stock_h63_xs_data.py` 讀中央資料並拼接歷史價格補充檔；`stock_h63_xs_ledger.py` 管理寫一次、不可覆寫的前瞻紀錄與事先登記的檢討；`stock_h63_xs_reader.py` 是消費端的唯讀 API 與固定顯示文字；`stock_h63_xs_fixture.py` 只供測試。
  - `RUN_H63_XS_DAILY.cmd` 是每日入口，一次完成結算、到期才做的斜率重擬、當日全市場快照（同時是前瞻紀錄）與檢討；安排在 23:00 中央更新之後、次日 09:00 開盤之前。排程定義與註冊／移除工具在 `h63_xs_schedule`，註冊需 `-Register -ConfirmRegister`。
  - 檢討文字：正式資料根寫到 `D:\TWStockData\report\模型研究\H63\review_zh.txt`，其他資料根寫在自己的 `state\review_zh.txt`；指標檔都留在 `state`。
  - 快照比分析資料日舊、但不超過 5 個平日時沿用並註記；超過 5 個平日或快照無法驗證時，單股 H63 只顯示原因、不顯示數字。`config\display.json` 的 `mode`（`auto`、`off`、`legacy`）可切換顯示，檔案不存在時視為 `auto`。
- 中央日行情的讀取：`stock_market_daily_reader.py` 讀取依交易日分割的 `official_market_daily` 與
  `finmind_price_adj`（格式 `twstock.market-daily-partitions.v1`，解碼程式來自 `D:\TWStockUpdater`），
  由開盤前版、H63 與單股的讀取層共用；`stock_daily_native_coverage.py` 向 `D:\TWStockUpdater` 取得
  C0 六條路由的涵蓋證明，供 `stock_daily_contract.py` 判斷就緒狀態。
- 報告位置：`mix_report_location.py` 定義 MIX 報告根目錄 `D:\TWStockData\report\MIX`，並接受搬移前封存的舊路徑
  作為同一份報告的識別；`single_stock_report_paths.py` 定義單股報告 `D:\TWStockData\report\個股分析` 與
  Telegram 個股工作 `D:\TWStockData\report\Telegram個股`（其中 `早期` 是唯讀封存，不能寫入）。
- 排程工具 `preopen_schedule`：`RUN_CENTRAL_UPDATE.ps1` 的重試規則見 `PROGRAM_FILES.md`；
  `run_without_console.pyw` 只接受系統的 `cmd.exe` 與 `powershell.exe`，不開視窗執行 `--` 之後的命令並回傳其結束碼。
- `path_contract.py`：中央路徑契約；主版本 1.x／2.x 照常載入，非已知版本只發
  `PathContractVersionWarning` 並記 `path_contract_version_unknown`，其他主版本或格式錯誤仍拒絕。
- 舊的 `tw_market_data_analysis_core.py` 與 `global_market_data.py` 已不在本資料夾。
- 本地全市場批次 updater `UPDATE_GLOBAL_MARKETS.cmd` 已退役並隔離；refresh
  現在採 `central_owner_only`／fail-closed，禁止以舊入口繞過中央 owner。

## 日期格式

- 日期一律 `YYYYMMDD`（8 位數字）：命令列參數、提示、主控台、報告與 Telegram 顯示的日期都是
  8 位數字；舊的 `YYYY-MM-DD` 仍可輸入。例外：單股選定模型的 H1 PDF 與 `legacy` H63 PDF 內的日期仍是 `YYYY-MM-DD`。共用輔助模組是 `date_format.py`（`import date_format as cd`，
  語意與收集資料工具 `app\date_format.py` 相同，測試在 `tests\test_date_format.py`）。
- 讀取端兩種拼寫都收、比較用日期值；JSON 數字（例如 `20260105`）不是日期。已發布資料不改寫；
  機器欄位、快取／識別鍵與交給中央更新程式的 `--expected-asof`、環境變數交接維持 `YYYY-MM-DD`。

## Runtime 邊界

- `find_python.cmd` 依模式尋找依賴：`default` 只檢查 Python，
  `analysis` 檢查分析依賴，`test` 檢查 pytest，`analysis-test`
  同時檢查兩者。`analysis`／`analysis-test` 只接受根 `D:\stock\.venv\Scripts\python.exe`
  （`STOCK_ANALYSIS_PYTHON` 若有設定也必須指向同一路徑）；現行 Telegram service 與單股入口都使用這個環境。
- `CHECK_ENV.cmd`：檢查共用依賴與現行程式分類是否可載入；它不會下載資料、
  執行退役的 D-stock full-market 或舊 daily scheduler。

業務模型與個別測試應放回各自程式資料夾，不放入共用核心。

# 次日 Top10：開盤前版 H1（C0 備援）收盤方向與報酬

雙擊 RUN_TOP10.cmd，使用本專案 .venv 的 Python，從同一正式發布快照讀取動態 TWSE／TPEx 官方普通股池與每市場最近253個真交易日。程式只推論共用已採納 C0 模型，不下載、訓練或載入舊自有模型。

## H1 模型來源（2026-10-18 起）

H1 顯示改用「開盤前版」（HGB，含前一晚美股），C0 保留為備援：C0 推論與共用前瞻帳冊每次照常執行。開盤前版只透過共用唯讀 API `D:\stock\programs\shared\stock_daily_preopen_reader.py` 讀取產製端每天 08:30 前寫出的快照（預設 `D:\TWStockData\program_data\stock_daily_preopen`，可用環境變數 `STOCK_DAILY_PREOPEN_ROOT` 改寫，僅供 QA）。以本次 C0 輸入的台股最新交易日為 expected_signal_date。依 2026-11-01 裁示（舊資料不阻擋報告發布）：快照較舊但可用時沿用原訊號日／目標日並註記「沿用較舊快照」；已驗證的下一交易日與快照目標日不同時也沿用原目標日，並加一則日期提醒。快照訊號日晚於本次資料日（未來資料）、缺檔、雜湊不符、讀取失敗或內容檢查不通過（欄位、數值、名次、市場等）才算不可用。

開關 `--model-source`（或環境變數 `TOP10_MODEL_SOURCE`；命令列優先）：

- `auto`（預設）：快照可用（含較舊或目標日不同時沿用並註記）→ H1 顯示開盤前版；不可用 → 報告醒目標示「開盤前版不可用（原因代碼），本次 H1 改用 C0 基準」。
- `preopen`：必須使用開盤前版；不可用時在 C0 前瞻帳冊寫入前即失敗（較舊或目標日不同只註記，不失敗）。
- `c0`：強制舊行為，不讀取快照。

開盤前版啟用時：每檔 probability／expected_return 改為 p_up／exp_ret；ranking_status 為 `preopen_model_ranking`，ranking_policy 為 `probability_return_profit_desc_v1`：依上漲機率→預估漲幅→每張預估獲利由高到低排列，三項同分時依市場、股票代碼。每張預估獲利以 1,000 股計，用資料日未還原收盤價與預估漲幅估算，未扣手續費與稅。Top10 取可交易母體（20 日均成交金額 ≥ 2,000 萬、收盤 ≥ 10，且訊號日漲幅未達 9.5%）的前 10 名，全部股票用同一排序列出，快照外的 C0 補充列另列於後；每列保留快照原名次（source_rank／source_rank_tradable）與 C0 數值（c0_probability／c0_expected_return）。HTML、Excel、JSON payload 與 manifest 顯示模型來源、快照說明、前一晚美股收漲／未收漲／未知（不再判定建議日；沿用較舊快照或目標日不同時註明「以快照目標日計」）與必要揭露（文字依快照配方，見下節）；payload 與 manifest 含 `model_source`、`preopen_meta`（run_id、model_sha256、snapshot_sha256；快照有 `recipe` 時一併保留）。本 .venv 沒有 pyarrow／fastparquet 時，以既有相依 duckdb 解碼 parquet（仍由共用 reader 驗證雜湊、欄位與數值）。

### 必要揭露依快照配方（2026-10-21 起）

共用產製端快照的 `latest.json` 可能帶 `recipe`（`{"name": ..., "frozen_sha256": ...}`）。`preopen_source.py` 依 `recipe.name` 從揭露表（`RECIPE_DISCLOSURES`）取必要揭露。下列 Top10 歷史數字依機率→漲幅排序；現行排序加入獲利破同分，尚未另行回測，所以揭露會加註這一點，`model_disclosure.trading_effect` 固定為「開盤買進本報告 Top10 的交易效益尚未驗證」。閘門狀態碼為 us_up／us_not_up／unknown，`recommended` 一律為 null；模型來源選擇與排序都不因配方改變。

- 沒有 `recipe` 欄位（舊快照）或 `h1pre_final_nogc_xs`（v1）：保留期 2026-01～10 方向準確率 59.0%（一律猜跌 55.9%）、AUC 0.608；美股收漲夜 Top10 命中 63.5%、全部日子 55.6%；隔日開盤買進 Top10 平均為負（約 −0.04%／日）。出處 `calibration_20261018\report\校正報告_20261018.md`。
- `h1pre_v2_ens`（v2）：保留期 2026-01-02～2026-10-19（191 個交易日）方向準確率 60.0%（一律猜跌 56.1%）、AUC 0.619；美股收漲夜 Top10 命中 65.3%、其他夜 49.1%、全部日子 57.1%；隔日開盤買進 Top10 約為零（約 +0.01%／日），不是交易獲利的證據；Top10 MAE 2.71%。出處 `h1_improve_20261021\report\H1改良研究報告_20261021.md`。
- 其他名稱（或 `recipe` 格式不符）：中性文字，顯示配方名稱並說明本程式沒有該配方的驗證數字（準確率、命中率與開盤買進效果皆未知）。

CHECK_ENV.cmd 另以唯讀方式檢查開盤前版快照是否可用（較舊只註記）；`--model-source preopen` 時不可用即失敗。

CHECK_ENV.cmd 驗共用 C0 模型、現行契約採納與六核心來源 context，不建立 price panel、不推論或寫前瞻帳冊。缺少專案環境時只提示明確執行 SETUP_ENV.cmd；入口不自動安裝或替換其他專案環境。

### 預估最高價／最低價（區間模型，2026-11-21 起）

開盤前版啟用時，報告的「預估最高價（元）」「預估最低價（元）」由區間模型填入；C0 模式與估計不可用時維持「未提供」。

- 區間模型由 MIX 持有，Top10 只讀：程式 `D:\MIX All\src\mixstock\range_head.py`，模型由 `D:\TWStockData\program_data\mix\range_head\current.json` 指向。`range_source.py` 以路徑載入該模組，餵入本次已讀取的已發布行情（`inputs["panel"]`），所以 Top10 與 MIX 對同一檔、同一天顯示相同的兩個價格。
- 一律以快照訊號日為準：訊號日之後的行情不納入，沿用較舊快照時仍是該訊號日的估計。只填該股行情最新日等於訊號日的開盤前版列；歷史不足 20 個交易日的股票、行情落後的市場、快照外補列的 C0 列留空。
- 換算：最高＝資料日收盤價 ×（1＋預估漲幅＋上方幅度），最低＝資料日收盤價 ×（1＋預估漲幅−下方幅度），都限制在 ±10% 內，並保證最低 ≤ 預估收盤 ≤ 最高。這是中位估計，實際最高、最低各約有一半機會超出，不是保證區間。
- 選用功能：模組、模型或行情不可用，或計算失敗時，兩欄留空、報告照常產生；原因記在報告脈絡的 `range_head`（status、reason、module_sha256、model_sha256、attached_rows、asof）。有任何一列填入時，價格欄說明的最後一句改為區間估計的讀法。
- 停用：把 `current.json` 改名（MIX 同時停用），或把環境變數 `TOP10_RANGE_HEAD_MODULE` 指向不存在的路徑（只停用 Top10）。`TOP10_RANGE_HEAD_MODULE`／`TOP10_RANGE_HEAD_ROOT` 另供隔離 QA 與測試改用其他模組與模型資料夾。
- 模型說明與驗證數字見 `D:\TWStockData\program_data\stock_daily_c0\candidates\range_head_20261121\report\區間模型_說明_20261121.md`。

輸出 JSON、CSV、Excel、HTML及manifest。H1 是調整後收盤到同市場下一交易日收盤的方向與報酬；H1 模型本身沒有預測 OHLC／原始價格（預估最高、最低價另由上節的區間模型估計）。future交易日未驗時日期維持空值，報告清楚標示H1，不猜工作日。

個股必須是當前普通股、所屬市場的253個交易日已驗證，且價格通過既有品質檢查（如收盤價為有限正數、沒有重複日期、市場身分一致、沒有基準異常）；未通過或完全沒有價格者只排除該股並保存原因。253日內缺價或新股歷史不足時仍照常推論，沿用模型既有缺值處理，並在報告資料記錄缺幾日與缺值特徵；最後幾日缺價時，以該股最後有價格的交易日推論，並提示落後幾個交易日。全池無合格股票會失敗，不補0、不延長歷史湊資料。

目前所選基準可能所有股票同值，展示前10列不代表個股更優；報告保留「無個股排序訊號」、PARTIAL、歷史PIT／公司行動／校準可靠性及交易效益未知。原模型科學契約與現行操作契約並列，共用forward校準／成熟記錄保留原版本，不自動重訓。

正常資料為 D:\TWStockData\shared_market_data；active模型為 D:\TWStockData\program_data\stock_daily_c0\models\current.json；Top10報告為 D:\TWStockData\report\次日Top10：根層是入口開啟的 `<日期>.xlsx`，`完整報告\<日期>\<run_id>` 放 JSON、CSV、Excel、HTML 與 manifest，`完整報告\latest.json` 指向最新一次。`TOP10_VISIBLE_REPORT_ROOT`（絕對路徑）可改根層 Excel 的位置；使用 `--namespace-root` 時改寫到該目錄的 `reports` 與本專案的 `data\reports`。模型舊training refs只作不可變provenance，不讀舊training原文。

命令：app.py predict --no-open 或 app.py check。只有必要隔離QA允許 --c0-model、--c0-forward-db、--namespace-root；模型／帳冊／輸出override均標記QA，不是正式default資料來源。舊profile、校正／週末工作、舊input-manifest資料覆寫已退出入口。

# 共用資料路徑與執行前驗證

`D:\stock` 與 `D:\MIX All` 的正式原始／外部資料來源統一放在：

`D:\TWStockData\shared_market_data`

正式程式只從這個 canonical 根目錄讀取；MIX 的報告在 `D:\TWStockData\report\MIX`、模型與狀態在 `D:\TWStockData\program_data\mix`，不會混入原始資料。

## 正式資料分類

| 資料類型 | 絕對路徑 |
|---|---|
| 五年行情歷史（D-stock 衍生快取） | `D:\TWStockData\program_data\dstock_daily\prices\history` |
| FinMind JSON | `D:\TWStockData\shared_market_data\providers\finmind\json` |
| 美／日／韓大盤與海外產業代理（Yahoo/yfinance 共用快取） | `D:\TWStockData\shared_market_data\providers\yahoo\global_markets` |
| 交易日曆 | `D:\TWStockData\shared_market_data\official\calendar` |
| 每日市場資料 | `D:\TWStockData\shared_market_data\official\market_daily` |
| 產業特徵 | `D:\TWStockData\shared_market_data\official\sector_features` |
| 產業營運資料（D-stock 衍生快取） | `D:\TWStockData\program_data\dstock_daily\industry_operational` |
| 處置／交易限制 | `D:\TWStockData\shared_market_data\official\trading_restrictions` |
| 券商正規化快取（D-stock 衍生快取） | `D:\TWStockData\program_data\dstock_daily\brokers\normalized_cache` |
| 券商人工匯入 | `D:\TWStockData\shared_market_data\brokers\imports` |
| 券商供應商原始資料 | `D:\TWStockData\shared_market_data\brokers\provider_raw` |
| FinLab 券商快取 | `D:\TWStockData\shared_market_data\brokers\finlab_cache` |

完整註冊表：

`D:\stock\config\shared_data_paths.json`

根目錄固定，不接受覆寫：只要目前程序設定了環境變數 `STOCK_SHARED_DATA_ROOT`（即使值相同），路徑檢查就會以 `stock_shared_root_override_forbidden` 失敗；檢查也不會讀取 `D:\stock\.ENV`。

## 執行前快速確認

在檔案總管雙擊：

`D:\stock\programs\VERIFY_RUNTIME_DATA_PATHS.cmd`

或在 PowerShell 執行：

```powershell
& "D:\stock\programs\VERIFY_RUNTIME_DATA_PATHS.cmd"
```

檢查內容包括註冊路徑、代表性資料、MIX 設定，以及是否誤指向備份、舊複本、輸出或報表資料夾。共用原始資料的各分類（FinMind 股票資訊、全球市場、交易日曆、處置／交易限制、每日市場資料、產業特徵）改由 updater 發布指標 `_metadata\stock_data_current.json` 佐證：指標必須是 `stock-data-publication-v1` 或 `-v2`，各分類對應的路由必須存在，其物件必須位於 `_objects` 內、檔名即自身 SHA-256、大小與指標宣告相符。物件可達數 GB，所以只做大小檢查，不重算雜湊；分類資料夾內遺留的舊 JSON 不再當作證據。價格歷史衍生快取仍以資料夾內一份可讀 JSON 為樣本。

指標可為 `stock-data-publication-v1` 或 `-v2`（與單股讀取層 `single_stock_analysis\src\stock_data_sources.py`、`stock_query_projection.py` 相同的接受集合；兩者的路由層欄位一致），其他 schema 一律失敗。各路由的 `status` 規則（updater 只會把 `SUCCESS` 與 `PARTIAL` 帶進指標，其餘值視為指標損毀）：

| 指標中的 `status` | 本檢查的處理 |
|---|---|
| `SUCCESS` | 通過，不回報。 |
| `PARTIAL` | 物件存在、大小相符才算可讀，**預設通過但一律回報**：每條路由一則 `INFO`（`publication_route_partial`，不影響回傳碼）、結果 JSON 的 `publication.partial_routes` 列出路由、各路徑項目的 `publication_partial` 為 `true`、`totals.notices` 計數。加上 `--strict-publication` 時每條 PARTIAL 路由都是錯誤（回傳碼 1）。 |
| 缺少、其他字串或非字串 | 失敗（`publication_route_status_invalid`）。 |

這個檢查回答的是「消費端讀得到資料嗎」，不是「資料完整嗎」：PARTIAL 本身不擋讀取；覆蓋缺口的追查看 `VALIDATE_MARKET_DATA_QUALITY.cmd` 與各路由 sidecar 的 coverage 證據。物件損毀（缺檔、大小不符、不在 `_objects`、檔名不是自身 SHA-256）無論 `status` 為何一律失敗。機器可讀結果寫入：

`D:\TWStockData\program_data\dstock_daily\state\runtime_path_health_latest.json`

回傳碼：

- `0`：全部通過（可含 `INFO` 回報，例如 PARTIAL 路由）。
- `1`：資料路徑、檔案或設定失效（含 `--strict-publication` 下的 PARTIAL 路由）。
- `2`：只有警告（選用分類的問題）。

## 已退役的遷移入口

`RUN_MIGRATION.cmd` 與 `MIGRATE_SHARED_REFERENCE_DATA.ps1` 已退役，僅保留名稱：前者印出 `shared_data_migration_retired` 並以結束碼 78 結束，後者只顯示 `status=fail_closed` 就以錯誤停止。兩者都不執行任何驗證，也不搬移、複製或覆寫任何資料。

`VERIFY_SHARED_REFERENCE_DATA.ps1` 的預設行為也只呼叫目前有效的 runtime path health-check，避免增量更新後把舊雜湊誤報為資料損毀。只有需要稽核首次切換時留下的歷史 manifest，才明確執行：

```powershell
& "D:\stock\programs\shared_data_management\VERIFY_SHARED_REFERENCE_DATA.ps1" -HistoricalBaseline
```

歷史基準可能隨正式資料持續增量更新而自然變舊，不能取代 runtime path health-check。

## 舊版 v1 receipt 驗證（不適用於目前的 Central 資料）

`VERIFY_SHARED_DATA_RECEIPT.cmd` 驗證舊版 v1 契約（48 條路由）的 `D:\TWStockData\services\market_update\receipts\latest_manifest.json`。Central 已改為 requirements v3 與 `_metadata\stock_data_current.json`，該 receipt 已不存在（見 `programs\cross_system_validation\README.md`「已退役、不再讀取的證據」），所以現在執行只會得到失敗，不代表目前資料有問題。程式與測試保留，供稽核舊 receipt 使用。

要確認目前的 Central 資料，使用 `programs\cross_system_validation\RUN_ACCEPTANCE_CHECKS.cmd --structure-only`（選單 `6`），或 Central owner 的 `D:\TWStockData\services\market_update\market_update.cmd verify`（選單 `V1`）。

## Current owner-seal v2 驗證（目前不會執行）

`VERIFY_SHARED_REFERENCE_DATA.ps1 -CurrentOwnerSeal` 目前只執行和預設模式相同的 runtime path health-check，
並回傳它的結束碼：腳本在進入 owner-seal 核對之前就已結束，不會核對檔案雜湊，也不會寫出
`verification_latest.json`。所以 exit 0 不代表完整性已核對；目前的 Central 資料請用上一節列出的兩個入口確認。

以下是腳本內核對程式的設計內容。owner-seal 根目錄固定為：

`D:\TWStockData\shared_market_data`

owner manifest 固定為：

`D:\TWStockData\shared_market_data\_cowork_shared_data_manifest.json`

參數為：

```powershell
& "D:\stock\programs\shared_data_management\VERIFY_SHARED_REFERENCE_DATA.ps1" -CurrentOwnerSeal
```

核對程式只接受 `cowork-shared-data-owner-seal-v2` / `schema_version=2`，會核對 destination identity、exclusion policy、canonical inventory 的 file count／總 bytes／aggregate／per-file hashes、每個檔案的 size／mtime／SHA-256，以及 reparse、traversal、duplicate、unknown lock 與 owner manifest 自身的 SHA-256。驗證結果的契約 schema 為 `shared-data-owner-seal-verification-v1`，預計原子寫入：

`D:\TWStockData\program_data\dstock_daily\state\shared_market_data_control\verification_latest.json`

`-HistoricalBaseline` 仍只表示歷史稽核，預設模式仍是 runtime path health-check。

"""開盤前版 H1 取代 C0 顯示（2026-10-18 使用者決定）：auto／preopen／c0 開關、新鮮度回退、報告揭露。

2026-10-21：必要揭露、閘門與「開盤買進」文字依快照 recipe.name 選取（沒有 recipe → v1 原文、h1pre_v2_ens → v2、
其他 → 中性文字）；共用 fixture 不寫 recipe，配方別測試在 latest.json 補上。

沿用 test_per_market_asof 的合成兩市場 C0 流程（TWSE 最新日 D、TPEX 落後到 T），
開盤前版快照以共用 stock_daily_preopen_fixture 寫在暫存目錄（STOCK_DAILY_PREOPEN_ROOT）。
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import zipfile
from copy import deepcopy
from pathlib import Path
from xml.etree import ElementTree as ET

import pandas as pd
import pytest

import test_per_market_asof as top10_case  # noqa: E402  (also puts PROJECT / shared tests on sys.path)
from test_c0_per_market_asof import loaded_scope, model  # noqa: E402,F401  (pytest fixtures)
from test_available_data_display import _xlsx_sheet  # noqa: E402
import app  # noqa: E402
import preopen_source  # noqa: E402
import reporting  # noqa: E402

fx = top10_case.fx
D, T, NEXT_D = top10_case.D, top10_case.T, top10_case.NEXT_D
# 合成 C0 的四檔（1111/2222 上市、3333/4444 上櫃）加上 C0 普通股池以外的十檔，讓 Top10 之後還有股票。
EXTRA = [str(5000 + 101 * index) for index in range(10)]
STOCK_IDS = [stock for stock, _ in fx.STOCKS] + EXTRA
MARKETS = [market if market == "TWSE" else "TPEx" for _, market in fx.STOCKS] + ["TWSE"] * 5 + ["TPEx"] * 5
DISCLOSURE_NUMBERS = ("59.0%", "55.9%", "AUC 0.608", "63.5%", "55.6%", "−0.04%", "校正報告_20261018.md")
# 配方 v2 的揭露數字；v1 專屬字樣在 v2／未知配方的報告中不得出現。
V2_DISCLOSURE_NUMBERS = ("60.0%", "56.1%", "AUC 0.619", "65.3%", "49.1%", "57.1%", "+0.01%", "2.71%",
                         "H1改良研究報告_20261021.md")
V1_ONLY_TEXTS = ("AUC 0.608", "（約 −0.04%／日", "平均報酬為負", "保留期平均為負", "校正報告_20261018.md",
                 "命中 63.5%", "歷史 Top10 命中僅約 55%")
V1_RECIPE = {"name": "h1pre_final_nogc_xs", "frozen_sha256": "e53c2416b63d8273162c3618564813cd13145052e5ac30f5c3c375fb48c3b28f"}
V2_RECIPE = {"name": "h1pre_v2_ens", "frozen_sha256": "84343f31a101ac30c04a2ec997d89f4517ccc2623a3843918a93ca0671409882"}
UNKNOWN_RECIPE = {"name": "h1pre_v9_future", "frozen_sha256": "0" * 64}
# 配方 v1 今日原文（鎖定：v1 文字一字不改）。
V1_LINES = [
    "開盤前版預測的是「下一交易日收盤相對訊號日收盤」的方向（調整後收盤），不是開盤價、盤中價或可成交報酬的預測。",
    "保留期（2026-01～10，模型未看過的資料）方向準確率 59.0%（一律猜跌為 55.9%），AUC 0.608。",
    "只在前一晚美股收漲日選出的可交易 Top10 命中率 63.5%；不分日子全部計算為 55.6%。",
    "若在隔日開盤買進，Top10 平均報酬為負（約 −0.04%／日，未扣交易成本）；命中率不代表交易獲利。",
    "可交易母體與驗證時相同：20 日均成交金額 ≥ 2,000 萬元且訊號日收盤 ≥ 10 元。",
]
V1_SOURCE = r"資料出處：D:\TWStockData\program_data\stock_daily_c0\candidates\calibration_20261018\report\校正報告_20261018.md"
V1_GATE = {True: ("recommended_day", "建議日：前一晚美股收漲（保留期此條件下 Top10 命中 63.5%）"),
           False: ("not_recommended_day", "非建議日：歷史 Top10 命中僅約 55%（前一晚美股未收漲）"),
           None: ("unknown", "前一晚美股漲跌未知：無法判定是否為建議日")}
_ABSENT = object()
OLD_RANKING_SCOPE = ("下列 Top10 歷史數字依上漲機率、預估漲幅排序，未以獲利破同分。"
                     "本報告加入獲利破同分後的 Top10 尚未另行回測。")
REPORT_RANKING_TRADING_EFFECT = "開盤買進本報告 Top10 的交易效益尚未驗證"
PROFIT_HEADER = "每張預估獲利（元）"
PRICE_HEADERS = ["資料日收盤價（元）", "預估收盤價（元）", "預估最高價（元）", "預估最低價（元）"]


def _write(preopen_fixture, recipe=_ABSENT, **overrides):
    kwargs = dict(signal_date=D, target_date=NEXT_D, stock_ids=STOCK_IDS, markets=MARKETS, seed=7)
    kwargs.update(overrides)
    meta = preopen_fixture(**kwargs)
    if recipe is not _ABSENT:
        # 共用 fixture 寫的是沒有 recipe 的舊格式；在 latest.json 補上 recipe（不影響快照雜湊）。
        latest = preopen_fixture.root / "predictions" / "latest.json"
        meta = dict(json.loads(latest.read_text(encoding="utf-8")), recipe=recipe)
        latest.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def _snapshot(root):
    reader, _ = preopen_source.prepared_reader()
    return reader.load_latest(root=root)


def _expected_report_order(snapshot):
    frame = snapshot.frame
    return frame.assign(_profit=frame.signal_close * frame.exp_ret * 1000).sort_values(
        ["p_up", "exp_ret", "_profit", "market", "stock_id"], ascending=[False, False, False, True, True])


def _write_ranking_fixture(preopen_fixture):
    meta = _write(preopen_fixture)
    root = preopen_fixture.root
    frame = _snapshot(root).frame.copy()
    overrides = {
        "5000": (0.97, 0.03, 100, True),
        "5101": (0.97, 0.03, 500, True),
        "5202": (0.97, 0.04, 50, True),
        "5303": (0.98, 0.01, 100, True),
        "5404": (0.99, 0.20, 5, False),
        "5505": (0.96, -0.02, 30, True),
    }
    for stock, values in overrides.items():
        frame.loc[frame.stock_id.eq(stock), ["p_up", "exp_ret", "signal_close", "tradable"]] = values
    order = frame.sort_values(["p_up", "exp_ret", "market", "stock_id"], ascending=[False, False, True, True])
    frame["rank"] = pd.Series(range(1, len(frame) + 1), index=order.index)
    tradable = order.loc[order.tradable]
    frame["rank_tradable"] = pd.Series(range(1, len(tradable) + 1), index=tradable.index)
    parquet = root / meta["snapshot"]
    csv_path = root / meta["snapshot_csv"]
    frame.to_parquet(parquet, index=False)
    frame.to_csv(csv_path, index=False, encoding="utf-8")
    meta.update(snapshot_sha256=hashlib.sha256(parquet.read_bytes()).hexdigest(),
                snapshot_csv_sha256=hashlib.sha256(csv_path.read_bytes()).hexdigest(),
                tradable_rows=int(frame.tradable.sum()))
    (root / "predictions" / "latest.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return meta


def _run(scope, model, monkeypatch, tmp_path, source=None):
    if source is not None:
        monkeypatch.setenv(preopen_source.MODEL_SOURCE_ENV, source)
    captured, payload, html, output = top10_case._run_predict(scope, model, monkeypatch, tmp_path)
    manifest = json.loads((output.parent / "manifest.json").read_text(encoding="utf-8"))
    return captured, payload, html, output, manifest


def _xlsx_strings(path):
    """所有工作表 XML（含 inline 字串）與共用字串表的文字。"""
    with zipfile.ZipFile(path) as archive:
        names = [name for name in archive.namelist()
                 if name.startswith("xl/worksheets/") and name.endswith(".xml") or name == "xl/sharedStrings.xml"]
        return "\n".join(archive.read(name).decode("utf-8") for name in names)


# ---------------------------------------------------------------- switch and reader


def test_model_source_precedence_cli_then_env_then_auto():
    assert preopen_source.resolve_model_source(None, {}) == ("auto", "default")
    assert preopen_source.resolve_model_source(None, {"TOP10_MODEL_SOURCE": "C0"}) == ("c0", "env")
    assert preopen_source.resolve_model_source("preopen", {"TOP10_MODEL_SOURCE": "c0"}) == ("preopen", "cli")
    with pytest.raises(ValueError):
        preopen_source.resolve_model_source("mix", {})
    with pytest.raises(SystemExit):
        app.main(["predict", "--model-source", "mix"])


def test_choose_reports_each_unavailable_reason(preopen_fixture):
    root = preopen_fixture.root
    missing = preopen_source.choose("auto", "default", D)
    assert (missing.model_source, missing.status, missing.reason) == ("c0", "unavailable", "preopen_no_latest")
    meta = _write(preopen_fixture)
    fresh = preopen_source.choose("auto", "default", D)
    assert fresh.active and fresh.status == "available" and fresh.engine in {"pyarrow", "fastparquet", "duckdb"}
    stale = preopen_source.choose("auto", "default", NEXT_D)
    assert stale.active and stale.reason is None
    assert stale.snapshot.meta["snapshot_freshness"]["status"] == "stale"
    assert "沿用較舊快照" in stale.describe_text
    assert preopen_source.choose("preopen", "cli", NEXT_D).active
    snapshot = root / meta["snapshot"]
    snapshot.write_bytes(snapshot.read_bytes() + b"tampered")
    tampered = preopen_source.choose("auto", "default", D)
    assert tampered.reason == "preopen_snapshot_sha_mismatch"
    assert "開盤前版不可用（preopen_snapshot_sha_mismatch" in tampered.note()


def test_forced_c0_does_not_read_the_snapshot(preopen_fixture, monkeypatch):
    _write(preopen_fixture)
    monkeypatch.setattr(preopen_source, "load_reader", lambda *a, **k: pytest.fail("c0 must not read the snapshot"))
    choice = preopen_source.choose("c0", "env", D)
    assert (choice.model_source, choice.status, choice.reason) == ("c0", "not_requested", "model_source_forced_c0")
    assert preopen_source.report_fields(choice)["preopen_meta"] is None


def test_duckdb_parquet_bridge_reads_through_the_shared_reader(preopen_fixture, monkeypatch):
    _write(preopen_fixture)
    monkeypatch.setattr(preopen_source, "_parquet_engine", lambda: "duckdb")
    choice = preopen_source.choose("auto", "default", D)
    assert choice.active and choice.engine == "duckdb"
    expected = _expected_report_order(_snapshot(preopen_fixture.root))
    assert choice.snapshot.top(10)["stock_id"].tolist() == expected.loc[expected.tradable, "stock_id"].head(10).tolist()


def test_consumer_checks_reject_inconsistent_tradable_rank(preopen_fixture):
    meta = _write(preopen_fixture)
    path = preopen_fixture.root / meta["snapshot"]
    frame = pd.read_parquet(path) if preopen_source._parquet_engine() != "duckdb" else \
        preopen_source._DuckdbParquetPandas.read_parquet(path)
    top = frame.loc[frame.rank_tradable.eq(1)].index
    frame.loc[top, "rank_tradable"] = 99.0
    frame.to_parquet(path, index=False)
    latest = preopen_fixture.root / "predictions" / "latest.json"
    info = json.loads(latest.read_text(encoding="utf-8"))
    info["snapshot_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    latest.write_text(json.dumps(info), encoding="utf-8")
    assert preopen_source.choose("auto", "default", D).reason == "preopen_rank_inconsistent"


# ---------------------------------------------------------------- end-to-end predict


def test_predict_shows_preopen_top10_when_snapshot_is_fresh(loaded_scope, model, monkeypatch, tmp_path, preopen_fixture):
    meta = _write_ranking_fixture(preopen_fixture)
    source = _snapshot(preopen_fixture.root)
    expected_pool = _expected_report_order(source)
    expected_top = expected_pool.loc[expected_pool.tradable].head(10)
    assert source.top(10)["stock_id"].head(4).tolist() == ["5303", "5202", "5000", "5101"]
    scope = loaded_scope()  # TPEX 落後（T）、TWSE 最新（D）
    captured, payload, html, output, manifest = _run(scope, model, monkeypatch, tmp_path)
    # C0 推論與前瞻帳冊照常執行（備援）。
    assert sorted(set(zip(captured["forecast"].stock_id, captured["forecast"].market))) == sorted(fx.STOCKS)
    assert payload["model_source"] == "preopen" and payload["requested_model_source"] == "auto"
    context = payload["report_context"]
    assert context["model_source"] == "preopen"
    assert context["ranking_status"] == "preopen_model_ranking"
    assert context["ranking_status"] not in reporting.NO_STOCK_RANKING_STATUSES
    assert payload["ranking_policy"] == "probability_return_profit_desc_v1"
    assert payload["profit_shares"] == 1000 and payload["profit_costs_included"] is False
    assert payload["profit_basis"] == "signal_close_times_expected_return"
    assert payload["preopen_meta"]["ranking_policy"] == manifest["preopen_meta"]["ranking_policy"] == payload["ranking_policy"]
    assert context["no_stock_specific_model_signal"] is False
    assert context["c0_ranking_status"] in reporting.NO_STOCK_RANKING_STATUSES | {"model_values_displayed_effect_unknown"}
    # 高機率優先，同機率時漲幅優先，再以每張獲利打破同分。
    assert [row["stock_id"] for row in payload["top10"][:4]] == ["5303", "5202", "5101", "5000"]
    assert [row["stock_id"] for row in payload["top10"]] == expected_top["stock_id"].tolist()
    assert payload["predictions"][0]["stock_id"] == "5404" and not payload["predictions"][0]["tradable"]
    assert all(row["tradable"] is True for row in payload["top10"])
    assert [row["rank_tradable"] for row in payload["top10"]] == list(range(1, len(expected_top) + 1))
    for row, (_, snap) in zip(payload["top10"], expected_top.iterrows()):
        assert row["probability"] == pytest.approx(snap["p_up"]) and row["expected_return"] == pytest.approx(snap["exp_ret"])
        assert row["expected_profit_per_lot"] == pytest.approx(snap["_profit"])
    assert [row["stock_id"] for row in payload["predictions"]] == expected_pool["stock_id"].tolist()
    assert [row["source_rank"] for row in payload["predictions"]] == expected_pool["rank"].tolist()
    assert len(payload["predictions"]) == len(STOCK_IDS)
    assert [row["display_order"] for row in payload["predictions"]] == list(range(1, len(STOCK_IDS) + 1))
    # C0 數值保留在每列（備援追溯）。
    c0_rows = {row["stock_id"]: row for row in payload["predictions"] if row["in_c0_universe"]}
    assert sorted(c0_rows) == sorted(stock for stock, _ in fx.STOCKS)
    assert all(row["c0_probability"] is not None for row in c0_rows.values())
    assert {stock: row["c0_market"] for stock, row in c0_rows.items()} == {stock: market for stock, market in fx.STOCKS}
    # 識別：payload、context、manifest 都帶 model_source 與 preopen_meta（run_id、model_sha256、snapshot_sha256）。
    for container in (payload, context, manifest):
        info = container["preopen_meta"]
        assert container["model_source"] == "preopen"
        assert (info["run_id"], info["model_sha256"], info["snapshot_sha256"]) == (
            meta["run_id"], meta["model_sha256"], meta["snapshot_sha256"])
    assert payload["preopen_meta"]["signal_date"] == D  # 封存原值，不轉日期格式
    assert payload["preopen_gate"] == {"code": "us_up", "label": "前一晚美股收漲",
                                       "gate_us_up": True, "recommended": None}
    # 基準日以開盤前版訊號日為準；C0 各市場分析日改記為 c0_*。
    assert context["base_session"] == D.replace("-", "")
    assert context["target_session"] == NEXT_D.replace("-", "")
    assert "base_session_by_market" not in context
    assert context["c0_base_session_by_market"] == {"TPEX": T, "TWSE": D}
    assert context["preopen_status"]["expected_signal_date"] == D.replace("-", "")
    # HTML：模型來源、describe 顯示版（只在模型來源區寫一次；結尾「｜模型 <雜湊前 12 碼>」內部識別碼、Top10 上方閘門
    # 已寫的美股漲跌段，以及與本次摘要相同的訊號日→目標日不重複）、必要揭露。
    describe = payload["preopen_meta"]["describe"]
    dates = "｜訊號日 " + D.replace("-", "") + " → 目標日 " + NEXT_D.replace("-", "")
    shown = re.sub(r"｜美股收漲｜模型 [^｜]*$", "", describe.replace(dates, ""))
    assert dates in describe and shown != describe and html.count(shown) == 1 and describe not in html
    assert "分析日：" + D.replace("-", "") + "；下一交易日：" + NEXT_D.replace("-", "") + "。" in html
    assert "H1 模型來源：開盤前版" in html
    assert "前一晚美股收漲" in html and "建議日" not in html
    assert "開盤前版可交易 Top10（依上漲機率→預估漲幅%→每張預估獲利）" in html
    assert "開盤前版不可用" not in html
    assert '.stock-table{width:auto}' in html and html.count('<div class="stock-table-wrap">') == 2
    stock_tables = re.findall(r'<table class="stock-table">.*?</table>', html, flags=re.DOTALL)
    assert len(stock_tables) == 2
    headers = "".join(f"<th>{label}</th>" for label in ["上漲機率", "預估漲幅%", PROFIT_HEADER, *PRICE_HEADERS])
    for table in stock_tables:
        assert headers in table
        for cells in [("+15,000.00", "500.00", "515.00"), ("-600.00", "30.00", "29.40")]:
            numbers = "".join(f'<td class="stock-number">{value}</td>' for value in (*cells, "未提供", "未提供"))
            assert numbers in table
    for text in DISCLOSURE_NUMBERS:
        assert text in html
    assert "命中率不代表交易獲利" in html
    # 沒有 recipe 欄位的舊快照沿用 v1 歷史證據，明示新榜效果尚未驗證。
    assert "recipe" not in payload["preopen_meta"]
    disclosure = payload["model_disclosure"]
    assert disclosure["lines"] == V1_LINES[:2] + [OLD_RANKING_SCOPE] + V1_LINES[2:]
    assert disclosure["source"] == V1_SOURCE
    assert (disclosure["recipe"], disclosure["recipe_entry"]) == (None, "h1pre_final_nogc_xs")
    assert context["trading_effect_status"] == REPORT_RANKING_TRADING_EFFECT
    strings = _xlsx_strings(output)
    for text in (OLD_RANKING_SCOPE, REPORT_RANKING_TRADING_EFFECT, "前一晚美股收漲"):
        assert text in html and text in strings
    for text in ("必要揭露（開盤前版 H1）", "可交易名次", "AUC 0.608", meta["run_id"], "依上漲機率→預估漲幅%→每張預估獲利由高到低"):
        assert text in strings
    with zipfile.ZipFile(output) as workbook:
        ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        styles = ET.fromstring(workbook.read("xl/styles.xml"))
        formats = {"4": "#,##0.00"}  # Built-in number format, if the writer uses it.
        formats.update({fmt.get("numFmtId"): fmt.get("formatCode")
                        for fmt in styles.findall(f"{ns}numFmts/{ns}numFmt")})
        xfs = styles.find(f"{ns}cellXfs")
        for name in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"):
            sheet, cells = _xlsx_sheet(workbook, name)
            header = next(address for address, value in cells.items() if value == PROFIT_HEADER)
            assert header.startswith("G")
            assert [cells[column + header[1:]] for column in "EFGHIJK"] == ["上漲機率", "預估漲幅%", PROFIT_HEADER, *PRICE_HEADERS]
            cell_defs = {cell.get("r"): cell for cell in sheet.iter(f"{ns}c")}
            widths = {index: float(col.get("width")) for col in sheet.findall(f"{ns}cols/{ns}col")
                      for index in range(int(col.get("min")), int(col.get("max")) + 1)}
            assert widths[5] < 24 and widths[6] < 30 and widths[7] < 25
            assert all(14 <= widths[index] <= 16 for index in range(8, 12))
            for stock, amount, actual, estimate in (("5101", 15000, 500, 515), ("5505", -600, 30, 29.4)):
                code_cell = next(address for address, value in cells.items() if address.startswith("B") and value == stock)
                row_number = code_cell[1:]
                for column, expected in zip("GHI", (amount, actual, estimate)):
                    address = column + row_number
                    cell = cell_defs[address]
                    assert cell.get("t", "n") == "n" and float(cells[address]) == pytest.approx(expected)
                    if column in "HI":
                        num_fmt = xfs[int(cell.get("s", "0"))].get("numFmtId")
                        assert formats[num_fmt] == "#,##0.00"
                assert cells["J" + row_number] == cells["K" + row_number] == "未提供"
    for text in ("資料日未還原收盤價", "非即時報價", "依漲幅換算的參考值", "除權息日",
                 "現行模型未提供盤中最高價或最低價預測"):
        assert text in html and text in strings
    assert "每張以 1,000 股計" in html and "未扣手續費與稅" in strings
    visible = tmp_path / "visible" / (NEXT_D.replace("-", "") + ".xlsx")
    assert visible.is_file()
    csv_text = (output.parent / "report.csv").read_text(encoding="utf-8-sig")
    assert "可交易名次" in csv_text and "模型來源與必要揭露" in csv_text
    csv_reader = csv.DictReader(csv_text.splitlines())
    start = csv_reader.fieldnames.index("預估漲幅%（小數）")
    assert csv_reader.fieldnames[start:start + 6] == ["預估漲幅%（小數）", PROFIT_HEADER, *PRICE_HEADERS]
    csv_predictions = [row for row in csv_reader if row["股票代碼"] in STOCK_IDS]
    csv_profit = {row["股票代碼"]: row[PROFIT_HEADER] for row in csv_predictions}
    assert csv_profit["5101"] == "+15,000.00" and csv_profit["5505"] == "-600.00"
    assert [row["股票代碼"] for row in csv_predictions] == expected_pool["stock_id"].tolist()
    assert [row["股票代碼"] for row in csv_predictions if row["Top10"] == "是"] == expected_top["stock_id"].tolist()
    latest = json.loads((tmp_path / "ns" / "reports" / "latest.json").read_text(encoding="utf-8"))
    assert latest["model_source"] == "preopen" and latest["preopen_run_id"] == meta["run_id"]


def test_predict_report_ranking_top10_shows_the_same_dates_as_all_stock_rows(loaded_scope, model, monkeypatch, tmp_path,
                                                                              preopen_fixture):
    # 報表排序政策的 top10 是另一份複本：模型來源、資料日、本股目標日、資料提醒要與全股票預測的同一檔相同，
    # Top10 上方的共同說明才不會退回缺欄位的預設字（Excel「本股目標日 未驗證；未提供」、HTML「本股目標日 未提供；未提供」），
    # 與同一頁的已證下一交易日互相矛盾。
    _write_ranking_fixture(preopen_fixture)
    _, payload, html, output, _ = _run(loaded_scope(), model, monkeypatch, tmp_path)
    assert payload["ranking_policy"] == "probability_return_profit_desc_v1" and payload["top10"]
    pool = {(row["market"], row["stock_id"]): row for row in payload["predictions"]}
    for row in payload["top10"]:
        assert {key: row.get(key) for key, _ in reporting.DATA_COLUMNS} == {
            key: pool[(row["market"], row["stock_id"])][key] for key, _ in reporting.DATA_COLUMNS}
    common = ("各檔共同：資料日 " + D.replace("-", "") + "（模型資料日）；本股目標日 " + NEXT_D.replace("-", "") +
              "；快照未提供逐股行情日期。")
    assert reporting._top10_columns(payload)[1] == common and html.count("<p>" + common + "</p>") == 1
    with zipfile.ZipFile(output) as workbook:
        _, top = _xlsx_sheet(workbook, "xl/worksheets/sheet1.xml")
    assert top["A3"] == "已證下一交易日"
    assert [text for text in top.values() if text.startswith("各檔共同：")] == [common]


@pytest.mark.parametrize("recipe,gate,us_status,code,label", [
    (_ABSENT, False, "ok", "us_not_up", "前一晚美股未收漲"),
    (_ABSENT, None, "missing", "unknown", "前一晚美股漲跌未知"),
    (V2_RECIPE, False, "ok", "us_not_up", "前一晚美股未收漲"),
    (UNKNOWN_RECIPE, False, "ok", "us_not_up", "前一晚美股未收漲"),
], ids=["us_down", "us_missing", "v2_us_down", "unknown_recipe_us_down"])
def test_predict_labels_us_status_without_recommendation(loaded_scope, model, monkeypatch, tmp_path, preopen_fixture,
                                                         recipe, gate, us_status, code, label):
    _write(preopen_fixture, recipe=recipe, gate_us_up=gate, us_status=us_status)
    _, payload, html, output, _ = _run(loaded_scope(tpex_index=fx.D_INDEX), model, monkeypatch, tmp_path)
    assert payload["model_source"] == "preopen"
    assert payload["preopen_gate"]["code"] == code and payload["preopen_gate"]["recommended"] is None
    assert label in html and label in _xlsx_strings(output)
    assert "建議日" not in html


def test_predict_discloses_recipe_v2_numbers(loaded_scope, model, monkeypatch, tmp_path, preopen_fixture):
    _write(preopen_fixture, recipe=V2_RECIPE)
    _, payload, html, output, manifest = _run(loaded_scope(), model, monkeypatch, tmp_path)
    context = payload["report_context"]
    assert payload["model_source"] == "preopen" and context["ranking_status"] == "preopen_model_ranking"
    for container in (payload, context, manifest):
        assert container["preopen_meta"]["recipe"] == V2_RECIPE
        assert (container["model_disclosure"]["recipe"], container["model_disclosure"]["recipe_entry"]) == (
            "h1pre_v2_ens", "h1pre_v2_ens")
    assert payload["model_disclosure"]["source"] == "資料出處：" + str(preopen_source.H1_IMPROVE_REPORT)
    assert payload["preopen_gate"] == {"gate_us_up": True, "code": "us_up", "recommended": None,
                                       "label": "前一晚美股收漲"}
    assert context["trading_effect_status"] == REPORT_RANKING_TRADING_EFFECT
    strings = _xlsx_strings(output)
    for text in (*V2_DISCLOSURE_NUMBERS, OLD_RANKING_SCOPE, "前一晚美股收漲", REPORT_RANKING_TRADING_EFFECT):
        assert text in html and text in strings
    for text in V1_ONLY_TEXTS:
        assert text not in html and text not in strings


def test_predict_explicit_recipe_v1_keeps_its_historical_evidence(loaded_scope, model, monkeypatch, tmp_path, preopen_fixture):
    _write(preopen_fixture, recipe=V1_RECIPE)
    _, payload, html, output, manifest = _run(loaded_scope(), model, monkeypatch, tmp_path)
    assert payload["preopen_meta"]["recipe"] == manifest["preopen_meta"]["recipe"] == V1_RECIPE
    assert payload["model_disclosure"]["lines"] == V1_LINES[:2] + [OLD_RANKING_SCOPE] + V1_LINES[2:]
    assert payload["model_disclosure"]["source"] == V1_SOURCE
    assert payload["model_disclosure"]["recipe"] == "h1pre_final_nogc_xs"
    assert payload["preopen_gate"]["label"] == "前一晚美股收漲"
    assert payload["report_context"]["trading_effect_status"] == REPORT_RANKING_TRADING_EFFECT
    for text in (*DISCLOSURE_NUMBERS, OLD_RANKING_SCOPE):
        assert text in html and text in _xlsx_strings(output)


def test_predict_uses_neutral_disclosure_for_unknown_recipe(loaded_scope, model, monkeypatch, tmp_path, preopen_fixture):
    _write(preopen_fixture, recipe=UNKNOWN_RECIPE)
    _, payload, html, output, manifest = _run(loaded_scope(), model, monkeypatch, tmp_path)
    context = payload["report_context"]
    # 未知配方只改揭露文字；模型來源選擇、排序與閘門狀態碼不變。
    assert payload["model_source"] == "preopen" and context["ranking_status"] == "preopen_model_ranking"
    assert payload["preopen_meta"]["recipe"] == UNKNOWN_RECIPE
    disclosure = payload["model_disclosure"]
    assert (disclosure["recipe"], disclosure["recipe_entry"]) == ("h1pre_v9_future", "unknown")
    assert disclosure["title"] == "必要揭露（開盤前版 H1）"
    assert payload["preopen_gate"]["code"] == "us_up"
    assert payload["preopen_gate"]["label"] == "前一晚美股收漲"
    assert context["trading_effect_status"] == REPORT_RANKING_TRADING_EFFECT
    strings = _xlsx_strings(output)
    for text in ("「h1pre_v9_future」", "不在本程式已知的配方清單", "資料出處：無（配方「h1pre_v9_future」沒有對應的驗證報告）",
                 REPORT_RANKING_TRADING_EFFECT):
        assert text in html and text in strings
    for text in (*V1_ONLY_TEXTS, "AUC 0.619", "命中 65.3%", "約為零", "H1改良研究報告_20261021.md"):
        assert text not in html and text not in strings


def test_predict_auto_reuses_an_older_snapshot_with_a_note(loaded_scope, model, monkeypatch, tmp_path, preopen_fixture):
    _write(preopen_fixture, signal_date=T, target_date=D)
    captured, payload, html, output, manifest = _run(loaded_scope(tpex_index=fx.D_INDEX), model, monkeypatch, tmp_path)
    context = payload["report_context"]
    assert payload["model_source"] == manifest["model_source"] == context["model_source"] == "preopen"
    assert payload["preopen_status"]["status"] == "available" and payload["preopen_status"]["reason"] is None
    assert payload["preopen_meta"]["signal_date"] == T and payload["preopen_meta"]["target_date"] == D
    assert context["ranking_status"] == "preopen_model_ranking"
    assert "沿用較舊快照" in html and "沿用較舊快照" in _xlsx_strings(output)
    assert "原目標日" in html and "開盤前版可交易 Top10" in html
    # 快照的美股漲跌屬於快照自己的目標日，不是本次目標日的前一晚。
    label = "前一晚美股收漲（以快照目標日計）"
    assert payload["preopen_gate"] == context["preopen_gate"] == {
        "gate_us_up": True, "code": "us_up", "label": label, "recommended": None}
    assert '<p class="gate gate-unknown">' + label + "</p>" in html and label in _xlsx_strings(output)
    assert {row["snapshot_signal_date"] for row in payload["predictions"] if row["model_source"] == "preopen"} == {T.replace("-", "")}


def test_predict_stale_snapshot_states_original_target_once(loaded_scope, model, monkeypatch, tmp_path, preopen_fixture):
    # 共用 reader 的「沿用較舊快照…保留原目標日」與日期提醒同時出現：HTML、Excel 各只在完整日期提醒寫一次原目標日，
    # 沿用較舊快照警示照列；原始說明保留於報告資料。
    _write(preopen_fixture, signal_date=T, target_date=D)
    _, payload, html, output, _ = _run(loaded_scope(tpex_index=fx.D_INDEX), model, monkeypatch, tmp_path)
    note, strings = payload["preopen_meta"]["target_note_zh"], _xlsx_strings(output)
    signal, original = T.replace("-", ""), D.replace("-", "")
    assert note.startswith(reporting.PREOPEN_DATE_REMINDER + original + "；")
    for text in (html, strings):
        assert text.count(note) == 1 and text.count("原目標日") == 1 and "保留原目標日" not in text
        assert "沿用較舊快照：訊號日 " + signal in text and "訊號日 " + signal + " → 目標日" not in text
    assert "（本報告日曆；" not in html
    assert "保留原目標日 " + original in payload["preopen_meta"]["describe"]


def test_predict_preopen_required_fails_before_forward_ledger(loaded_scope, model, monkeypatch, tmp_path):
    scope = loaded_scope()
    # preopen 模式不可用時，在 C0 推論與前瞻帳冊寫入之前就失敗。
    monkeypatch.setattr(fx.contract, "predict_c0_by_market", lambda *a, **k: pytest.fail("C0 forecast must not run"))
    with pytest.raises(preopen_source.PreopenRequiredError, match="preopen_required_unavailable:preopen_no_latest"):
        _run(scope, model, monkeypatch, tmp_path, source="preopen")
    assert not (tmp_path / "ns").exists()


def test_predict_forced_c0_keeps_old_behaviour_with_fresh_snapshot(loaded_scope, model, monkeypatch, tmp_path,
                                                                   preopen_fixture):
    _write(preopen_fixture)
    monkeypatch.setattr(preopen_source, "load_reader",
                        lambda *a, **k: pytest.fail("forced C0 must not read the preopen snapshot"))
    captured, payload, html, _, manifest = _run(loaded_scope(), model, monkeypatch, tmp_path, source="c0")
    context = payload["report_context"]
    assert payload["model_source"] == "c0" and payload["requested_model_source"] == "c0"
    assert payload["preopen_status"]["status"] == "not_requested"
    assert payload["preopen_meta"] is None
    assert context["base_session_by_market"] == {"TPEX": T, "TWSE": D}
    assert context["ranking_status"] == context["c0_ranking_status"]
    assert "開盤前版不可用" not in html and "H1 模型來源：C0（依設定強制使用 C0" in html
    assert len(payload["predictions"]) == len(fx.STOCKS)
    c0_rows = {(row.market, row.stock_id): row for row in captured["forecast"].itertuples()}
    assert {(row["market"], row["stock_id"]) for row in payload["predictions"]} == {(market, stock) for stock, market in fx.STOCKS}
    for row in payload["predictions"]:
        expected = c0_rows[(row["market"], row["stock_id"])]
        assert row["probability"] == pytest.approx(expected.prob_up)
        assert row["expected_return"] == pytest.approx(expected.expected_return)
    no_signal = (context["ranking_status"] in reporting.NO_STOCK_RANKING_STATUSES
                 or context["no_stock_specific_model_signal"] is True)
    expected_order = sorted(payload["predictions"], key=(
        (lambda row: (row["market"], row["stock_id"])) if no_signal else
        (lambda row: (-row["probability"], -row["expected_return"], row["market"], row["stock_id"]))))
    assert payload["predictions"] == expected_order
    # Top10 alone receives the existing historical comparison presentation fields.
    comparison_fields = {"report_comparison", "report_comparison_rows", "report_comparison_summary"}
    assert len(payload["top10"]) == min(10, len(payload["predictions"]))
    for top_row, prediction in zip(payload["top10"], payload["predictions"][:10]):
        assert comparison_fields.isdisjoint(prediction)
        assert set(top_row) == set(prediction) | comparison_fields
        assert {key: value for key, value in top_row.items() if key not in comparison_fields} == prediction


def test_predict_keeps_preopen_when_snapshot_target_differs_from_verified_session(loaded_scope, model, monkeypatch,
                                                                                 tmp_path, preopen_fixture):
    _write(preopen_fixture, target_date=fx.DATES[fx.D_INDEX + 2])
    _, payload, html, output, _ = _run(loaded_scope(), model, monkeypatch, tmp_path)
    assert payload["model_source"] == "preopen"
    assert payload["preopen_status"]["reason"] is None
    assert "原目標日" in payload["preopen_meta"]["target_note_zh"] and "原目標日" in html
    assert payload["preopen_meta"]["target_date"] == fx.DATES[fx.D_INDEX + 2]
    # 日期提醒接在快照說明的模型雜湊之後；顯示時只去掉雜湊，日期提醒在 HTML 與 Excel 各保留一次。
    note = payload["preopen_meta"]["target_note_zh"]
    assert html.count(note) == 1 and _xlsx_strings(output).count(note) == 1
    assert "｜模型 " not in html and "｜模型 " not in _xlsx_strings(output)


def test_predict_preopen_required_target_mismatch_keeps_preopen(loaded_scope, model, monkeypatch, tmp_path, preopen_fixture):
    _write(preopen_fixture, target_date=fx.DATES[fx.D_INDEX + 2])
    _, payload, html, _, _ = _run(loaded_scope(), model, monkeypatch, tmp_path, source="preopen")
    assert payload["model_source"] == "preopen" and "原目標日" in html
    assert payload["preopen_meta"]["target_date"] == fx.DATES[fx.D_INDEX + 2]


# ---------------------------------------------------------------- report contract units


def _preopen_context(**overrides):
    context = dict(effective_profile="C0", horizon=1, price_basis="adjusted_close_return", model_source="preopen",
                   ranking_status="preopen_model_ranking",
                   preopen_meta={"run_id": "r", "model_sha256": "m" * 64, "snapshot_sha256": "s" * 64})
    context.update(overrides)
    return context


def test_report_contract_requires_preopen_identity_and_ranking():
    with pytest.raises(ValueError, match="current_report_preopen_meta_missing"):
        reporting._current_context(_preopen_context(preopen_meta={"run_id": "r"}), {}, {})
    with pytest.raises(ValueError, match="current_report_preopen_ranking_status_mismatch"):
        reporting._current_context(_preopen_context(ranking_status="all_tied_baseline"), {}, {})
    with pytest.raises(ValueError, match="current_report_preopen_ranking_without_preopen_source"):
        reporting._current_context(_preopen_context(model_source="c0"), {}, {})
    with pytest.raises(ValueError, match="current_report_model_source_invalid"):
        reporting._current_context(_preopen_context(model_source="mix"), {}, {})
    context = reporting._current_context(_preopen_context(), {}, {})
    assert context["trading_effect_status"].startswith("開盤買進 Top10 保留期平均為負")


@pytest.mark.parametrize("meta,expected", [
    (None, "開盤買進 Top10 保留期平均為負；交易效益未證"),
    ({"recipe": V2_RECIPE}, "開盤買進 Top10 保留期平均約為零（約 +0.01%／日）；交易效益未證"),
    ({"recipe": UNKNOWN_RECIPE}, "開盤買進 Top10 保留期報酬未知（配方未知）；交易效益未證"),
], ids=["v1_absent_recipe", "v2", "unknown_recipe"])
def test_trading_effect_status_follows_disclosed_recipe(meta, expected):
    disclosed = _preopen_context(model_disclosure=preopen_source.disclosure_record(meta))
    assert reporting._current_context(disclosed, {}, {})["trading_effect_status"] == expected
    # C0 來源不受配方影響。
    c0 = _preopen_context(model_source="c0", ranking_status="model_values_displayed_effect_unknown",
                          model_disclosure=preopen_source.disclosure_record(meta))
    assert reporting._current_context(c0, {}, {})["trading_effect_status"] == "交易效益未驗"


@pytest.mark.parametrize("meta,entry,declared", [
    (None, "h1pre_final_nogc_xs", None),
    ({}, "h1pre_final_nogc_xs", None),
    ({"recipe": None}, "h1pre_final_nogc_xs", None),
    ({"recipe": V1_RECIPE}, "h1pre_final_nogc_xs", "h1pre_final_nogc_xs"),
    ({"recipe": V2_RECIPE}, "h1pre_v2_ens", "h1pre_v2_ens"),
    ({"recipe": UNKNOWN_RECIPE}, "unknown", "h1pre_v9_future"),
    ({"recipe": {"frozen_sha256": "0" * 64}}, "unknown", ""),
    ({"recipe": "h1pre_v2_ens"}, "unknown", ""),
], ids=["meta_none", "recipe_key_absent", "recipe_null", "v1", "v2", "unknown_name", "recipe_without_name",
        "recipe_not_a_dict"])
def test_disclosure_table_is_keyed_by_snapshot_recipe_name(meta, entry, declared):
    record = preopen_source.disclosure_record(meta)
    assert (record["recipe"], record["recipe_entry"]) == (declared, entry)
    assert record["title"] == "必要揭露（開盤前版 H1）"
    text = "\n".join(record["lines"]) + "\n" + record["source"]
    if entry == "h1pre_final_nogc_xs":
        assert record["lines"] == V1_LINES and record["source"] == V1_SOURCE
        assert record["trading_effect"] == "開盤買進 Top10 保留期平均為負"
        labels = {gate: label for gate, (_, label) in V1_GATE.items()}
    elif entry == "h1pre_v2_ens":
        for number in V2_DISCLOSURE_NUMBERS:
            assert number in text
        assert record["trading_effect"] == "開盤買進 Top10 保留期平均約為零（約 +0.01%／日）"
        labels = {True: "建議日：前一晚美股收漲（保留期此條件下 Top10 命中 65.3%）",
                  False: "非建議日：保留期此條件下 Top10 命中約 49.1%（前一晚美股未收漲）",
                  None: V1_GATE[None][1]}
    else:
        assert "「" + (declared or "（未提供名稱）") + "」" in text and "不在本程式已知的配方清單" in text
        assert record["trading_effect"] == "開盤買進 Top10 保留期報酬未知（配方未知）"
        assert not re.search(r"AUC 0\.\d|為負|約為零|\d+\.\d%", text)
        labels = {True: "建議日：前一晚美股收漲（配方未知：此條件下的保留期命中率未驗證）",
                  False: "非建議日：前一晚美股未收漲（配方未知：此條件下的保留期命中率未驗證）",
                  None: V1_GATE[None][1]}
    if entry != "h1pre_final_nogc_xs":
        for marker in V1_ONLY_TEXTS:
            assert marker not in text
    # 閘門狀態碼不因配方改變；文字依配方。
    for gate, code in ((True, "recommended_day"), (False, "not_recommended_day"), (None, "unknown"), ("x", "unknown")):
        record_gate = preopen_source.gate_record(gate, meta)
        key = gate if gate in (True, False) else None
        assert record_gate == {"gate_us_up": key, "code": code, "label": labels[key], "recommended": gate is True}


@pytest.mark.parametrize("gate,label", [
    (True, "前一晚美股收漲"), (False, "前一晚美股未收漲"), (None, "前一晚美股漲跌未知"),
])
def test_us_label_names_the_day_it_belongs_to(preopen_fixture, gate, label):
    """快照較舊或目標日與本報告日曆不同時，註明美股漲跌以快照目標日計；漲跌未知時沒有日期可註明。"""
    _write(preopen_fixture, gate_us_up=gate, us_status="missing" if gate is None else "ok")
    fresh = preopen_source.confirm_target(preopen_source.choose("auto", "default", D), NEXT_D)
    assert not fresh.gate_is_for_another_day
    assert preopen_source.report_fields(fresh)["preopen_gate"]["label"] == label
    older = preopen_source.choose("auto", "default", NEXT_D)
    other_target = preopen_source.confirm_target(preopen_source.choose("auto", "default", D), "2026-10-21")
    for choice in (older, other_target):
        assert choice.gate_is_for_another_day
        assert preopen_source.report_fields(choice)["preopen_gate"]["label"] == (
            label if gate is None else label + "（以快照目標日計）")


def test_v1_constants_and_single_argument_gate_record_are_unchanged():
    assert list(preopen_source.DISCLOSURE) == V1_LINES and preopen_source.DISCLOSURE_SOURCE == V1_SOURCE
    assert preopen_source.GATE == V1_GATE
    for gate, (code, label) in V1_GATE.items():
        assert preopen_source.gate_record(gate) == {"gate_us_up": gate, "code": code, "label": label,
                                                    "recommended": gate is True}
    long_name = "x" * 200
    shown = preopen_source.disclosure_record({"recipe": {"name": long_name}})
    assert shown["recipe"] == long_name and "「" + "x" * preopen_source.RECIPE_NAME_SHOWN_MAX + "」" in shown["lines"][1]


def test_preopen_top10_holds_only_tradable_rows_when_fewer_than_ten():
    rows = []
    for index, (probability, tradable) in enumerate([(0.7, True), (0.9, False), (0.6, True), (0.5, False), (0.4, True)]):
        rows.append(dict(stock_id=str(1000 + index), market="TWSE", probability=probability, expected_return=0.001,
                         tradable=tradable))
    frame = pd.DataFrame(rows)
    tradable = frame[frame.tradable].sort_values("probability", ascending=False)
    rest = frame[~frame.tradable].sort_values("probability", ascending=False)
    ordered = pd.concat([tradable, rest])
    frame["preopen_display_rank"] = [list(ordered.index).index(index) + 1 for index in frame.index]
    ordered_rows, top10 = reporting._preopen_rows(frame)
    assert [row["stock_id"] for row in top10] == ["1000", "1002", "1004"]
    assert [row["stock_id"] for row in ordered_rows][3:] == ["1001", "1003"]
    broken = frame.assign(preopen_display_rank=[1, 2, 3, 4, 5])
    with pytest.raises(ValueError, match="current_report_preopen_top10_not_tradable_first"):
        reporting._preopen_rows(broken)


def test_report_rankings_keep_nontradable_rows_in_full_pool_and_do_not_estimate_c0_profit(monkeypatch):
    frame = pd.DataFrame([
        dict(stock_id="1000", market="TWSE", probability=0.99, expected_return=0.02, expected_profit_per_lot=2000,
             tradable=True, rank_tradable=1, preopen_display_rank=2, model_source="preopen"),
        dict(stock_id="1001", market="TWSE", probability=0.60, expected_return=0.08, expected_profit_per_lot=8000,
             tradable=True, rank_tradable=2, preopen_display_rank=3, model_source="preopen"),
        dict(stock_id="1002", market="TWSE", probability=1.0, expected_return=0.15, expected_profit_per_lot=15000,
             tradable=False, rank_tradable=None, preopen_display_rank=1, model_source="preopen"),
        dict(stock_id="1003", market="TWSE", probability=0.55, expected_return=0.20,
             tradable=None, rank_tradable=None, preopen_display_rank=4, model_source="c0"),
    ])
    rows, top = reporting._preopen_rows(frame, ranking_policy="probability_return_profit_desc_v1")
    assert [row["stock_id"] for row in rows] == ["1002", "1000", "1001", "1003"]
    assert [row["stock_id"] for row in top] == ["1000", "1001"]
    assert [row["display_order"] for row in top] == [1, 2]

    monkeypatch.setattr(reporting, "_attach_report_comparisons", lambda *args: None)
    context = _preopen_context(model_source="c0", ranking_status="model_values_displayed_effect_unknown",
                               preopen_meta=None)
    def report(predictions, ctx):
        return reporting.prepare_payload(predictions, pd.DataFrame(), {}, {},
                                         pd.Timestamp("2026-10-23T00:00:00Z"), ctx)

    c0 = frame.iloc[:2].assign(model_source="c0", signal_close=[100, 1000])
    payload = report(c0, context)
    assert payload["ranking_policy"] == "probability_return_profit_desc_v1"
    assert [row["stock_id"] for row in payload["predictions"]] == ["1000", "1001"]
    assert all(row["expected_profit_per_lot"] is None for row in payload["predictions"])
    assert "獲利未提供" in payload["profit_note"]
    tied = report(c0.assign(probability=0.5, expected_return=0.0),
                  dict(context, ranking_status="all_tied_predictions"))
    assert tied["ranking_policy"] == "stable_market_code_display_only_no_stock_ranking_signal"
    assert [row["stock_id"] for row in tied["predictions"]] == ["1000", "1001"]


def test_report_ranking_top10_rows_carry_the_date_display_of_the_same_stock_in_the_full_pool():
    # 報表排序政策的 top10 是展示序號重編的複本（不可交易股排在全部股票表前面）；日期顯示欄位要與全部股票表的同一檔相同，
    # 共同說明不得退回缺欄位的預設字（未驗證／未提供）。
    frame = pd.DataFrame([
        dict(stock_id="1002", probability=1.0, expected_return=0.15, expected_profit_per_lot=15000,
             tradable=False, rank_tradable=None, preopen_display_rank=1),
        dict(stock_id="1000", probability=0.99, expected_return=0.02, expected_profit_per_lot=2000,
             tradable=True, rank_tradable=1, preopen_display_rank=2),
        dict(stock_id="1001", probability=0.60, expected_return=0.08, expected_profit_per_lot=8000,
             tradable=True, rank_tradable=2, preopen_display_rank=3),
    ]).assign(market="TWSE", model_source="preopen", signal_close=100.0, snapshot_signal_date="2026-11-12",
              analysis_asof="2026-11-12", target_session_date="2026-11-13")
    context = _preopen_context(analysis_asof="2026-11-12", base_session="2026-11-12", target_session="2026-11-13",
                               calendar_verified=True)
    context["preopen_meta"]["ranking_policy"] = "probability_return_profit_desc_v1"
    payload = reporting.prepare_payload(frame, pd.DataFrame(), {}, {}, pd.Timestamp("2026-11-13T00:00:00Z"), context)
    assert payload["ranking_policy"] == "probability_return_profit_desc_v1"
    pool = {row["stock_id"]: row for row in payload["predictions"]}
    assert [(row["stock_id"], row["display_order"]) for row in payload["top10"]] == [("1000", 1), ("1001", 2)]
    assert [pool[stock]["display_order"] for stock in ("1002", "1000", "1001")] == [1, 2, 3]
    for row in payload["top10"]:
        shown = {key: row.get(key) for key, _ in reporting.DATA_COLUMNS}
        assert shown == {key: pool[row["stock_id"]][key] for key, _ in reporting.DATA_COLUMNS}
        assert shown == {"model_source_text": "開盤前版", "data_date_text": "20261112（模型資料日）",
                         "target_date_text": "20261113", "data_reminder": "快照未提供逐股行情日期"}
    assert reporting._top10_columns(payload)[1] == (
        "各檔共同：資料日 20261112（模型資料日）；本股目標日 20261113；快照未提供逐股行情日期。")


def test_price_projection_uses_each_row_source_date_and_does_not_invent_prices():
    base = {"model_source": "preopen", "snapshot_signal_date": "20261109", "data_date_text": "20261110",
            "signal_close": 23.1, "expected_return": 0.005968067950957916, "expected_profit_per_lot": 137.86,
            "rank_tradable": 1, "expected_high_price": 99, "expected_low_price": 1}
    rows = [
        base,
        dict(base, signal_close=30, expected_return=-0.02, data_date_text="20261109（快照訊號日）"),
        dict(base, model_source="c0", signal_close=100),
        dict(base, signal_close=None),
        dict(base, signal_close=0),
        dict(base, expected_return=-1.01),
        dict(base, signal_close=1e308, expected_return=10),
        dict(base, snapshot_signal_date=None, date=None),
    ]
    payload = {"predictions": rows, "top10": [base], "preopen_meta": {"signal_date": "20261110"},
               "profit_note": "按訊號日未還原收盤價與預估漲幅估算"}
    original = deepcopy(payload)
    view = reporting.with_report_prices(payload)
    estimates = view["predictions"]
    assert payload == original
    assert view["top10"] == [estimates[0]]
    assert estimates[0]["data_date_text"] == estimates[1]["data_date_text"] == "20261109（模型資料日）"
    assert estimates[0]["data_date_close_price"] == 23.1
    assert estimates[0]["expected_close_price"] == pytest.approx(23.23786236966713)
    assert estimates[1]["expected_close_price"] == pytest.approx(29.4)
    assert [row["expected_close_price"] for row in estimates[2:]] == [None] * 6
    assert [row["data_date_close_price"] for row in estimates[2:]] == [None, None, None, 23.1, 1e308, None]
    assert all(row["expected_high_price"] is None and row["expected_low_price"] is None for row in estimates)
    for prior, projected in zip(rows, estimates, strict=True):
        assert [projected[key] for key in ("expected_return", "expected_profit_per_lot", "rank_tradable")] == [
            prior[key] for key in ("expected_return", "expected_profit_per_lot", "rank_tradable")]
    assert view["profit_note"] == "按資料日未還原收盤價與預估漲幅估算"


def test_html_shows_snapshot_declared_target_only_when_calendar_unverified(tmp_path):
    row = dict(stock_id="2330", market="TWSE", name="台積電", probability=0.6, expected_return=0.01,
               tradable=True, rank_tradable=1, display_order=1)
    payload = {"model_source": "preopen", "predictions": [row], "top10": [row], "coverage": [],
               "meta": {"asof": "20261016", "warnings": []}, "generated_at": None,
               "preopen_meta": {"target_date": "2026-10-19", "describe": "d", "run_id": "r"},
               "preopen_gate": {"code": "recommended_day", "label": "建議日：前一晚美股收漲"},
               "model_disclosure": {"title": "必要揭露（開盤前版 H1）", "lines": ["x"], "source": "s"},
               "report_context": {"target_session": None, "base_session": "20261016"}}
    unverified = tmp_path / "unverified.html"
    reporting._write_html(unverified, payload)
    assert "未驗證；保留空值（開盤前版快照宣告目標日 20261019，未經本程式日曆驗證）" in unverified.read_text(encoding="utf-8")
    payload["report_context"]["target_session"] = "20261019"
    verified = tmp_path / "verified.html"
    reporting._write_html(verified, payload)
    assert "快照宣告目標日" not in verified.read_text(encoding="utf-8")


# ---------------------------------------------------------------- CHECK_ENV


def test_check_preopen_reports_availability_and_fails_only_when_required(preopen_fixture, capsys):
    _write(preopen_fixture)
    summary = app.check_preopen(D)
    assert summary["status"] == "available" and summary["preopen_meta"]["run_id"].startswith("fixture_")
    assert "開盤前版快照可用" in capsys.readouterr().out
    stale = app.check_preopen(NEXT_D, "auto", "default")
    assert stale["reason"] is None and stale["status"] == "available" and "沿用較舊快照" in stale["line"]
    assert stale["gate"]["label"] == "前一晚美股收漲（以快照目標日計）"
    assert app.check_preopen(NEXT_D, "preopen", "cli")["status"] == "available"
    # 檢查不寫任何檔案。
    files = sorted(path.relative_to(preopen_fixture.root).as_posix() for path in preopen_fixture.root.rglob("*") if path.is_file())
    stem = "predictions/" + D + "/fixture_" + D.replace("-", "")
    assert files == [stem + ".csv", stem + ".parquet", "predictions/latest.json"]


@pytest.mark.parametrize("recipe", [_ABSENT, V2_RECIPE, UNKNOWN_RECIPE],
                         ids=["v1_absent_recipe", "v2", "unknown_recipe"])
def test_check_preopen_reports_neutral_us_status(preopen_fixture, capsys, recipe):
    _write(preopen_fixture, recipe=recipe)
    summary = app.check_preopen(D)
    assert summary["status"] == "available" and summary["gate"]["code"] == "us_up"
    assert summary["gate"]["label"] == "前一晚美股收漲" and summary["gate"]["recommended"] is None
    if recipe is _ABSENT:
        assert "recipe" not in summary["preopen_meta"]
    else:
        assert summary["preopen_meta"]["recipe"] == recipe
    assert "開盤前版快照可用" in capsys.readouterr().out

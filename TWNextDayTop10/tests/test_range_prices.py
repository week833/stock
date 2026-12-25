"""預估最高價／最低價（區間模型，選用）：range_source 轉接與報告換算。

- conftest 預設把區間模型指向不存在的路徑；這裡以暫存的假模組驗證接線。假模組的價格公式與 MIX
  range_head.price_band 相同，最後一項測試在 MIX 模組存在時直接比對兩者。
- 端到端測試沿用 test_preopen_model_source 的合成流程（app.predict → report → HTML／CSV／Excel）。
"""
from __future__ import annotations

import csv
import zipfile
from copy import deepcopy

import pandas as pd
import pytest

import test_preopen_model_source as preopen_case  # noqa: E402  (also puts PROJECT / shared tests on sys.path)
from test_c0_per_market_asof import loaded_scope, model  # noqa: E402,F401  (pytest fixtures)
from test_available_data_display import _xlsx_sheet  # noqa: E402
import range_source  # noqa: E402
import reporting  # noqa: E402

UP, DOWN = 0.02, 0.03
FAKE_MODULE = '''
import hashlib

LIMIT = 0.10


def sha256_file(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


def price_band(signal_close, expected_return, up, down):
    values = (signal_close, expected_return, up, down)
    if any(value is None or isinstance(value, bool) for value in values):
        return None, None
    close, change, up, down = (float(value) for value in values)
    if any(value != value for value in (close, change, up, down)) or close <= 0 or up < 0 or down < 0:
        return None, None
    change = min(max(change, -LIMIT), LIMIT)
    return close * (1.0 + min(change + up, LIMIT)), close * (1.0 + max(change - down, -LIMIT))


def estimate(panel, *, root=None, asof=None):
    last = {}
    for stock, market, day in zip(panel["stock_id"], panel["market"], panel["session_date"]):
        key, day = (str(stock), str(market).upper()), str(day)[:10]
        if asof is not None and day > str(asof)[:10]:
            continue
        if key not in last or day > last[key]:
            last[key] = day
    values = {(stock, market, day): (0.02, 0.03) for (stock, market), day in last.items()}
    return values, {"schema": "fake-range-head", "status": "ok", "reason": None, "model_sha256": "f" * 64,
                    "trained_through": "2026-01-01", "holdout": None, "rows": len(values),
                    "asof": str(asof)[:10] if asof is not None else None}
'''


@pytest.fixture()
def fake_range_head(tmp_path, monkeypatch):
    path = tmp_path / "fake_range_head.py"
    path.write_text(FAKE_MODULE, encoding="utf-8")
    monkeypatch.setenv(range_source.MODULE_ENV, str(path))
    monkeypatch.setattr(range_source, "_MODULES", {})
    return path


def _row(**overrides):
    base = {"model_source": "preopen", "snapshot_signal_date": "20261109", "data_date_text": "20261109（模型資料日）",
            "signal_close": 100.0, "expected_return": 0.01, "range_up": UP, "range_down": DOWN,
            "expected_high_price": 999, "expected_low_price": 1}
    return dict(base, **overrides)


def _prices(row):
    return tuple(row[key] for key in ("expected_close_price", "expected_high_price", "expected_low_price"))


def test_rows_with_estimates_get_ordered_prices_inside_the_daily_limit(fake_range_head):
    rows = [
        _row(),                                            # 100 → 收 101、高 103、低 98
        _row(expected_return=0.095, range_up=0.03),        # 高價不超過漲停
        _row(expected_return=-0.09, range_down=0.05),      # 低價不低於跌停
        _row(range_up=0.0, range_down=0.0),                # 幅度為零：高＝低＝預估收盤
        _row(expected_return=0.2, range_up=0.01),          # 預估漲幅超過漲停：高、低仍包住預估收盤
        _row(range_up=None),                               # 估計不完整
        _row(range_down=-0.01),                            # 幅度不可為負
        _row(model_source="c0"),                           # 其他來源不套用
        _row(signal_close=None),                           # 沒有可換算的收盤價
    ]
    payload = {"predictions": rows, "top10": [rows[0]]}
    original = deepcopy(payload)
    view = reporting.with_report_prices(payload)
    assert payload == original
    shown = view["predictions"]
    assert view["top10"] == [shown[0]]
    assert _prices(shown[0]) == pytest.approx((101.0, 103.0, 98.0))
    assert _prices(shown[1]) == pytest.approx((109.5, 110.0, 106.5))
    assert _prices(shown[2]) == pytest.approx((91.0, 93.0, 90.0))
    assert _prices(shown[3]) == pytest.approx((101.0, 101.0, 101.0))
    assert _prices(shown[4]) == pytest.approx((120.0, 120.0, 107.0))
    for row in shown[:5]:
        assert row["expected_low_price"] <= row["expected_close_price"] <= row["expected_high_price"]
    for row in shown[5:]:
        assert row["expected_high_price"] is None and row["expected_low_price"] is None
    assert shown[5]["expected_close_price"] == pytest.approx(101.0)
    assert view["price_display_note"] == reporting.PRICE_RANGE_NOTE
    assert "中位估計" in reporting.PRICE_RANGE_NOTE and "不是保證區間" in reporting.PRICE_RANGE_NOTE
    assert "現行模型未提供盤中最高價或最低價預測" not in reporting.PRICE_RANGE_NOTE
    assert reporting.PRICE_RANGE_NOTE.startswith(reporting.PRICE_DISPLAY_NOTE[:40])


def test_without_module_the_columns_stay_empty_and_the_note_is_unchanged():
    # conftest 把模組指向不存在的路徑：帶著估計的列也只留空兩欄，說明維持原文，報告不受影響。
    assert range_source.band_function() is None
    view = reporting.with_report_prices({"predictions": [_row()], "top10": []})
    row = view["predictions"][0]
    assert row["expected_close_price"] == pytest.approx(101.0)
    assert row["expected_high_price"] is None and row["expected_low_price"] is None
    assert view["price_display_note"] == reporting.PRICE_DISPLAY_NOTE
    frame = pd.DataFrame([{"stock_id": "1111", "market": "TWSE", "snapshot_signal_date": "2026-11-09",
                           "model_source": "preopen"}])
    for panel in (frame, None):
        attached, info = range_source.attach(frame, panel)
        assert attached is frame and "range_up" not in frame
        assert info["status"] == "unavailable" and info["reason"] and info["attached_rows"] == 0


def test_attach_marks_only_preopen_rows_of_the_estimated_day(fake_range_head):
    panel = pd.DataFrame([
        {"stock_id": "1111", "market": "TWSE", "session_date": "2026-11-06"},
        {"stock_id": "1111", "market": "TWSE", "session_date": "2026-11-09"},
        {"stock_id": "3333", "market": "TPEX", "session_date": "2026-11-06"},   # 行情落後一日
    ])
    frame = pd.DataFrame([
        {"stock_id": "1111", "market": "TWSE", "snapshot_signal_date": "2026-11-09", "model_source": "preopen"},
        {"stock_id": "3333", "market": "tpex", "snapshot_signal_date": "2026-11-09", "model_source": "preopen"},
        {"stock_id": "5000", "market": "TWSE", "snapshot_signal_date": "2026-11-09", "model_source": "preopen"},
        {"stock_id": "1111", "market": "TWSE", "snapshot_signal_date": "2026-11-09", "model_source": "c0"},
    ])
    before = frame.copy()
    attached, info = range_source.attach(frame, panel)
    pd.testing.assert_frame_equal(frame, before)
    assert attached is not frame
    assert attached["range_up"].isna().tolist() == [False, True, True, True]
    assert attached["range_down"].isna().tolist() == [False, True, True, True]
    assert (attached["range_up"].iloc[0], attached["range_down"].iloc[0]) == (UP, DOWN)
    assert info["status"] == "ok" and info["rows"] == 2 and info["attached_rows"] == 1
    assert info["asof"] == "2026-11-09"
    assert info["model_sha256"] == "f" * 64 and len(info["module_sha256"]) == 64
    assert info["module"] == str(fake_range_head.resolve())
    # 沿用較舊快照（行情已多出之後的交易日）：仍以快照訊號日估計，不看之後的行情。
    newer = pd.concat([panel, pd.DataFrame([{"stock_id": "1111", "market": "TWSE", "session_date": "2026-11-10"}])],
                      ignore_index=True)
    attached, info = range_source.attach(frame, newer)
    assert attached["range_up"].isna().tolist() == [False, True, True, True]
    assert info["asof"] == "2026-11-09" and info["attached_rows"] == 1
    # 行情讀不到所需欄位、或沒有開盤前版的列：只記錄原因，不拋例外。
    attached, info = range_source.attach(frame, pd.DataFrame({"stock_id": ["1111"]}))
    assert attached is frame and info["status"] == "unavailable" and "KeyError" in info["reason"]
    c0_only = frame.assign(model_source="c0")
    attached, info = range_source.attach(c0_only, panel)
    assert attached is c0_only and info["status"] == "unavailable" and info["attached_rows"] == 0
    attached, info = range_source.attach(frame.drop(columns=["model_source"]), panel)
    assert "range_up" not in attached and info["status"] == "unavailable" and "KeyError" in info["reason"]


def test_predict_report_shows_the_estimates_in_every_format(loaded_scope, model, monkeypatch, tmp_path,  # noqa: F811
                                                             preopen_fixture, fake_range_head):
    preopen_case._write_ranking_fixture(preopen_fixture)
    scope = loaded_scope()  # TWSE 最新日 D（＝快照訊號日）；TPEX 落後到 T，不會有當日估計
    captured, payload, html, output, manifest = preopen_case._run(scope, model, monkeypatch, tmp_path)
    info = payload["report_context"]["range_head"]
    assert info["status"] == "ok" and info["attached_rows"] == 2 and info["model_sha256"] == "f" * 64
    assert manifest["report_context"]["range_head"]["attached_rows"] == 2
    rows = {row["stock_id"]: row for row in payload["predictions"]}
    assert len(rows) == len(payload["predictions"])
    with_prices = sorted(stock for stock, row in rows.items() if row["expected_high_price"] is not None)
    assert with_prices == ["1111", "2222"]
    for stock in with_prices:
        row = rows[stock]
        close, change = row["data_date_close_price"], min(max(row["expected_return"], -0.10), 0.10)
        assert row["model_source"] == "preopen" and (row["range_up"], row["range_down"]) == (UP, DOWN)
        assert row["expected_high_price"] == pytest.approx(max(close * (1 + min(change + UP, 0.10)), row["expected_close_price"]))
        assert row["expected_low_price"] == pytest.approx(min(close * (1 + max(change - DOWN, -0.10)), row["expected_close_price"]))
        assert row["expected_low_price"] <= row["expected_close_price"] <= row["expected_high_price"]
    for stock, row in rows.items():
        if stock not in with_prices:
            assert row["expected_high_price"] is None and row["expected_low_price"] is None
    for row in payload["top10"]:
        assert _prices(row) == _prices(rows[row["stock_id"]])
    assert payload["price_display_note"] == reporting.PRICE_RANGE_NOTE
    assert reporting.PRICE_RANGE_NOTE in html and "現行模型未提供盤中最高價或最低價預測" not in html
    high_text = f"{rows['1111']['expected_high_price']:,.2f}"
    assert high_text in html
    # CSV：數值照實寫出，沒有估計的列仍是「未提供」。
    with (output.parent / "report.csv").open(encoding="utf-8-sig", newline="") as handle:
        lines = {line["股票代碼"]: line for line in csv.DictReader(handle) if line["資料類型"] == "全部已分析股票"}
    assert float(lines["1111"]["預估最高價（元）"]) == pytest.approx(rows["1111"]["expected_high_price"])
    assert float(lines["2222"]["預估最低價（元）"]) == pytest.approx(rows["2222"]["expected_low_price"])
    assert lines["3333"]["預估最高價（元）"] == lines["3333"]["預估最低價（元）"] == "未提供"
    # Excel：有估計的列是數字儲存格，其餘維持「未提供」；價格欄說明改為區間估計的讀法。
    strings = preopen_case._xlsx_strings(output)
    assert "中位估計" in strings and "現行模型未提供盤中最高價或最低價預測" not in strings
    with zipfile.ZipFile(output) as workbook:
        seen = 0
        for name in ("xl/worksheets/sheet1.xml", "xl/worksheets/sheet2.xml"):
            _, cells = _xlsx_sheet(workbook, name)
            header = next(address for address, value in cells.items() if value == "預估最高價（元）")
            column, low_column = header[0], chr(ord(header[0]) + 1)
            assert cells[low_column + header[1:]] == "預估最低價（元）"
            number = int(header[1:]) + 1  # 表頭下方連續的股票列（B 欄為股票代碼）
            while cells.get("B" + str(number)) in rows:
                stock = cells["B" + str(number)]
                if stock in with_prices:
                    assert float(cells[column + str(number)]) == pytest.approx(rows[stock]["expected_high_price"])
                    assert float(cells[low_column + str(number)]) == pytest.approx(rows[stock]["expected_low_price"])
                    seen += 1
                else:
                    assert cells[column + str(number)] == cells[low_column + str(number)] == "未提供"
                number += 1
            assert number > int(header[1:]) + 1
        assert seen >= 2


def test_fake_formula_matches_the_mix_range_head_when_it_is_installed(fake_range_head):
    if not range_source.DEFAULT_MODULE.is_file():
        pytest.skip("MIX range head module is not installed on this machine")
    real = range_source.load_module(range_source.DEFAULT_MODULE).price_band
    fake = range_source.load_module(fake_range_head).price_band
    for close in (8.5, 100.0, 2175.0):
        for change in (-0.2, -0.09, -0.004, 0.0, 0.013, 0.095, 0.2):
            for up, down in ((0.0, 0.0), (0.02, 0.03), (0.12, 0.2), (0.05, 0.0)):
                assert real(close, change, up, down) == pytest.approx(fake(close, change, up, down))
    for bad in ((None, 0.01, 0.02, 0.03), (100.0, None, 0.02, 0.03), (100.0, 0.01, -0.02, 0.03), (0.0, 0.01, 0.02, 0.03)):
        assert real(*bad) == fake(*bad) == (None, None)

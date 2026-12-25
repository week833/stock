"""H1 開盤前版疊加：新鮮度、回退原因、來源開關、C0 與選定模型兩條路徑的封存與呈現。

所有快照都由 shared\\stock_daily_preopen_fixture.write_fixture 寫在 tmp_path；不讀正式快照根目錄。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path

import pytest

import single_stock_preopen as preopen
import stock_candidate_report as report
import tw_single_stock_c0 as single
from stock_daily_preopen_fixture import write_fixture

# The real renderer, captured before any fixture replaces it with a byte stub.
REAL_C0_PDF = single._pdf

STOCK_6488 = {"stock_id": "6488", "stock_name": "環球晶", "market": "TPEx"}
STOCK_2330 = {"stock_id": "2330", "stock_name": "台積電", "market": "TWSE"}

from test_single_current_c0 import current_case  # noqa: E402,F401  (shared C0 adapter fixture)
from test_stock_candidate_report import formal_payload, payload  # noqa: E402,F401


@pytest.fixture
def snapshot_root(tmp_path, monkeypatch):
    root = tmp_path / "preopen"
    monkeypatch.setenv("STOCK_DAILY_PREOPEN_ROOT", str(root))
    return root


def _native_json(value):
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


# 快照 manifest（latest.json）的 recipe 欄位：舊快照沒有（_ABSENT）＝ v1；暫存產製程式寫 {"name", "frozen_sha256"}。
_ABSENT = object()
V1_RECIPE = {"name": "h1pre_final_nogc_xs", "frozen_sha256": "e53c2416b63d8273162c3618564813cd13145052e5ac30f5c3c375fb48c3b28f"}
V2_RECIPE = {"name": "h1pre_v2_ens", "frozen_sha256": "84343f31a101ac30c04a2ec997d89f4517ccc2623a3843918a93ca0671409882"}
UNKNOWN_RECIPE = {"name": "h1pre_v9_future", "frozen_sha256": "0" * 64}
V1_NEEDLES = ("59.0%", "55.9%", "0.608", "63.5%", "55.6%", "-0.04%", "平均報酬為負", "校正報告_20261018.md")
V2_NEEDLES = ("60.0%", "56.1%", "0.619", "65.3%", "49.1%", "57.1%", "+0.01%", "2.71%", "191 個交易日",
              "H1改良研究報告_20261021.md")


def _set_recipe(root, recipe):
    """改寫 latest.json 的 recipe 欄位（_ABSENT：移除，即舊快照）；snapshot_sha256 只涵蓋 parquet，不受影響。"""
    latest = root / "predictions" / "latest.json"
    meta = json.loads(latest.read_text(encoding="utf-8"))
    meta.pop("recipe", None)
    if recipe is not _ABSENT:
        meta["recipe"] = recipe
    latest.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return meta


# ---------------------------------------------------------------- source switch


def test_source_switch_precedence_and_validation(monkeypatch):
    monkeypatch.delenv(preopen.SOURCE_ENV, raising=False)
    assert preopen.resolve_source() == "auto"
    monkeypatch.setenv(preopen.SOURCE_ENV, " C0 ")
    assert preopen.resolve_source() == "c0"
    assert preopen.resolve_source("preopen") == "preopen"  # 命令列優先
    with pytest.raises(ValueError, match="h1_source_invalid"):
        preopen.resolve_source("mix")
    monkeypatch.setenv(preopen.SOURCE_ENV, "bogus")
    with pytest.raises(ValueError, match="h1_source_invalid:bogus") as caught:
        preopen.resolve_source()
    assert str(caught.value) == "H1 來源設定無效：bogus（僅接受 auto、preopen、c0）：h1_source_invalid:bogus"


def test_c0_source_docs_require_restart_instead_of_promising_the_old_report():
    """c0 只是不加開盤前版區塊，不是改版前的報告，也不能代替重啟常駐 Telegram 服務。

    文件曾寫 c0「報告與改版前相同」、可供尚未重啟的常駐程式驗證；報告改版後選定模型報告（H1 與 H63）的章節都變了，
    照做會讓報告全數驗證失敗、不交付。實際行為見 test_selected_forced_c0_leaves_formal_payload_unchanged。
    """
    readme = (Path(preopen.__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")
    switch = next(line for line in readme.splitlines() if line.startswith("- 來源開關："))
    docs = {"single_stock_preopen": preopen.__doc__, "selected_h1_overlay": preopen.selected_h1_overlay.__doc__,
            "_preopen_fields": single._preopen_fields.__doc__, "README 來源開關": switch}
    for name, text in docs.items():
        for stale in ("改版前", "尚未重啟", "same as before"):
            assert stale not in text, (name, stale)
    assert "報告不含開盤前版區塊" in switch
    for needle in ("不論哪種來源模式", "重啟常駐 Telegram 服務", "c0 不能代替重啟"):
        assert needle in preopen.__doc__, needle


# ---------------------------------------------------------------- block contents and fallbacks


def test_fresh_snapshot_row_is_used_with_ranks_gate_describe_and_disclosure(snapshot_root):
    import pandas as pd
    import stock_daily_preopen_reader as reader

    stock_ids = ["2330", "2317", "2454", "6488", "3008", "1101"]
    meta = write_fixture(snapshot_root, stock_ids=stock_ids)
    path = snapshot_root / meta["snapshot"]
    frame = pd.read_parquet(path)
    frame["p_up"] = [0.9, 0.6, 0.6, 0.6, 0.6, 0.6]
    frame["exp_ret"] = [0.01, 0.04, 0.03, 0.03, 0.03, 0.03]
    frame["signal_close"] = [100.0, 100.0, 300.0, 200.0, 0.0, 150.0]
    frame["adj_close"] = 900.0
    frame["rank"] = [1, 2, 5, 3, 6, 4]
    frame["rank_tradable"] = [1, 2, 5, 3, None, 4]
    frame["tradable"] = [True, True, True, True, False, True]
    frame.to_parquet(path, index=False)
    meta["snapshot_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (snapshot_root / "predictions" / "latest.json").write_text(json.dumps(meta), encoding="utf-8")

    block = preopen.build_h1_block(STOCK_6488, "2026-10-16", base_target_date="2026-10-19")
    snap = reader.load_latest(snapshot_root, expected_signal_date="2026-10-16")
    row = snap.row("6488")
    assert block["status"] == "used" and block["display_source"] == "preopen" and block["reason"] is None
    assert block["p_up"] == pytest.approx(row["p_up"]) and block["exp_ret"] == pytest.approx(row["exp_ret"])
    assert block["rank"] == block["rank_tradable"] == 4
    assert block["row"]["rank"] == block["row"]["rank_tradable"] == row["rank"] == 3
    assert block["row_rank_source"] == "snapshot"
    assert block["ranking_policy"] == block["meta"]["ranking_policy"] == "probability_return_profit_desc_v1"
    assert (block["universe_rows"], block["tradable_rows"]) == (6, 5)
    assert block["expected_profit_per_lot"] == pytest.approx(6000)
    assert block["row"]["signal_close"] == 200 and block["row"]["adj_close"] == 900
    assert "expected_profit_per_lot" not in block["row"]
    assert block["profit_basis"] == "signal_close_times_expected_return"
    assert block["profit_shares"] == 1000 and block["profit_costs_included"] is False
    ranks = {stock_id: preopen.build_h1_block({"stock_id": stock_id}, "2026-10-16") for stock_id in stock_ids}
    assert [ranks[stock_id]["rank"] for stock_id in stock_ids] == [1, 2, 3, 4, 6, 5]
    assert ranks["3008"]["expected_profit_per_lot"] is None
    assert "預估收盤報酬 +3.00%，每張預估獲利（元） +6,000.00" in preopen.display_lines(block)[0]
    assert block["in_tradable_top10"] is True
    assert block["gate_us_up"] is True and block["gate_us_up_zh"] == "前一晚美股收漲"
    assert block["us_overnight_status"] == "ok"
    assert "美股收漲" in block["describe"] and "建議日" not in block["describe"]
    disclosure = dict(block["disclosure_rows"])
    assert "上漲機率由高到低" in disclosure["排名依據"] and "本榜未另回測" in disclosure["排名依據"]
    assert "1,000 股" in disclosure["獲利口徑"] and "未扣手續費與稅" in disclosure["獲利口徑"]
    assert "舊的機率→漲幅排序（未比獲利）" in dict(block["disclosure_rows"])["可交易 Top10 命中率"]
    assert block["meta"]["run_id"] == meta["run_id"] and block["meta"]["snapshot_sha256"] == meta["snapshot_sha256"]
    assert block["target_date"] == "2026-10-19" and block["target_date_consistent"] is True
    assert block["fixture"] is True
    facts = block["disclosure"]
    assert (facts["holdout_direction_accuracy"], facts["always_down_accuracy"], facts["holdout_auc"]) == (0.590, 0.559, 0.608)
    assert (facts["us_up_day_tradable_top10_hit_rate"], facts["all_days_tradable_top10_hit_rate"]) == (0.635, 0.556)
    assert facts["next_open_buy_top10_mean_daily_return"] < 0
    assert "校正報告_20261018.md" in facts["source"]
    text = json.dumps(block["disclosure_rows"], ensure_ascii=False)
    for needle in ("59.0%", "55.9%", "0.608", "63.5%", "55.6%", "-0.04%", "命中率不代表交易獲利", "下一交易日收盤相對訊號日收盤"):
        assert needle in text
    assert _native_json(block) == block  # 封存摘要需要原生 JSON 樹


# ---------------------------------------------------------------- disclosure by snapshot recipe


def test_v1_disclosure_is_todays_exact_text():
    """v1（含沒有 recipe 欄位的舊快照）的揭露與改版前逐字相同。"""
    assert (preopen.RECIPE_V1, preopen.RECIPE_V2) == ("h1pre_final_nogc_xs", "h1pre_v2_ens")
    assert preopen.DISCLOSURE == {
        "target_zh": "下一交易日收盤相對訊號日收盤的方向（收盤對收盤）",
        "holdout_period": "2026-01～2026-10",
        "holdout_direction_accuracy": 0.590,
        "always_down_accuracy": 0.559,
        "holdout_auc": 0.608,
        "us_up_day_tradable_top10_hit_rate": 0.635,
        "all_days_tradable_top10_hit_rate": 0.556,
        "next_open_buy_top10_mean_daily_return": -0.0004,
        "source": str(preopen.CALIBRATION_REPORT),
    }
    assert preopen.DISCLOSURE_ROWS == (
        ("預測目標", "下一交易日收盤相對訊號日收盤的方向（收盤對收盤），不是開盤價、盤中價格或可成交報酬。"),
        ("保留期方向準確率", "2026-01～10 保留期 59.0%（一律猜跌 55.9%），AUC 0.608。"),
        ("可交易 Top10 命中率", "只在前一晚美股收漲日選出的可交易 Top10 命中 63.5%；不分日子為 55.6%。"),
        ("交易提醒", "若在隔日開盤買進，Top10 平均報酬為負（約 -0.04%／日）；命中率不代表交易獲利。"),
        ("資料出處", str(preopen.CALIBRATION_REPORT)),
    )
    assert preopen.CAPTION_DISCLOSURE == ("揭露：預測下一交易日收盤相對訊號日收盤的方向；保留期（2026-01～10）方向準確率59.0%"
                                          "（一律猜跌55.9%）、AUC 0.608；美股收漲日可交易Top10命中63.5%，全部日子55.6%；"
                                          "隔日開盤買進Top10平均約-0.04%／日，命中率不代表交易獲利。")
    assert str(preopen.CALIBRATION_REPORT).endswith("calibration_20261018\\report\\校正報告_20261018.md")
    assert preopen.DISCLOSURES[preopen.RECIPE_V1] == {
        "facts": preopen.DISCLOSURE, "rows": preopen.DISCLOSURE_ROWS, "caption": preopen.CAPTION_DISCLOSURE}


@pytest.mark.parametrize("meta,recipe,known", [
    ({}, "h1pre_final_nogc_xs", True),                                    # 舊快照：沒有 recipe 欄位
    ({"recipe": None}, "h1pre_final_nogc_xs", True),
    ({"recipe": V1_RECIPE}, "h1pre_final_nogc_xs", True),
    ({"recipe": V2_RECIPE}, "h1pre_v2_ens", True),
    ({"recipe": UNKNOWN_RECIPE}, "h1pre_v9_future", False),
    ({"recipe": {"frozen_sha256": "0" * 64}}, "未提供", False),            # 缺 name
    ({"recipe": {"name": " "}}, "未提供", False),
    ({"recipe": "h1pre_v2_ens"}, "h1pre_v2_ens", False),                  # 不是 dict：格式不符，不猜
    ({"recipe": {"name": "配方\n\x00x"}}, "????x", False),                # 只顯示可列印 ASCII
    ({"recipe": {"name": "v" * 100}}, "v" * 64, False),                   # 最長 64 字
], ids=["absent", "null", "v1", "v2", "unknown", "no_name", "blank", "not_dict", "non_ascii", "long"])
def test_disclosure_for_picks_the_entry_by_recipe_name(meta, recipe, known):
    chosen = preopen.disclosure_for(meta)
    assert chosen["recipe"] == recipe and chosen["known"] is known
    text = json.dumps([chosen["rows"], chosen["caption"]], ensure_ascii=False)
    if recipe == preopen.RECIPE_V1:
        assert (chosen["facts"], chosen["rows"], chosen["caption"]) == (
            preopen.DISCLOSURE, preopen.DISCLOSURE_ROWS, preopen.CAPTION_DISCLOSURE)
    elif known:
        assert (chosen["facts"], chosen["rows"], chosen["caption"]) == (
            preopen.DISCLOSURE_V2, preopen.DISCLOSURE_ROWS_V2, preopen.CAPTION_DISCLOSURE_V2)
        for needle in ("60.0%", "56.1%", "0.619", "65.3%", "49.1%", "57.1%", "+0.01%"):
            assert needle in chosen["caption"]
    else:
        assert chosen["facts"] == {"target_zh": preopen.DISCLOSURE["target_zh"], "recipe": recipe, "recipe_known": False}
        assert f"配方「{recipe}」" in chosen["rows"][1][1] and "配方未知" in chosen["rows"][1][1]
        assert f"配方「{recipe}」未知" in chosen["caption"] and "命中率不代表交易獲利" in chosen["caption"]
        for needle in (*V1_NEEDLES, *V2_NEEDLES):
            assert needle not in text  # 不顯示也不沿用任何配方的數字
        assert recipe == "未提供" or (len(recipe) <= 64 and all(" " <= ch <= "~" for ch in recipe))


@pytest.mark.parametrize("case", ["absent", "v1", "v2", "unknown"])
def test_block_disclosure_follows_the_snapshot_recipe(snapshot_root, case):
    """揭露依快照 manifest 的 recipe.name 選擇；除揭露與 meta.recipe 外，區塊內容完全不變。"""
    recipe = {"absent": _ABSENT, "v1": V1_RECIPE, "v2": V2_RECIPE, "unknown": UNKNOWN_RECIPE}[case]
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    baseline = preopen.build_h1_block(STOCK_6488, "2026-10-16", base_target_date="2026-10-19")
    _set_recipe(snapshot_root, recipe)
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16", base_target_date="2026-10-19")
    assert block["status"] == "used" and block["display_source"] == "preopen" and block["reason"] is None

    def rest(item):
        return {key: value for key, value in item.items() if key not in ("disclosure", "disclosure_rows", "meta")}

    assert rest(block) == rest(baseline)
    assert {k: v for k, v in block["meta"].items() if k != "recipe"} == {
        k: v for k, v in baseline["meta"].items() if k != "recipe"}
    if recipe is _ABSENT:
        assert "recipe" not in block["meta"]  # 舊快照：meta 與改版前相同
    else:
        assert block["meta"]["recipe"] == recipe  # _META_KEYS 保留 recipe
    facts, text = block["disclosure"], json.dumps(block["disclosure_rows"], ensure_ascii=False)
    if case in ("absent", "v1"):
        assert facts == preopen.DISCLOSURE
        assert dict(block["disclosure_rows"])["交易提醒"].startswith("舊的機率→漲幅排序（未比獲利）：")
        assert facts["next_open_buy_top10_mean_daily_return"] < 0
        present, missing = V1_NEEDLES, V2_NEEDLES
    elif case == "v2":
        assert facts == preopen.DISCLOSURE_V2
        assert dict(block["disclosure_rows"])["可交易 Top10 預估誤差"].startswith("舊的機率→漲幅排序（未比獲利）：")
        assert (facts["holdout_direction_accuracy"], facts["always_down_accuracy"], facts["holdout_auc"]) == (0.600, 0.561, 0.619)
        assert (facts["us_up_day_tradable_top10_hit_rate"], facts["other_days_tradable_top10_hit_rate"],
                facts["all_days_tradable_top10_hit_rate"]) == (0.653, 0.491, 0.571)
        assert facts["next_open_buy_top10_mean_daily_return"] >= 0  # 約 +0.01%／日：約為零，不是負值
        assert (facts["tradable_top10_mae"], facts["holdout_sessions"], facts["holdout_period"]) == (
            0.0271, 191, "2026-01-02～2026-10-19")
        assert facts["recipe"] == "h1pre_v2_ens" and "H1改良研究報告_20261021.md" in facts["source"]
        present, missing = V2_NEEDLES, V1_NEEDLES
    else:
        assert facts == {"target_zh": preopen.DISCLOSURE["target_zh"], "recipe": "h1pre_v9_future", "recipe_known": False}
        assert "配方「h1pre_v9_future」" in text and "配方未知" in text
        present, missing = (), (*V1_NEEDLES, *V2_NEEDLES)
    for needle in (*present, "命中率不代表交易獲利", "下一交易日收盤相對訊號日收盤"):
        assert needle in text
    for needle in missing:
        assert needle not in text
    assert block["target_definition"] == preopen.DISCLOSURE["target_zh"]
    assert _native_json(block) == block


def test_stale_fallback_keeps_the_observed_recipe(snapshot_root):
    import stock_daily_preopen_reader as reader

    meta = write_fixture(snapshot_root, signal_date="2026-10-15", target_date="2026-10-16")
    _set_recipe(snapshot_root, V2_RECIPE)
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16")
    assert block["status"] == "fallback" and block["display_source"] == "c0" and block["reason"] == "preopen_stale"
    observed = block["observed_meta"]
    assert observed["recipe"] == V2_RECIPE and observed["target_date_source"] == "fixture"
    assert all(observed[key] == meta[key] for key in ("run_id", "snapshot", "snapshot_sha256", "model_sha256"))
    assert observed["snapshot_freshness"]["status"] == "stale"
    snapshot_row = reader.load_latest(snapshot_root).row("6488")
    assert block["observed_row"] == _native_json({key: preopen._clean(snapshot_row[key]) for key in preopen._ROW_KEYS})
    assert not {"p_up", "exp_ret", "rank", "expected_profit_per_lot", "meta", "row", "disclosure"} & block.keys()
    assert "原訊號日 20261015、原目標日 20261016（已到期）；本次目標日 未確認" in block["notice"]
    assert "上漲機率" not in preopen.display_lines(block)[0]
    assert _native_json(block) == block


@pytest.mark.parametrize("signal,target,base_target,reason", [
    ("2026-10-15", "2026-10-19", "20261019", "preopen_stale"),
    ("2026-10-16", "2026-10-15", None, "preopen_target_expired"),
    ("2026-10-16", "2026-10-16", None, "preopen_target_expired"),
    ("2026-10-16", "2026-10-19", "2026-10-20", "preopen_target_mismatch"),
    ("2026-10-16", "2026-10-20", "2026-10-19", "preopen_target_mismatch"),
    ("2026-10-16", "2026-10-19", "2026-02-30", "preopen_base_target_invalid"),
], ids=["older-even-with-same-target", "past-target", "same-day-target",
        "target-too-early", "target-too-late", "invalid-report-target"])
def test_preopen_date_conflicts_fall_back_or_fail_in_required_mode(snapshot_root, signal, target, base_target, reason):
    write_fixture(snapshot_root, signal_date=signal, target_date=target)
    block = preopen.build_h1_block(STOCK_6488, "20261016", source="auto", base_target_date=base_target)
    assert (block["status"], block["display_source"], block["reason"]) == ("fallback", "c0", reason)
    assert block["observed_row"]["target_date"] == target
    assert not {"p_up", "exp_ret", "signal_date", "target_date"} & block.keys()
    assert f"原訊號日 {signal.replace('-', '')}、原目標日 {target.replace('-', '')}" in block["notice"]
    assert ("（已到期）" in block["notice"]) == (target <= "2026-10-16")
    expected_target = ("未確認" if base_target is None or reason == "preopen_base_target_invalid"
                       else preopen.cd.display_day(base_target))
    assert f"本次目標日 {expected_target}" in block["notice"]
    with pytest.raises(preopen.PreopenRequiredError, match=f"preopen_required_unavailable:{reason}") as caught:
        preopen.build_h1_block(STOCK_6488, "20261016", source="preopen", base_target_date=base_target)
    assert caught.value.reason == reason and caught.value.detail == block["reason_detail"]


@pytest.mark.parametrize("base_target,consistent", [(None, None), ("20261019", True)])
def test_current_preopen_row_still_works_without_report_target_or_with_compact_date(snapshot_root, base_target, consistent):
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    block = preopen.build_h1_block(STOCK_6488, "20261016", source="preopen", base_target_date=base_target)
    assert block["status"] == "used" and block["target_date"] == "2026-10-19"
    assert block["target_date_consistent"] is consistent


def test_preopen_target_in_row_and_snapshot_must_agree_even_without_report_target(snapshot_root):
    meta = write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    meta["target_date"] = "2026-10-20"
    (snapshot_root / "predictions" / "latest.json").write_text(json.dumps(meta), encoding="utf-8")
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16", source="auto")
    assert block["status"] == "fallback" and block["reason"] == "preopen_row_invalid"
    assert "p_up" not in block


def test_non_tradable_row_has_no_tradable_rank(snapshot_root):
    write_fixture(snapshot_root, signal_date="2026-10-16", stock_ids=["2330", "9999"], markets=["TWSE", "TWSE"])
    import pandas as pd
    import stock_daily_preopen_reader as reader
    meta = reader.read_latest_meta(snapshot_root)
    path = snapshot_root / meta["snapshot"]
    frame = pd.read_parquet(path)
    frame.loc[frame["stock_id"] == "9999", ["tradable", "rank_tradable"]] = [False, float("nan")]
    frame.to_parquet(path, index=False)
    meta["snapshot_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (snapshot_root / "predictions" / "latest.json").write_text(json.dumps(meta), encoding="utf-8")
    block = preopen.build_h1_block({"stock_id": "9999", "market": "TWSE"}, "2026-10-16")
    assert block["status"] == "used" and block["tradable"] is False
    assert block["rank_tradable"] is None and block["in_tradable_top10"] is False


@pytest.mark.parametrize("case,reason", [
    ("missing_root", "preopen_no_latest"),
    ("future", "preopen_future_signal"),
    ("not_in_snapshot", "preopen_stock_not_in_snapshot"),
    ("market_mismatch", "preopen_market_mismatch"),
    ("sha_mismatch", "preopen_snapshot_sha_mismatch"),
    ("corrupt_pointer", "preopen_read_error"),
    ("asof_unknown", "preopen_asof_unknown"),
])
def test_unavailable_snapshot_falls_back_to_c0_with_reason(snapshot_root, case, reason):
    stock, asof = dict(STOCK_6488), "2026-10-16"
    if case != "missing_root":
        write_fixture(snapshot_root, signal_date="2026-10-17" if case == "future" else "2026-10-16")
    if case == "not_in_snapshot":
        stock = {"stock_id": "1234", "market": "TWSE"}
    elif case == "market_mismatch":
        stock["market"] = "TWSE"
    elif case == "sha_mismatch":
        parquet = next((snapshot_root / "predictions").rglob("*.parquet"))
        parquet.write_bytes(parquet.read_bytes() + b"tamper")
    elif case == "corrupt_pointer":
        (snapshot_root / "predictions" / "latest.json").write_text("{not json", encoding="utf-8")
    elif case == "asof_unknown":
        asof = None
    block = preopen.build_h1_block(stock, asof)
    assert block["status"] == "fallback" and block["display_source"] == "c0" and block["reason"] == reason
    assert block["notice"] == f"開盤前版不可用（{reason}），本次 H1 改用 C0 基準"
    assert block["reason_zh"]
    # 主控台一行：原因代碼之後一定有中文說明
    assert preopen.display_lines(block) == [f"H1 來源：{block['notice']}。原因：{block['reason_zh']}"]
    if case == "future":
        assert "preopen_future_signal" in block["notice"]
    assert _native_json(block) == block


def test_required_preopen_raises_instead_of_falling_back(snapshot_root):
    with pytest.raises(preopen.PreopenRequiredError, match="preopen_required_unavailable:preopen_no_latest") as caught:
        preopen.build_h1_block(STOCK_6488, "2026-10-16", source="preopen")
    message = str(caught.value)
    assert message.startswith("已指定 --h1-source preopen，但開盤前版不可用（尚無開盤前版快照）：preopen_required_unavailable:preopen_no_latest")
    assert message.endswith("；未產生任何報告")
    write_fixture(snapshot_root, signal_date="2026-10-16")
    assert preopen.build_h1_block(STOCK_6488, "2026-10-16", source="preopen")["status"] == "used"


def test_forced_c0_never_reads_the_snapshot(snapshot_root, monkeypatch):
    import stock_daily_preopen_reader as reader
    write_fixture(snapshot_root, signal_date="2026-10-16")
    monkeypatch.setattr(reader, "load_latest", lambda *a, **k: pytest.fail("c0 mode must not read"))
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16", source="c0")
    assert block["status"] == "disabled" and block["reason"] == "h1_source_forced_c0"
    assert block["notice"] == "依設定不使用開盤前版（h1_source_forced_c0），本次 H1 改用 C0 基準"
    assert preopen.display_lines(block) == ["H1 來源：依設定不使用開盤前版（h1_source_forced_c0），本次 H1 改用 C0 基準。原因：依設定強制使用 C0 基準"]


def test_unexpected_reader_failure_in_auto_mode_is_only_a_fallback(snapshot_root, monkeypatch):
    import stock_daily_preopen_reader as reader
    write_fixture(snapshot_root, signal_date="2026-10-16")
    class Abort(BaseException):
        pass

    monkeypatch.setattr(reader, "load_latest", lambda *a, **k: (_ for _ in ()).throw(Abort("stop")))
    with pytest.raises(Abort):  # 非 Exception（中斷、結束）不被吞掉
        preopen.build_h1_block(STOCK_6488, "2026-10-16")
    monkeypatch.setattr(reader, "load_latest", lambda *a, **k: (_ for _ in ()).throw(OSError("disk")))
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16")
    assert block["reason"] == "preopen_read_error" and "OSError" in block["reason_detail"]


# ---------------------------------------------------------------- C0 path


def _sealed(path):
    stored = json.loads(Path(path).read_text(encoding="utf-8"))
    unsigned = dict(stored)
    digest = unsigned.pop("estimate_binding_sha256")
    assert hashlib.sha256(single._canonical(unsigned)).hexdigest() == digest
    return stored


def test_c0_h1_uses_fresh_preopen_row_and_keeps_c0_fields_for_validation(current_case, snapshot_root, capsys):
    write_fixture(snapshot_root, signal_date="2026-10-08", target_date="2026-10-09")
    reports = single.generate_estimate("H63", "6488", output_dir=current_case["output"], both_horizons=True)
    h1, h63 = reports
    assert h1["h1_display_source"] == "preopen" and h1["preopen_h1"]["status"] == "used"
    assert h1["preopen_h1"]["expected_signal_date"] == "2026-10-08" and h1["preopen_h1"]["consumer"] == "single_c0"
    # C0 machine fields stay the C0 baseline so validate_c0_estimate still reproduces them.
    assert h1["prob_up"] == 0.5 and h1["prediction"]["prob_up"] == 0.5 and h1["expected_return"] == 0.0
    assert "preopen_h1" not in h63 and "h1_display_source" not in h63
    stored = _sealed(h1["output_json"])
    assert stored["preopen_h1"] == h1["preopen_h1"] and stored["verification"]["status"] == "verified"
    assert ("validate", 1) in current_case["calls"] and ("validate", 63) in current_case["calls"]
    assert "H1 來源：開盤前版（訊號日 20261008，目標日 20261009，" in capsys.readouterr().out  # 顯示日期一律 YYYYMMDD


def test_c0_h1_stale_snapshot_falls_back_with_notice(current_case, snapshot_root):
    write_fixture(snapshot_root, signal_date="2026-10-07", target_date="2026-10-08")
    h1 = single.generate_estimate("H1", "6488", output_dir=current_case["output"])
    block = h1["preopen_h1"]
    assert h1["h1_display_source"] == "c0" and block["reason"] == "preopen_stale"
    assert block["observed_row"]["signal_date"] == "2026-10-07" and block["observed_row"]["target_date"] == "2026-10-08"
    assert "原訊號日 20261007、原目標日 20261008（已到期）；本次目標日 未確認" in block["notice"]
    assert h1["prob_up"] == 0.5 and h1["expected_return"] == 0.0
    assert _sealed(h1["output_json"])["preopen_h1"] == block


@pytest.mark.parametrize("recipe", [V2_RECIPE, UNKNOWN_RECIPE], ids=["v2", "unknown"])
def test_c0_h1_seals_the_recipe_disclosure(current_case, snapshot_root, recipe):
    write_fixture(snapshot_root, signal_date="2026-10-08", target_date="2026-10-09")
    _set_recipe(snapshot_root, recipe)
    h1 = single.generate_estimate("H1", "6488", output_dir=current_case["output"])
    block = h1["preopen_h1"]
    chosen = preopen.disclosure_for({"recipe": recipe})
    assert block["status"] == "used" and h1["h1_display_source"] == "preopen"
    assert block["disclosure"] == chosen["facts"]
    assert "本榜未另回測" in dict(block["disclosure_rows"])["排名依據"]
    assert h1["prob_up"] == 0.5 and h1["expected_return"] == 0.0  # C0 機器欄位不變
    stored = _sealed(h1["output_json"])
    assert stored["preopen_h1"] == block and stored["preopen_h1"]["meta"]["recipe"] == recipe
    assert stored["verification"]["status"] == "verified"


@pytest.mark.parametrize("reason", ["preopen_no_latest", "preopen_stale"])
def test_c0_required_preopen_stops_before_any_file(current_case, snapshot_root, capsys, reason):
    if reason == "preopen_stale":
        write_fixture(snapshot_root, signal_date="2026-10-07", target_date="2026-10-08")
    rc = single.main("H1", ["--stock", "6488", "--output-dir", str(current_case["output"]), "--h1-source", "preopen"])
    assert rc == 2
    err = capsys.readouterr().err
    assert f"preopen_required_unavailable:{reason}" in err
    assert f"已指定 --h1-source preopen，但開盤前版不可用（{preopen.REASON_ZH[reason]}）" in err
    assert not current_case["output"].exists() or not any(current_case["output"].iterdir())


def test_c0_source_switch_from_environment_and_cli(current_case, snapshot_root, monkeypatch):
    write_fixture(snapshot_root, signal_date="2026-10-08", target_date="2026-10-09")
    monkeypatch.setenv(preopen.SOURCE_ENV, "c0")
    old_behaviour = single.generate_estimate("H1", "6488", output_dir=current_case["output"])
    assert "preopen_h1" not in old_behaviour and "h1_display_source" not in old_behaviour  # c0：不加區塊與顯示來源
    assert single.main("H1", ["--stock", "6488", "--output-dir", str(current_case["output"]), "--h1-source", "auto"]) == 0
    latest = max(current_case["output"].glob("*.json"), key=lambda path: path.stat().st_mtime_ns)
    assert json.loads(latest.read_text(encoding="utf-8"))["preopen_h1"]["status"] == "used"
    monkeypatch.setenv(preopen.SOURCE_ENV, "bogus")
    assert single.main("H1", ["--stock", "6488", "--output-dir", str(current_case["output"])]) == 2


def test_c0_h63_never_resolves_h1_source(current_case, monkeypatch):
    monkeypatch.setenv(preopen.SOURCE_ENV, "bogus")

    def forbidden(*args, **kwargs):
        pytest.fail("H63 must not resolve H1 source or enter its overlay")

    monkeypatch.setattr(preopen, "resolve_source", forbidden)
    monkeypatch.setattr(preopen, "selected_h1_overlay", forbidden)
    item = single.generate_estimate(63, "6488", output_dir=current_case["output"])
    assert item["horizon_sessions"] == 63 and "preopen_h1" not in item
    assert current_case["calls"].count(("validate", 63)) == 1


@pytest.mark.parametrize(("horizon", "both_horizons"), [(1, False), (1, True), (63, True)])
def test_c0_h1_and_both_keep_source_validation(current_case, monkeypatch, horizon, both_horizons):
    monkeypatch.setenv(preopen.SOURCE_ENV, "bogus")
    with pytest.raises(ValueError, match="h1_source_invalid:bogus"):
        single.generate_estimate(horizon, "6488", output_dir=current_case["output"],
                                 both_horizons=both_horizons)
    assert current_case["calls"] == []


@pytest.mark.parametrize("current", [True, False], ids=["current-preopen", "expired-preopen"])
def test_c0_no_estimate_h1_does_not_promote_expired_preopen(current_case, snapshot_root, monkeypatch, current):
    if current:
        write_fixture(snapshot_root, signal_date="2026-10-08", target_date="2026-10-09")
    else:
        write_fixture(snapshot_root, signal_date="2026-10-07", target_date="2026-10-08")
    excluded = json.dumps([{"stock_id": "6488", "reason": "stock_price_older_than_asof"}])

    def exclusion(*args, **kwargs):
        raise single.contract.C0IntegrityError("c0_no_stock_passed_current_price_scope_quality:" + excluded)

    monkeypatch.setattr(single.contract, "load_c0_published_panel", exclusion)
    monkeypatch.setattr(single, "_stock_last_price_date", lambda *a, **k: "2026-10-01")
    # An excluded stock has no price view; the byte stub only stands in for reportlab here.
    monkeypatch.setattr(single, "_pdf", lambda path, payload, report_view=None: path.write_bytes(b"%PDF-1.4\n%%EOF\n"))
    h1 = single.generate_estimate("H1", "6488", output_dir=current_case["output"])
    assert h1["estimate_status"] == "no_estimate" and h1["prob_up"] is None and h1["prediction"] is None
    block = h1["preopen_h1"]
    assert _sealed(h1["output_json"])["preopen_h1"] == block
    if current:
        assert block["status"] == "used" and h1["h1_display_source"] == "preopen"
    else:
        assert block["status"] == "fallback" and h1["h1_display_source"] == "c0"
        assert "p_up" in block["observed_row"] and "p_up" not in block and h1["expected_return"] is None


def test_candidate_research_rejects_h1_source():
    with pytest.raises(SystemExit) as exc:
        single.main(1, ["--stock", "2330", "--candidate-model", "candidate.json", "--h1-source", "auto"])
    assert exc.value.code == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows 中文字型")
@pytest.mark.parametrize("status", ["used", "fallback"])
def test_c0_pdf_renders_the_preopen_summary_or_notice(snapshot_root, tmp_path, status):
    pytest.importorskip("reportlab")
    write_fixture(snapshot_root, signal_date="2026-10-16" if status == "used" else "2026-10-17")
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16")
    payload = {"stock": dict(STOCK_6488), "horizon_sessions": 1, "estimate_status": "estimated",
               "latest_data_date": "2026-10-16", "prediction": {"prob_up": 0.5, "expected_return": 0.0},
               "preopen_h1": block, "data_time": {}}
    target = tmp_path / f"{status}.pdf"
    REAL_C0_PDF(target, payload, None)
    raw = target.read_bytes()
    assert raw.startswith(b"%PDF-") and raw.rstrip().endswith(b"%%EOF")
    rows = single._preopen_rows(block) if status == "used" else []
    assert (status == "used") == any(name == "可交易母體名次" for name, _ in rows)


@pytest.mark.skipif(os.name != "nt", reason="Windows 中文字型")
@pytest.mark.parametrize("recipe", [V2_RECIPE, UNKNOWN_RECIPE], ids=["v2", "unknown"])
def test_c0_pdf_renders_the_recipe_disclosure(snapshot_root, tmp_path, recipe):
    pytest.importorskip("reportlab")
    write_fixture(snapshot_root, signal_date="2026-10-16")
    _set_recipe(snapshot_root, recipe)
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16")
    assert block["status"] == "used" and block["disclosure_rows"][1][0] == "模型配方"
    payload = {"stock": dict(STOCK_6488), "horizon_sessions": 1, "estimate_status": "estimated",
               "latest_data_date": "2026-10-16", "prediction": {"prob_up": 0.5, "expected_return": 0.0},
               "preopen_h1": block, "data_time": {}}
    target = tmp_path / f"{recipe['name']}.pdf"
    REAL_C0_PDF(target, payload, None)
    raw = target.read_bytes()
    assert raw.startswith(b"%PDF-") and raw.rstrip().endswith(b"%%EOF")


# ---------------------------------------------------------------- selected (formal) path


def _sign(item):
    import stock_daily_selected_deployment as selected
    item["runtime_payload_sha256"] = selected._digest({k: v for k, v in item.items() if k != "runtime_payload_sha256"})
    return item


def _stub_rendering(monkeypatch):
    from types import SimpleNamespace

    def attach_fixture_comparison(item):
        block = item["report_comparison"]
        assert block == {
            "schema": "stock-report-comparison-v1",
            "stock_id": item["stock"]["stock_id"],
            "signal_date": item["asof"],
            "source_head_sha256": item["snapshot_binding"]["head_sha256"],
            "metrics": [],
            "notes": ["離線報告夾具未提供比較數字。"],
        }, "overlay rendering requires its preconfigured offline comparison fixture"
        return block

    monkeypatch.setattr(report, "attach_report_comparison", attach_fixture_comparison)
    monkeypatch.setattr(report, "_converter", lambda: lambda text: text)
    monkeypatch.setattr(report, "_load_fonts", lambda: SimpleNamespace(check=lambda texts: None))
    monkeypatch.setattr(report, "_check_output_path", lambda *args: None)
    monkeypatch.setattr(report, "_render_pdf", lambda path, *args: path.write_bytes(b"mock preflight fixture"))
    monkeypatch.setattr(report, "_inspect_structure", lambda *args: {"pages": 1, "embedded_truetype_subsets": 1})
    monkeypatch.setattr(report, "_extract_if_available", lambda *args: {"status": "pending_external"})


def test_selected_h1_payload_gains_sealed_block_and_valid_digest(formal_payload, snapshot_root, tmp_path, monkeypatch):
    import stock_daily_selected_deployment as selected
    _stub_rendering(monkeypatch)
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    item = _sign(copy.deepcopy(formal_payload))
    with preopen.selected_h1_overlay("auto"):
        result = report.write_candidate_report(item, tmp_path / "reports")
    block = item["preopen_h1"]
    assert block["status"] == "used" and block["consumer"] == "single_selected"
    assert "單股已啟用選定模型" in block["fallback_label"]
    # Same check as validate_selected_report: the recorded digest covers the added block.
    unsigned = {k: v for k, v in item.items() if k != "runtime_payload_sha256"}
    assert item["runtime_payload_sha256"] == selected._digest(unsigned)
    assert result["validation"]["valid"] is True
    sidecar = json.loads(Path(result["json_path"]).read_text(encoding="utf-8"))
    assert sidecar["payload"]["preopen_h1"] == block
    assert report.validate_candidate_report(item, Path(result["pdf_path"]))["valid"] is True
    text = "\n".join(report._visible_strings(sidecar["sections"]))
    for needle in ("H1 開盤前版預測（主要顯示）", "可交易母體名次", "前一晚美股收漲", "開盤前版必要揭露",
                   "上漲機率由高到低", "舊的機率→漲幅排序（未比獲利）",
                   "59.0%", "63.5%", "命中率不代表交易獲利", "資料出處", "備援對照：C0 基準，單股已啟用選定模型"):
        assert needle in text
    assert report._attach_preopen_h1 and report._PREOPEN_H1_ATTACHER.get() is None


@pytest.mark.parametrize("recipe,present,missing", [
    (V2_RECIPE, V2_NEEDLES, V1_NEEDLES),
    (UNKNOWN_RECIPE, ("配方「h1pre_v9_future」", "配方未知"), (*V1_NEEDLES, *V2_NEEDLES)),
], ids=["v2", "unknown"])
def test_selected_h1_report_discloses_the_snapshot_recipe(formal_payload, snapshot_root, tmp_path, monkeypatch,
                                                          recipe, present, missing):
    _stub_rendering(monkeypatch)
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    _set_recipe(snapshot_root, recipe)
    item = _sign(copy.deepcopy(formal_payload))
    with preopen.selected_h1_overlay("auto"):
        result = report.write_candidate_report(item, tmp_path / "reports")
    assert result["validation"]["valid"] is True
    assert item["preopen_h1"]["status"] == "used" and item["preopen_h1"]["meta"]["recipe"] == recipe
    sidecar = json.loads(Path(result["json_path"]).read_text(encoding="utf-8"))
    assert sidecar["payload"]["preopen_h1"] == item["preopen_h1"]
    tables = [table for section in sidecar["sections"] for table in section.get("tables") or []
              if table.get("title") == "開盤前版必要揭露"]
    assert len(tables) == 1
    text = json.dumps(tables[0]["rows"], ensure_ascii=False)
    for needle in (*present, "命中率不代表交易獲利"):
        assert needle in text
    for needle in missing:
        assert needle not in text
    assert report.validate_candidate_report(item, Path(result["pdf_path"]))["valid"] is True


def test_selected_fallback_notice_and_h63_untouched(formal_payload, snapshot_root, tmp_path, monkeypatch):
    _stub_rendering(monkeypatch)
    write_fixture(snapshot_root, signal_date="2026-10-17")
    h1 = _sign(copy.deepcopy(formal_payload))
    h63 = _sign(dict(copy.deepcopy(formal_payload), horizon_sessions=63))
    original_h63 = copy.deepcopy(h63)
    with preopen.selected_h1_overlay("auto"):
        report.write_candidate_report(h1, tmp_path / "reports")
        report.write_candidate_report(h63, tmp_path / "reports")
    assert h63 == original_h63
    assert h1["preopen_h1"]["reason"] == "preopen_future_signal"
    summary = report.build_report_sections(h1)[0]
    assert summary["paragraphs"][0].startswith("【注意】開盤前版不可用（preopen_future_signal），本次 H1 改用 C0 基準，單股已啟用選定模型。原因：")
    assert summary["tables"][0]["title"] == "本股預測（C0 基準，單股已啟用選定模型）"  # 不再有巢狀括號


@pytest.mark.parametrize("dates,reason", [
    (None, "preopen_no_latest"),
    (("2026-10-15", "2026-10-16"), "preopen_stale"),
    (("2026-10-16", "2026-10-20"), "preopen_target_mismatch"),
], ids=["missing", "expired", "mismatch"])
def test_selected_required_preopen_stops_before_rendering(formal_payload, snapshot_root, tmp_path, monkeypatch, dates, reason):
    _stub_rendering(monkeypatch)
    if dates:
        write_fixture(snapshot_root, signal_date=dates[0], target_date=dates[1])
    item = _sign(copy.deepcopy(formal_payload))
    with preopen.selected_h1_overlay("preopen"), pytest.raises(preopen.PreopenRequiredError, match=reason):
        report.write_candidate_report(item, tmp_path / "reports")
    assert not (tmp_path / "reports").exists() or not any((tmp_path / "reports").iterdir())


def test_without_overlay_reports_are_unchanged(formal_payload, payload, snapshot_root, tmp_path, monkeypatch):
    _stub_rendering(monkeypatch)
    write_fixture(snapshot_root, signal_date="2026-10-16")
    for item in (copy.deepcopy(formal_payload), copy.deepcopy(payload)):
        original = copy.deepcopy(item)
        report.write_candidate_report(item, tmp_path / "reports")
        assert item == original and "preopen_h1" not in item
        sections = report.build_report_sections(item)
        assert len(sections) == 6 and sections[0]["tables"][0]["title"] == "本股預測"
        assert "開盤前版" not in "\n".join(report._visible_strings(sections))


def test_block_on_wrong_horizon_or_malformed_is_rejected(formal_payload):
    item = copy.deepcopy(formal_payload)
    item["preopen_h1"] = {"schema": preopen.BLOCK_SCHEMA, "status": "fallback", "notice": "x"}
    item["horizon_sessions"] = 63
    with pytest.raises(report.CandidateReportError) as caught:
        report.build_report_sections(item)
    assert caught.value.code == "preopen_block_invalid"
    item["horizon_sessions"] = 1
    item["preopen_h1"] = {"schema": preopen.BLOCK_SCHEMA, "status": "used", "p_up": 1.5, "exp_ret": 0.0, "stock_id": "2330"}
    with pytest.raises(report.CandidateReportError):
        report.build_report_sections(item)


@pytest.mark.skipif(os.name != "nt", reason="Windows 字型與轉繁 API 預檢")
def test_real_fonts_cover_every_preopen_string(formal_payload, snapshot_root):
    pytest.importorskip("reportlab")
    write_fixture(snapshot_root, signal_date="2026-10-16")
    for recipe in (_ABSENT, V2_RECIPE, UNKNOWN_RECIPE):  # 各配方的揭露文字（含「」）都要有字型
        _set_recipe(snapshot_root, recipe)
        for signal in ("2026-10-16", "2026-10-17"):
            item = copy.deepcopy(formal_payload)
            item["preopen_h1"] = preopen.build_h1_block(STOCK_2330, signal, base_label=preopen.SELECTED_BASE_LABEL)
            sections = report.build_report_sections(item)
            report._load_fonts().check(report._visible_strings(sections))


@pytest.fixture
def cli_overlay_pins(monkeypatch):
    monkeypatch.setenv(single.h63xs.SOURCE_ENV, "auto")
    calls, evidence = [], object()

    def pin(*, h1_source, h63_source):
        calls.append((h1_source, h63_source))
        return evidence

    monkeypatch.setattr(single.selected, "pin_selected_overlay_sources", pin, raising=False)
    return calls, evidence


@pytest.mark.parametrize(("horizon", "both_horizons", "expected_horizons"), [
    (1, False, (1,)), (1, True, (1, 63)), (63, True, (1, 63)),
])
def test_main_wraps_selected_generator_with_overlay_only_during_the_call(
        monkeypatch, tmp_path, cli_overlay_pins, horizon, both_horizons, expected_horizons):
    pins, evidence = cli_overlay_pins
    seen = []
    resolved, overlays = [], []
    native_resolve, native_overlay = preopen.resolve_source, preopen.selected_h1_overlay
    monkeypatch.setenv(preopen.SOURCE_ENV, "auto")
    binding = {"schema": "single-stock-selected-runtime-binding-v1", "deployment_binding": {"activation_id": "fixture"}}
    monkeypatch.setattr(single.selected, "analysis_binding", lambda: binding)

    def resolve(value=None, environ=None):
        resolved.append(value)
        return native_resolve(value, environ)

    def overlay(source=None):
        overlays.append(source)
        return native_overlay(source)

    def generate(*args, **kwargs):
        assert kwargs["overlay_sources"] is evidence
        seen.append((report._PREOPEN_H1_ATTACHER.get() is not None, kwargs["horizons"]))

    monkeypatch.setattr(preopen, "resolve_source", resolve)
    monkeypatch.setattr(preopen, "selected_h1_overlay", overlay)
    monkeypatch.setattr(single.selected, "generate_selected_reports", generate)
    args = ["--stock", "2330", "--output-dir", str(tmp_path)]
    if both_horizons:
        args.append("--both-horizons")
    assert single.main(horizon, args) == 0
    assert single.main(horizon, [*args, "--h1-source", "c0"]) == 0
    assert seen == [(True, expected_horizons), (False, expected_horizons)]
    h63_mode = "auto" if 63 in expected_horizons else None
    assert pins == [("auto", h63_mode), ("c0", h63_mode)]
    assert overlays == ["auto", "c0"]
    assert resolved == [None, "auto", "c0", "c0"]
    assert report._PREOPEN_H1_ATTACHER.get() is None


@pytest.mark.parametrize("source_args", [[], ["--h1-source", "preopen"]])
def test_selected_h63_never_resolves_h1_source_or_enters_overlay(monkeypatch, tmp_path, cli_overlay_pins, source_args):
    pins, evidence = cli_overlay_pins
    monkeypatch.setenv(preopen.SOURCE_ENV, "bogus")
    binding = {"schema": "single-stock-selected-runtime-binding-v1", "deployment_binding": {"activation_id": "fixture"}}
    monkeypatch.setattr(single.selected, "analysis_binding", lambda: binding)
    seen = []

    def forbidden(*args, **kwargs):
        pytest.fail("H63 must not resolve H1 source or enter its overlay")

    def generate(query, **kwargs):
        assert kwargs["overlay_sources"] is evidence
        seen.append((query, kwargs["horizons"], kwargs["activation_binding"]))

    monkeypatch.setattr(preopen, "resolve_source", forbidden)
    monkeypatch.setattr(preopen, "selected_h1_overlay", forbidden)
    monkeypatch.setattr(single.selected, "generate_selected_reports", generate)
    args = ["--stock", "2330", "--output-dir", str(tmp_path), *source_args]
    assert single.main(63, args) == 0
    assert seen == [("2330", (63,), binding)]
    assert pins == [(None, "auto")]
    assert report._PREOPEN_H1_ATTACHER.get() is None


@pytest.mark.parametrize(("horizon", "both_horizons"), [(1, False), (1, True), (63, True)])
def test_selected_h1_and_both_reject_invalid_h1_source_environment(
        monkeypatch, tmp_path, capsys, horizon, both_horizons):
    monkeypatch.setenv(preopen.SOURCE_ENV, "bogus")

    def forbidden(*args, **kwargs):
        pytest.fail("invalid H1 source must fail before binding, pinning, overlay or generation")

    monkeypatch.setattr(single.selected, "analysis_binding", forbidden)
    monkeypatch.setattr(single.selected, "pin_selected_overlay_sources", forbidden, raising=False)
    monkeypatch.setattr(single.selected, "generate_selected_reports", forbidden)
    monkeypatch.setattr(preopen, "selected_h1_overlay", forbidden)
    args = ["--stock", "2330", "--output-dir", str(tmp_path)]
    if both_horizons:
        args.append("--both-horizons")
    assert single.main(horizon, args) == 2
    assert "h1_source_invalid:bogus" in capsys.readouterr().err


@pytest.mark.parametrize("horizon", [1, 63])  # --both-horizons 時 H63 也在同一個 c0 overlay 內產生
def test_selected_forced_c0_leaves_formal_payload_unchanged(formal_payload, snapshot_root, tmp_path, monkeypatch,
                                                           horizon):
    """c0 只是不加開盤前版區塊：報告仍是目前模板，驗證照樣以記憶體中的 stock_candidate_report 重建章節比對。

    所以報告格式更新後，c0 不能代替重啟常駐 Telegram 服務：記憶體中的模板只要有一句不同，c0 報告也驗證失敗。
    """
    _stub_rendering(monkeypatch)
    write_fixture(snapshot_root, signal_date="2026-10-16")  # 新鮮快照：auto 會加區塊，c0 不可以
    item = _sign(dict(copy.deepcopy(formal_payload), horizon_sessions=horizon))
    original = copy.deepcopy(item)
    with preopen.selected_h1_overlay("c0"):
        result = report.write_candidate_report(item, tmp_path / "reports")
    assert item == original
    sidecar = json.loads(Path(result["json_path"]).read_text(encoding="utf-8"))
    assert "preopen_h1" not in sidecar["payload"]
    assert sidecar["sections"] == report.build_report_sections(original)
    assert "開盤前版" not in "\n".join(report._visible_strings(sidecar["sections"]))
    pdf = Path(result["pdf_path"])
    assert report.validate_candidate_report(original, pdf)["valid"] is True
    current = report.build_report_sections

    def resident(payload):  # 尚未重啟的常駐服務：記憶體中的模板與產生報告時有一句不同
        sections = current(payload)
        sections[0] = {**sections[0], "paragraphs": [*(sections[0].get("paragraphs") or []), "舊版模板的說明句。"]}
        return sections

    monkeypatch.setattr(report, "build_report_sections", resident)
    stale = report.validate_candidate_report(original, pdf)
    assert stale["valid"] is False
    assert [error["code"] for error in stale["errors"]] == ["legacy_render_requires_revalidation"]


def test_chips_note_follows_reader_text_and_meta_keeps_freshness(snapshot_root):
    """t 日籌碼未更新／不完整時，區塊多一段 chips_note_zh（與讀取器 describe 一致）；新鮮或舊快照為 None。"""
    import stock_daily_preopen_reader as reader
    meta = write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19", stale_routes=["finmind_margin"])
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16", base_target_date="2026-10-19")
    assert block["status"] == "used"
    assert block["chips_note_zh"] == reader.chips_freshness_text(meta["chips_freshness"])
    assert block["chips_note_zh"] == "t 日籌碼未更新：融資券最新到 20261015（以舊值推論，準確度可能下降）"
    assert block["chips_note_zh"] in block["describe"]
    assert block["meta"]["chips_freshness"]["stale_routes"] == ["finmind_margin"] and block["meta"]["degraded"] is True
    assert _native_json(block) == block
    # 中央標示不完整：只多說明，status 仍 used、degraded 仍 False（使用者裁示：有資料就可用，不阻擋）
    write_fixture(snapshot_root, partial_routes=["finmind_institutional"])
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16")
    assert block["chips_note_zh"] == "t 日籌碼資料不完整（中央回報成功/應有）：法人 100/1215（缺的以舊值推論，準確度可能下降）"
    assert block["status"] == "used" and block["meta"]["degraded"] is False
    # 新鮮且完整：沒有加註
    write_fixture(snapshot_root)
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16")
    assert block["status"] == "used" and block["chips_note_zh"] is None
    assert block["meta"]["chips_freshness"]["status"] == "ok"
    # 舊快照（沒有 chips_freshness／degraded）：照常可用，沒有加註、meta 也沒有這兩鍵
    latest = snapshot_root / "predictions" / "latest.json"
    old = json.loads(latest.read_text(encoding="utf-8"))
    old.pop("chips_freshness")
    old.pop("degraded")
    latest.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16")
    assert block["status"] == "used" and block["chips_note_zh"] is None
    assert "chips_freshness" not in block["meta"] and "degraded" not in block["meta"]


# ---------------------------------------------------------------- trimmed display: each fact once, every warning kept


def test_preopen_rows_drop_repeated_describe_parts_but_keep_warnings(snapshot_root):
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    rows = dict(single._preopen_rows(preopen.build_h1_block(STOCK_6488, "2026-10-16", base_target_date="2026-10-19")))
    assert rows["前一晚美股"] == "前一晚美股收漲"  # 收盤已納入是常態，不另寫
    assert not {"H1 主要來源", "模型說明", "資料註記"} & set(rows)  # describe 沒有其他註記時不列
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19", us_status="missing",
                  stale_routes=["finmind_margin"])
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16", base_target_date="2026-10-19")
    rows = dict(single._preopen_rows(block))
    assert rows["前一晚美股"] == "前一晚美股收漲；前一晚美股收盤缺漏（以缺值推論，準確度可能下降）"
    assert rows["資料註記"] == "美股資料最新日期 20261016｜" + block["chips_note_zh"]
    assert "日期提醒" not in rows
    assert block["describe"].endswith("｜模型 " + "f" * 12)  # 封存的 describe 原文不變，只在顯示時略過


@pytest.mark.parametrize("policy,amount,expected", [
    ("probability_return_profit_desc_v1", 6000, "+6,000.00"),
    ("probability_return_profit_desc_v1", -1250, "-1,250.00"),
    ("probability_return_profit_desc_v1", None, "未提供"),
    ("expected_return_desc_v1", None, None),
    (None, None, None),
])
def test_h1_profit_row_follows_return_in_both_report_views(snapshot_root, policy, amount, expected):
    write_fixture(snapshot_root)
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16")
    block["ranking_policy"] = policy
    if policy:
        block["expected_profit_per_lot"] = amount
    else:
        block.pop("expected_profit_per_lot")
    _, selected_tables, _, _ = report._preopen_h1_view({"horizon_sessions": 1, "preopen_h1": block})
    for rows, return_label in (
        (single._preopen_rows(block), "預估收盤報酬（開盤前版，校準後）"),
        (selected_tables[0]["rows"], "預估收盤報酬（校準後）"),
    ):
        names = [row[0] for row in rows]
        if expected is None:
            assert "每張預估獲利（元）" not in names
        else:
            after_return = names.index(return_label) + 1
            assert list(rows[after_return]) == ["每張預估獲利（元）", expected]


def _c0_report_payload(**overrides):
    payload = {"stock": dict(STOCK_6488), "horizon_sessions": 1, "estimate_status": "estimated",
               "latest_data_date": "2026-10-16", "target_session_date": "2026-10-19", "stock_last_price_date": "2026-10-16",
               "prediction": {"prob_up": 0.53, "expected_return": 0.001, "selected_direction_kind": "logistic",
                              "selected_return_kind": "ridge", "calibration_status": "uncalibrated",
                              "forward_calibration_status": "uncalibrated_no_forward_overlay"},
               "comparison_metrics": {"direction_accuracy": 0.55, "nonflat_direction_count": 1000, "observed_count": 1100,
                                      "mae": 0.012},
               "training_scope": {"stock_count": 1700}, "coverage": {"eligible": 1690},
               "data_time": {"analysis_asof": "2026-10-16", "asof_by_market": {"TPEX": "2026-10-16", "TWSE": "2026-10-16"},
                             "price_max_date": "2026-10-16", "read_at_utc": "2026-10-16T12:00:00Z",
                             "head": {"published_at": "2026-10-16T10:00:00Z"}, "model": {"training_asof": "2026-09-30"}},
               "source_statuses": {"official_calendar": "SUCCESS", "finmind_dividend": "EMPTY"}}
    payload.update(overrides)
    return payload


def _pdf_text(monkeypatch, path, payload):
    """實際 _pdf 的 story 攤平成文字：段落一行、表格每格一行（名稱與內容相鄰）。"""
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table
    seen, original = [], SimpleDocTemplate.build

    def build(self, story, **kwargs):
        for item in story:
            if isinstance(item, Paragraph):
                seen.append(item.getPlainText())
            elif isinstance(item, Table):
                seen.extend(cell.getPlainText() for row in item._cellvalues for cell in row if isinstance(cell, Paragraph))
        return original(self, story, **kwargs)

    monkeypatch.setattr(SimpleDocTemplate, "build", build)
    REAL_C0_PDF(path, payload, None)
    return "\n".join(seen)


@pytest.mark.skipif(os.name != "nt", reason="Windows 中文字型")
def test_c0_pdf_h1_used_lists_each_fact_once(snapshot_root, tmp_path, monkeypatch):
    pytest.importorskip("reportlab")
    import re
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    block = preopen.build_h1_block(STOCK_6488, "2026-10-16", base_target_date="2026-10-19")
    text = _pdf_text(monkeypatch, tmp_path / "used.pdf", _c0_report_payload(preopen_h1=block))
    for needle in ("C0 基準（備援）\n上漲機率 53.00%／預估報酬 +0.10%", "C0 基準（備援）機率校準\n尚未校準",
                   "交易提醒", "命中率不代表交易獲利", "資料出處\n" + str(preopen.CALIBRATION_REPORT), "低於60%",
                   "比較樣本筆數（全部／排除持平）\n1,100／1,000", "模型訓練資料日：20260930。",
                   "H1 開盤前版（HGB，含前一晚美股；主要顯示）＋ C0 基準（備援）｜下一個市場交易日收盤估計｜上櫃"):
        assert needle in text, needle
    expected_profit = f"{block['expected_profit_per_lot']:+,.2f}"
    assert f"每張預估獲利（元）\n{expected_profit}" in text
    assert text.count("HGB，含前一晚美股") == 1  # 模型名稱只在副標寫一次
    for repeated in ("H1 主要預測來源", "H1 主要來源", "模型 ffffffffffff", "前一晚美股收盤已納入", "本報告目標",
                     "到期交易日", "見第", "模型訓練股票數", "本次推論股票數", "籌碼市場新聞", "基本面估值", "發布時間",
                     "讀取時間", "模型效果及交易效益未驗證", "前瞻校正", "樣本外績效", "未來價格區間", "市場交易日曆",
                     "本次結果", "已產生估計"):
        assert repeated not in text, repeated
    assert re.findall(r"^[一二三四五六]、\S+", text, re.M) == [
        "一、摘要", "二、股價技術", "三、比較樣本與模型表現", "四、對應期限預測與說明", "五、資料時間與限制"]


@pytest.mark.skipif(os.name != "nt", reason="Windows 中文字型")
def test_c0_pdf_keeps_every_warning_after_trimming(snapshot_root, tmp_path, monkeypatch):
    pytest.importorskip("reportlab")
    write_fixture(snapshot_root, signal_date="2026-10-15", target_date="2026-10-16", us_status="missing", gate_us_up=False,
                  stale_routes=["finmind_margin"])
    block = preopen.build_h1_block(STOCK_6488, "2026-10-15", base_target_date="2026-10-16")
    data_time = {"analysis_asof": "2026-10-15", "asof_by_market": {"TPEX": "2026-10-15", "TWSE": "2026-10-16"},
                 "price_max_date": "2026-10-16", "is_stale": True, "latest_expected_session": "2026-10-16",
                 "stock_market": "TPEX", "stock_market_asof": "2026-10-15", "latest_market_asof": "2026-10-16",
                 "stock_market_asof_lags": True, "model": {"training_asof": "2026-09-30"}}
    payload = _c0_report_payload(preopen_h1=block, latest_data_date="2026-10-15", stock_last_price_date="2026-10-14",
                                 target_session_date="2026-10-16",
                                 data_time=data_time, stock_data_notes=["本股近 253 日有 2 日價格缺漏"],
                                 comparison_metrics={"direction_accuracy": 0.52, "observed_count": 1100, "mae": 0.012},
                                 source_statuses={"official_calendar": "SUCCESS", "finmind_price_adj": "PARTIAL"})
    text = _pdf_text(monkeypatch, tmp_path / "warn.pdf", payload)
    for warning in ("資料不完整，可信度較低", "資料備註：本股近 253 日有 2 日價格缺漏",
                    "前一晚美股收盤缺漏（以缺值推論，準確度可能下降）", "t 日籌碼未更新：融資券最新到",
                    "訊號日至目標日\n20261015 收盤至 20261016 收盤", "【非最新資料】", "各市場：上櫃 20261015／上市 20261016",
                    "本股所屬上櫃市場資料日 20261015", "本股最後價格日：20261014", "調整後股價\n部分資料",
                    "比較樣本方向判斷率低於60%", "機率校準\n尚未校準"):
        assert warning in text, warning


@pytest.mark.skipif(os.name != "nt", reason="Windows 中文字型")
@pytest.mark.parametrize("case", ["fallback", "expired", "target_mismatch", "forced_c0", "no_estimate"])
def test_c0_pdf_fallback_and_no_estimate_keep_their_reasons(snapshot_root, tmp_path, monkeypatch, case):
    pytest.importorskip("reportlab")
    if case == "fallback":
        write_fixture(snapshot_root, signal_date="2026-10-17")
        payload = _c0_report_payload(preopen_h1=preopen.build_h1_block(STOCK_6488, "2026-10-16"))
        needles = ("【注意】開盤前版不可用（preopen_future_signal），本次 H1 改用 C0 基準。原因：開盤前版快照的訊號日晚於本次分析資料日。",
                   "本報告目標：", "到期交易日\n20261019", "模型效果及交易效益未驗證", "機率校準\n尚未校準",
                   "上漲機率\n53.00%", "預估報酬\n+0.10%")
        missing = ("開盤前版必要揭露", "C0 基準（備援）", "本次結果", "已產生估計")
    elif case in ("expired", "target_mismatch"):
        signal, target = ("2026-10-15", "2026-10-16") if case == "expired" else ("2026-10-16", "2026-10-20")
        write_fixture(snapshot_root, signal_date=signal, target_date=target)
        block = preopen.build_h1_block(STOCK_6488, "2026-10-16", base_target_date="2026-10-19")
        payload = _c0_report_payload(preopen_h1=block)
        needles = ("【注意】" + block["notice"], "到期交易日\n20261019", "上漲機率\n53.00%", "預估報酬\n+0.10%")
        missing = ("開盤前版必要揭露", "主要顯示", "每張預估獲利", "上漲機率（開盤前版，校準後）")
    elif case == "forced_c0":
        payload = _c0_report_payload(preopen_h1=preopen.build_h1_block(STOCK_6488, "2026-10-16", source="c0"))
        needles = ("【注意】依設定不使用開盤前版（h1_source_forced_c0），本次 H1 改用 C0 基準。", "本報告目標：")
        missing = ("開盤前版必要揭露", "C0 基準（備援）", "本次結果", "已產生估計")
    else:
        payload = _c0_report_payload(horizon_sessions=63, estimate_status="no_estimate", prediction=None,
                                     comparison_metrics={}, no_estimate_reason="stock_price_older_than_asof",
                                     stock_last_price_date="2026-10-01")
        # 本股最後價格日在第一章「原因」下方（README 契約），資料時間章不再重複
        needles = ("本次結果\n無法估計", "原因\n該股價格資料停在分析資料日之前\n本股最後價格日\n20261001",
                   "本次沒有可呈現的有效價格序列，技術圖與指標無法計算。", "本次沒有可用的模型比較資料。",
                   "本報告目標：訊號日收盤至同市場第63個交易日收盤", "本次方向機率與報酬估計無法計算，原因見第一章。")
        missing = ("最近一日漲跌", "方向判斷", "方向方法", "欄位保留", "上漲機率", "預估報酬", "價格最新日")
    text = _pdf_text(monkeypatch, tmp_path / f"{case}.pdf", payload)
    for needle in needles:
        assert needle in text, needle
    for needle in missing:
        assert needle not in text, needle
    if case == "no_estimate":
        assert text.count("本股最後價格日") == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows 中文字型")
@pytest.mark.parametrize("preopen_used", [False, True], ids=["c0_h63", "h1_preopen_used"])
def test_c0_pdf_no_estimate_lists_the_last_price_day_even_when_it_is_the_analysis_day(
        snapshot_root, tmp_path, monkeypatch, preopen_used):
    """原因不是價格過舊（例如 253 日不完整）時，本股最後價格日等於分析資料日，仍要列出一次（README 契約）。"""
    pytest.importorskip("reportlab")
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    extra = {"preopen_h1": preopen.build_h1_block(STOCK_6488, "2026-10-16", base_target_date="2026-10-19")} if preopen_used else {}
    payload = _c0_report_payload(horizon_sessions=1 if preopen_used else 63, estimate_status="no_estimate", prediction=None,
                                 comparison_metrics={}, no_estimate_reason="latest_exact_253_market_sessions_incomplete",
                                 **extra)
    text = _pdf_text(monkeypatch, tmp_path / "same_day.pdf", payload)
    base = "C0 基準（備援）" if preopen_used else ""
    assert f"{base}本次結果\n無法估計" in text
    assert "原因\n最近253個交易日價格不完整\n本股最後價格日\n20261016" in text
    assert text.count("本股最後價格日") == 1
    assert "上漲機率\n無法計算" not in text and "預估報酬\n無法計算" not in text


def test_selected_h1_summary_lists_identity_and_dates_once(formal_payload, snapshot_root, monkeypatch):
    monkeypatch.setattr(report, "_converter", lambda: lambda text: text)
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    item = copy.deepcopy(formal_payload)
    preopen.attach_selected_h1(item, source="auto", root=snapshot_root)
    summary = report.build_report_sections(item)[0]
    main, backup, disclosure = (dict(table["rows"]) for table in summary["tables"])
    # 股票與市場移到主要表格；資料日與相同的目標日只在「訊號日至目標日」
    assert main["股票"].startswith("2330 ") and main["市場與產業"].startswith("上市市場")
    assert main["前一晚美股"] == "前一晚美股收漲" and "模型說明" not in main and "資料註記" not in main
    assert not {"股票", "市場與產業", "資料日", "目標交易日收盤"} & set(backup)
    assert "日期提醒" not in main
    # 預測目標（同一個收盤對收盤定義）只在必要揭露寫一次
    assert "預測目標" not in backup and disclosure["預測目標"].startswith("下一交易日收盤相對訊號日收盤的方向（收盤對收盤）")
    # 未校準由備援表「機率校準」列呈現；提醒段落註明是備援對照表的機率（開盤前版是校準後）
    assert backup["機率校準"] == "未校準" and "備援對照表的上漲機率不能直接視為實際命中率。" in summary["paragraphs"]
    # 主要／備援的分工與模型名稱只寫在表名，不另寫說明段落
    assert summary["tables"][0]["title"] == "H1 開盤前版預測（主要顯示）：HGB，含前一晚美股"
    assert not any("H1 主要預測來源" in text for text in summary["paragraphs"])
    visible = "\n".join(report._visible_strings([summary]))
    assert visible.count("HGB，含前一晚美股") == 1 and "模型 ffffffffffff" not in visible


def test_selected_h1_reminder_names_the_backup_probability_for_an_unmapped_status(formal_payload, snapshot_root, monkeypatch):
    monkeypatch.setattr(report, "_converter", lambda: lambda text: text)
    write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    item = copy.deepcopy(formal_payload)
    item["prediction"]["calibration_status"] = "uncalibrated_new_reason"
    item["preopen_h1"] = preopen.build_h1_block(STOCK_2330, "2026-10-16", base_label=preopen.SELECTED_BASE_LABEL,
                                                base_target_date="2026-10-19")
    summary = report.build_report_sections(item)[0]
    # 「機率校準」列顯示不出未校準：保留完整提醒，並註明是備援對照表的機率
    assert dict(summary["tables"][1]["rows"])["機率校準"] == "未確認（原始狀態見資料檔）"
    assert "備援對照表的機率尚未校準，不能直接視為實際命中率。" in summary["paragraphs"]


@pytest.mark.parametrize("signal,target,base_target,nested,reason", [
    ("2026-10-15", "2026-10-16", "2026-10-19", False, "preopen_stale"),
    ("2026-10-15", "2026-10-16", None, False, "preopen_stale"),
    ("2026-10-16", "2026-10-19", "2026-10-20", True, "preopen_target_mismatch"),
    ("2026-10-16", "2026-10-19", None, False, "preopen_base_target_missing"),
], ids=["expired", "expired-without-calendar-target", "target-mismatch-with-nested-target", "fresh-without-calendar-target"])
def test_selected_h1_date_fallback_displays_only_current_estimate(
        formal_payload, snapshot_root, tmp_path, monkeypatch, signal, target, base_target, nested, reason):
    _stub_rendering(monkeypatch)
    write_fixture(snapshot_root, signal_date=signal, target_date=target)
    item = copy.deepcopy(formal_payload)
    if nested:
        item.pop("target_session_date")
        item["prediction"]["target_session_date"] = base_target
    else:
        item["target_session_date"] = base_target
    original = copy.deepcopy(item["prediction"])
    with preopen.selected_h1_overlay("auto"):
        result = report.write_candidate_report(_sign(item), tmp_path / "reports")
    block = item["preopen_h1"]
    assert (block["status"], block["reason"], block["base_target_date"]) == ("fallback", reason, base_target)
    assert item["prediction"] == original
    assert result["validation"]["valid"] is True
    sidecar = json.loads(Path(result["json_path"]).read_text(encoding="utf-8"))
    assert sidecar["payload"]["preopen_h1"] == block
    assert item["runtime_payload_sha256"] == _sign(dict(item))["runtime_payload_sha256"]
    assert report.validate_candidate_report(item, Path(result["pdf_path"]))["valid"] is True
    summary = sidecar["sections"][0]
    assert len(summary["tables"]) == 1
    table = summary["tables"][0]
    assert table["title"] == f"本股預測（{preopen.SELECTED_BASE_LABEL}）"
    main = dict(table["rows"])
    assert main["上漲機率"] == report._number(original["prob_up"], True)
    assert main["預估報酬"] == report._number(original["expected_return"], True)
    assert f"原目標日 {target.replace('-', '')}" in summary["paragraphs"][0]
    assert f"本次目標日 {preopen.cd.display_day(base_target, empty='未確認')}" in summary["paragraphs"][0]
    assert "主要顯示" not in "\n".join(report._visible_strings([summary]))


@pytest.mark.parametrize("target_state", ["absent", "null", "empty", "blank"])
def test_selected_h1_missing_report_target_preserves_evidence_without_estimate(
        formal_payload, snapshot_root, tmp_path, monkeypatch, target_state):
    _stub_rendering(monkeypatch)
    meta = write_fixture(snapshot_root, signal_date="2026-10-16", target_date="2026-10-19")
    item = copy.deepcopy(formal_payload)
    if target_state == "absent":
        item.pop("target_session_date")
    else:
        item["target_session_date"] = {"null": None, "empty": "", "blank": "  "}[target_state]
    item["prediction"].update(prob_up=None, expected_return=None, prediction_status="no_estimate",
                              reason_zh="本股沒有可用的底層估值。")
    before = copy.deepcopy(_sign(item))
    required_output = tmp_path / "required"
    with preopen.selected_h1_overlay("preopen"), pytest.raises(
            preopen.PreopenRequiredError, match="preopen_required_unavailable:preopen_base_target_missing"):
        report.write_candidate_report(item, required_output)
    assert item == before and not required_output.exists()

    with preopen.selected_h1_overlay("auto"):
        result = report.write_candidate_report(item, tmp_path / "auto")
    block = item["preopen_h1"]
    assert (block["status"], block["display_source"], block["reason"], block["base_target_date"]) == (
        "fallback", "c0", "preopen_base_target_missing", None)
    assert block["observed_meta"]["snapshot_sha256"] == meta["snapshot_sha256"]
    assert block["observed_row"]["signal_date"] == "2026-10-16"
    assert block["observed_row"]["target_date"] == "2026-10-19"
    assert 0 <= block["observed_row"]["p_up"] <= 1 and block["observed_row"]["exp_ret"] is not None
    assert not {"p_up", "exp_ret"} & block.keys()
    assert item["prediction"] == before["prediction"]
    assert result["validation"]["valid"] is True
    sidecar = json.loads(Path(result["json_path"]).read_text(encoding="utf-8"))
    assert sidecar["payload"]["preopen_h1"] == block
    summary = sidecar["sections"][0]
    assert "原訊號日 20261016、原目標日 20261019；本次目標日 未確認" in summary["paragraphs"][0]
    assert "本次正式報告缺少目標日" in summary["paragraphs"][0]
    assert len(summary["tables"]) == 1
    rows = dict(summary["tables"][0]["rows"])
    assert rows["無法估計原因"] == "本股沒有可用的底層估值"
    assert not {"上漲機率", "預估報酬", "上漲機率（校準後）", "預估收盤報酬（校準後）"} & rows.keys()

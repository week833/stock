"""Synthetic app/report boundaries; never read a model, Central data, or a ledger."""
from __future__ import annotations

import csv
from datetime import datetime
import json
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

import app
import daily_contract
import paths
import preopen_source
import reporting


ASOF = "2026-10-16"
TARGET = "2026-10-19"
SNAPSHOT_TARGET = "2026-10-20"
# 正式選擇流程（共用唯讀 reader 的新鮮度與 PIT 規則）；flow 預設換成合成選擇，shared_snapshot 換回此流程。
REAL_CHOOSE = preopen_source.choose


@pytest.fixture
def flow(monkeypatch, tmp_path):
    universe = pd.DataFrame([{"stock_id": "2330", "market": "TWSE", "name": "合成股票"}])
    forecast = pd.DataFrame([{
        "stock_id": "2330", "market": "TWSE", "session_date": ASOF,
        "target_session_date": TARGET, "prediction_status": "predicted",
        "prob_up": 0.6, "expected_return": 0.01, "calibration_status": "uncalibrated",
    }])
    inputs = {
        "market_sessions": {"TWSE": [ASOF, TARGET]}, "asof_by_market": {"TWSE": ASOF},
        "universe": universe, "evidence": {"calendar_verified_by_market": {"TWSE": True}},
        "policy_binding": {}, "metadata": {
            "asof": ASOF, "snapshot_fingerprint": "synthetic", "version_labels": [], "warnings": [],
            "c0_scope_coverage": {"excluded": []}, "data_time": {},
            "inference_run_time": "2026-10-18T12:00:00+08:00",
            "ordinary_identity_verified_asof": ASOF, "ordinary_identity_observed_at": ASOF,
        },
    }
    model = {"schema": "synthetic", "models_by_horizon": {"1": {}}, "metadata": {
        "feature_schema": "synthetic", "feature_order": ["return_5"],
        "target_definition": "synthetic H1", "source_evidence": {"eligible_stock_market_pairs": [["2330", "TWSE"]]},
    }}
    active = {"artifact_binding": {"sha256": "a" * 64, "qa_override": True}}
    state = SimpleNamespace(forecast=forecast, inputs=inputs, forward_calls=[], reports=[], snapshot_target=None)

    def choose(requested, origin, expected):
        if state.snapshot_target is not None:
            return preopen_source.PreopenChoice(requested, origin, "preopen", "available",
                expected_signal_date=expected, describe_text="synthetic snapshot",
                snapshot=SimpleNamespace(meta={"target_date": state.snapshot_target}))
        return preopen_source.PreopenChoice(requested, origin, "c0", "not_requested",
            reason="model_source_forced_c0", expected_signal_date=expected)

    def forward(frame, source_inputs, runtime, *, db_path=None):
        state.forward_calls.append(frame.copy(deep=True))
        calibrated = frame.copy(deep=True)
        calibrated["prob_up"] = 0.75
        calibrated["calibration_version"] = "forward-synthetic"
        return {"predictions": calibrated.to_dict("records"), "forward_binding": {"synthetic": True}}

    def capture_report(project, predictions, coverage, meta, metadata, moment, **kwargs):
        state.reports.append({"predictions": predictions.copy(deep=True), "coverage": coverage.copy(deep=True),
            "meta": meta, "context": kwargs["report_context"]})
        return tmp_path / "report.xlsx"

    contract = SimpleNamespace(predict_c0_by_market=lambda *a, **k: (None, state.forecast.copy(deep=True)),
                               process_c0_forward=forward)
    monkeypatch.setattr(daily_contract, "load_c0_model", lambda path=None:
        (SimpleNamespace(FEATURE_ORDER=("return_5",)), model, tmp_path / "model.json", active))
    monkeypatch.setattr(daily_contract, "shared_module", lambda *a: contract)
    monkeypatch.setattr(daily_contract, "bind_daily_snapshot", lambda *a, **k: {})
    monkeypatch.setattr(app, "runtime_report_bindings", lambda *a, **k: {})
    monkeypatch.setattr(app, "load_c0_inputs", lambda *a, **k: inputs)
    monkeypatch.setattr(app, "report", capture_report)
    monkeypatch.setattr(preopen_source, "choose", choose)
    return state


@pytest.fixture
def shared_snapshot(flow, monkeypatch, preopen_fixture):
    """改走正式 choose 與共用唯讀 reader；快照只含合成股票 2330，由共用 fixture 寫在暫存目錄。"""
    monkeypatch.setattr(preopen_source, "choose", REAL_CHOOSE)
    return lambda signal_date, target_date: preopen_fixture(
        signal_date=signal_date, target_date=target_date, stock_ids=["2330"], markets=["TWSE"])


def test_required_unavailable_never_calls_forward(flow, shared_snapshot, tmp_path):
    # 必要模式且快照真正不可用（訊號日晚於分析日＝PIT 衝突，新規則仍拒用）：在 C0 前瞻帳冊與報告之前失敗。
    shared_snapshot(TARGET, SNAPSHOT_TARGET)
    with pytest.raises(preopen_source.PreopenRequiredError, match="preopen_future_signal"):
        app.predict(namespace_root=tmp_path / "output", no_open=True, model_source="preopen")
    assert flow.forward_calls == []
    assert flow.reports == []
    assert not (tmp_path / "output").exists()


@pytest.mark.parametrize("source", ["preopen", "auto"])
def test_target_mismatch_keeps_preopen_and_notes_original_target(flow, shared_snapshot, tmp_path, capsys, source):
    # 快照可用、只有目標日與本報告日曆不同：不拋出、不回退；H1 為開盤前版，原目標日與數值保留並加日期提醒。
    shared_snapshot(ASOF, SNAPSHOT_TARGET)
    app.predict(namespace_root=tmp_path / "output", no_open=True, model_source=source)
    note = "日期提醒：沿用開盤前版原目標日 20261020；本報告日曆目標日 20261019，預測日期與數值維持原值。"
    output = capsys.readouterr().out
    assert output.count(note) == 1 and "開盤前版不可用" not in output
    assert len(flow.forward_calls) == 1  # C0 前瞻帳冊照常執行（備援）
    result = flow.reports[0]
    context = result["context"]
    assert context["model_source"] == "preopen" and context["preopen_status"]["status"] == "available"
    assert context["preopen_status"]["reason"] is None and context["preopen_meta"]["target_note_zh"] == note
    assert context["model_source_note"].endswith("；" + note)
    assert (context["base_session"], context["target_session"]) == (ASOF, TARGET)
    assert context["preopen_meta"]["target_date"] == SNAPSHOT_TARGET
    preopen_rows = result["predictions"].loc[result["predictions"].model_source.eq("preopen")]
    assert preopen_rows.target_session_date.tolist() == [SNAPSHOT_TARGET]


@pytest.mark.parametrize("failure,reason", [
    ("base", "C0_market_base_session_differs_from_market_asof"),
    ("empty", "C0_no_valid_model_predictions"),
    ("coverage", "C0_forecast_pool_accounting_incomplete"),
])
def test_invalid_forecast_scope_fails_before_forward(flow, tmp_path, failure, reason):
    flow.snapshot_target = TARGET
    if failure == "base":
        flow.forecast.loc[0, "session_date"] = "2026-10-15"
    elif failure == "empty":
        flow.forecast.loc[0, "prediction_status"] = "blocked"
    else:
        flow.inputs["universe"] = pd.concat([flow.inputs["universe"], pd.DataFrame([
            {"stock_id": "2454", "market": "TWSE", "name": "另一合成股票"}])], ignore_index=True)
    with pytest.raises(RuntimeError, match=reason):
        app.predict(namespace_root=tmp_path / "output", no_open=True, model_source="preopen")
    assert flow.forward_calls == []
    assert flow.reports == []


def test_auto_prints_only_final_fallback_and_keeps_calibrated_values(flow, shared_snapshot, tmp_path, capsys):
    # 訊號日晚於分析日（PIT 衝突）新規則下仍不可用：auto 回退 C0，只印最終回退訊息，前瞻校準值保留。
    shared_snapshot(TARGET, SNAPSHOT_TARGET)
    app.predict(namespace_root=tmp_path / "output", no_open=True, model_source="auto")
    output = capsys.readouterr().out
    assert output.count("開盤前版不可用（preopen_future_signal：") == 1
    assert "H1 模型來源：開盤前版" not in output and "日期提醒" not in output
    assert len(flow.forward_calls) == 1
    result = flow.reports[0]
    assert result["predictions"].probability.tolist() == [0.75]
    assert result["predictions"].expected_return.tolist() == [0.01]
    assert result["context"]["base_session"] == ASOF
    assert result["context"]["target_session"] == TARGET
    assert result["context"]["model_source"] == "c0"
    assert result["context"]["preopen_status"]["reason"] == "preopen_future_signal"


@pytest.fixture
def report_case():
    frame = pd.DataFrame([
        {"stock_id": "2330", "market": "TWSE", "name": "=合成股票", "probability": 0.625, "expected_return": -0.0125},
        {"stock_id": "2454", "market": "TWSE", "name": None, "probability": 0.5, "expected_return": 0.002},
    ])
    meta = {"asof": ASOF, "warnings": []}
    context = {"effective_profile": "C0", "horizon": 1, "price_basis": "adjusted_close_return",
        "ranking_status": "model_values_displayed_effect_unknown", "model_source": "c0",
        "run_id": "synthetic_flow", "base_session": ASOF, "target_session": TARGET}
    return frame, meta, context


def test_report_context_checked_once_before_any_output_creation(report_case, monkeypatch, tmp_path):
    frame, meta, context = report_case
    checked = []
    validate = reporting._current_context

    def counted(*args):
        checked.append(True)
        return validate(*args)

    class OutputBoundary(RuntimeError):
        pass

    def stop_before_mkdir(*args, **kwargs):
        raise OutputBoundary("output creation boundary")

    monkeypatch.setattr(reporting, "_current_context", counted)
    monkeypatch.setattr(reporting, "excel_runtime", lambda project: (Path("node.exe"), Path("builder.mjs")))
    monkeypatch.setattr(Path, "mkdir", stop_before_mkdir)
    with pytest.raises(OutputBoundary):
        reporting.report(tmp_path, frame, pd.DataFrame(), meta, {}, datetime.fromisoformat("2026-10-18T12:00:00+08:00"),
            namespace_root=tmp_path / "output", report_context=context)
    assert checked == [True]
    assert not (tmp_path / "output").exists()


def test_invalid_report_context_cannot_create_output(report_case, monkeypatch, tmp_path):
    frame, meta, context = report_case
    context["effective_profile"] = "invalid"
    monkeypatch.setattr(reporting, "excel_runtime", lambda project: (Path("node.exe"), Path("builder.mjs")))
    with pytest.raises(ValueError, match="current_report_requires_C0_H1"):
        reporting.report(tmp_path, frame, pd.DataFrame(), meta, {}, datetime.fromisoformat("2026-10-18T12:00:00+08:00"),
            namespace_root=tmp_path / "output", report_context=context)
    assert not (tmp_path / "output").exists()


def test_report_uses_new_formal_root_and_preserves_isolated_paths(report_case, monkeypatch, tmp_path):
    frame, meta, context = report_case
    formal_root = tmp_path / "次日Top10"
    project = tmp_path / "project"
    monkeypatch.setattr(paths, "DEFAULT_REPORT_ROOT", formal_root)
    monkeypatch.delenv("TOP10_VISIBLE_REPORT_ROOT", raising=False)
    monkeypatch.setattr(reporting, "excel_runtime", lambda project: (Path("node.exe"), Path("builder.mjs")))

    def write_fixture_excel(command, **kwargs):
        Path(command[3]).write_bytes(b"fixture workbook")

    monkeypatch.setattr(reporting.subprocess, "run", write_fixture_excel)
    moment = datetime.fromisoformat("2026-10-18T12:00:00+08:00")
    output = reporting.report(project, frame, pd.DataFrame(), meta, {}, moment, report_context=context)
    reports = formal_root / "完整報告"
    assert output == reports / "20261019" / "synthetic_flow" / "report.xlsx"
    visible = reporting.flat_report_path(project, TARGET)
    assert visible == formal_root / "20261019.xlsx"
    assert visible.read_bytes() == output.read_bytes()
    latest = json.loads((reports / "latest.json").read_text(encoding="utf-8"))
    assert Path(latest["report"]) == output
    assert Path(latest["manifest"]).parent == output.parent

    isolated = tmp_path / "isolated"
    assert paths.runtime_paths(project, isolated).reports == isolated / "reports"
    assert reporting.flat_report_path(project, TARGET, namespace_root=isolated) == (
        project / "data" / "reports" / "20261019.xlsx")


def test_csv_preserves_numbers_escaping_and_one_shared_row_context(report_case, monkeypatch, tmp_path):
    frame, meta, context = report_case
    payload = reporting.prepare_payload(frame, pd.DataFrame(), meta, {},
        datetime.fromisoformat("2026-10-18T12:00:00+08:00"), report_context=context)
    serialize = reporting.json.dumps
    row_context_calls = []

    def counted(value, *args, **kwargs):
        if isinstance(value, dict) and {"target_session", "return_unit", "ranking_policy"} <= value.keys():
            row_context_calls.append(value.copy())
        return serialize(value, *args, **kwargs)

    monkeypatch.setattr(reporting.json, "dumps", counted)
    destination = tmp_path / "report.csv"
    reporting._write_csv(destination, payload)
    with destination.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    # 每檔只寫一列（前十檔以欄位標示，C0 欄名為「研究展示」）；共同脈絡只寫一列「報告脈絡」，其餘原始資料見 report.json。
    assert [row["資料類型"] for row in rows] == ["全部已分析股票", "全部已分析股票", "模型來源與必要揭露", "報告脈絡"]
    predictions = rows[:2]
    assert [row["上漲機率（小數）"] for row in predictions] == ["0.625", "0.5"]
    assert [row["預估漲幅%（小數）"] for row in predictions] == ["-0.0125", "0.002"]
    assert [row["股票名稱"] for row in predictions] == ["'=合成股票", "未提供"]
    assert [row["研究展示"] for row in predictions] == ["是", "是"] and "Top10" not in rows[0]
    assert {row["原始脈絡資料"] for row in predictions} == {""}
    shared_context = json.loads(rows[-1]["原始脈絡資料"])
    assert shared_context["target_session"] == "20261019"
    assert row_context_calls == [shared_context]

"""Selected activation dispatch, explicit research and explicit legacy QA."""
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

import tw_single_stock_c0 as single


@pytest.fixture(autouse=True)
def isolated_activation(monkeypatch):
    monkeypatch.setattr(single.selected, "analysis_binding", lambda: None)
    monkeypatch.setattr(single.selected, "pin_selected_overlay_sources",
        lambda **kwargs: pytest.fail("only selected report generation should pin overlay sources"), raising=False)


@pytest.fixture
def overlay_pins(monkeypatch):
    calls = []
    evidence = object()

    def pin(*, h1_source, h63_source):
        calls.append((h1_source, h63_source))
        return evidence

    monkeypatch.setattr(single.selected, "pin_selected_overlay_sources", pin)
    return calls, evidence


def test_local_report_default_uses_relocated_c0_directory(monkeypatch):
    calls = []
    monkeypatch.setattr(single, "generate_estimate", lambda *args, **kwargs: calls.append(kwargs))
    assert single.main(63, ["--stock", "2330"]) == 0
    assert calls[0]["output_dir"] == Path(r"D:\TWStockData\report\個股分析\c0")


def test_absent_activation_keeps_existing_generator(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(single, "generate_estimate", lambda *args, **kwargs: calls.append((args, kwargs)))
    monkeypatch.setitem(sys.modules, "stock_daily_candidate_runtime", SimpleNamespace(
        generate_candidate_reports=lambda *args, **kwargs: pytest.fail("候選模式不應被載入")))
    assert single.main(63, ["--stock", "2330", "--output-dir", str(tmp_path)]) == 0
    assert calls[0][0] == (63, "2330")
    assert calls[0][1]["model_path"] is None
    assert calls[0][1]["both_horizons"] is False


def test_selected_activation_is_default_and_keeps_same_output_dir(monkeypatch, tmp_path, overlay_pins):
    calls = []
    heads = []

    class Lease:
        def __init__(self):
            self.closes = 0

        def close(self):
            self.closes += 1

    original_lease, pinned_lease = Lease(), Lease()
    binding = single.selected._HeadLeaseBinding({"schema": "single-stock-selected-runtime-binding-v1",
        "deployment_binding": {"activation_id": "fixture"}}, original_lease)

    def head_binding(digest):
        head = single.selected._HeadLeaseBinding({"head_sha256": digest}, pinned_lease)
        heads.append(head)
        return head

    def generate_selected_reports(*args, **kwargs):
        active = kwargs["activation_binding"]
        try:
            calls.append((args, kwargs))
            assert original_lease.closes == 1 and pinned_lease.closes == 0
            assert len(heads) == 1 and heads[0]._source_lease is None
            assert not heads[0]._source_finalizer.alive
            assert active._source_lease is pinned_lease and active._source_finalizer.alive
        finally:
            single.selected.close_source_lease(active)

    monkeypatch.delenv(single.selected.BINDING_ENV, raising=False)
    monkeypatch.setattr(single.selected, "analysis_binding", lambda: binding)
    monkeypatch.setattr(single.selected, "_head_binding", head_binding)
    monkeypatch.setattr(single.selected, "generate_selected_reports", generate_selected_reports)
    monkeypatch.setattr(single, "generate_estimate", lambda *a, **k: pytest.fail("selected must not use legacy"))
    monkeypatch.setattr(single.contract, "load_active_c0_model", lambda *a, **k: pytest.fail("shared current must not load"))
    assert single.main(63, ["--stock", "2330", "--both-horizons", "--output-dir", str(tmp_path),
        "--pinned-head-sha256", "a" * 64, "--h1-source", "auto", "--h63-source", "auto"]) == 0
    pins, overlay_sources = overlay_pins
    assert pins == [("auto", "auto")]
    assert calls == [(("2330",), {"output_dir": tmp_path, "cache_dir": None, "horizons": (1, 63),
        "pinned_head_sha256": "a" * 64, "activation_binding": {**binding, "head_sha256": "a" * 64},
        "overlay_sources": overlay_sources})]
    assert original_lease.closes == pinned_lease.closes == 1
    assert not binding._source_finalizer.alive
    assert not calls[0][1]["activation_binding"]._source_finalizer.alive
    for owner in (binding, heads[0], calls[0][1]["activation_binding"]):
        single.selected.close_source_lease(owner)
    assert original_lease.closes == pinned_lease.closes == 1


@pytest.mark.parametrize("horizon,extra,env_modes,expected_horizons,expected_modes,expected_hooks", [
    (1, ["--h1-source", "preopen", "--h63-source", "xs"], ("c0", "invalid"), (1,), ("preopen", None), (True, False)),
    (63, ["--h63-source", "xs", "--h1-source", "preopen"], ("invalid", "legacy"), (63,), (None, "xs"), (False, True)),
    (63, ["--both-horizons"], (" AUTO ", " OFF "), (1, 63), ("auto", "off"), (True, True)),
], ids=["h1-only-cli-wins", "h63-only-cli-wins", "both-resolved-from-env"])
def test_selected_cli_pins_exact_horizons_and_preserves_hooks(
        monkeypatch, tmp_path, overlay_pins, horizon, extra, env_modes, expected_horizons, expected_modes, expected_hooks):
    import stock_candidate_report as report

    pin = "a" * 64
    binding = {"schema": "single-stock-selected-runtime-binding-v1", "head_sha256": pin}
    pins, overlay_sources = overlay_pins
    monkeypatch.setenv(single.selected.BINDING_ENV, "fixture-parent-pin")
    monkeypatch.setenv(single.preopen.SOURCE_ENV, env_modes[0])
    monkeypatch.setenv(single.h63xs.SOURCE_ENV, env_modes[1])
    monkeypatch.setattr(single.selected, "analysis_binding", lambda: binding)
    monkeypatch.setattr(single.selected, "rebind_job_head", lambda *a: pytest.fail("must retain the inherited parent pin"))
    generated = []

    def generate(query, **kwargs):
        assert pins == [expected_modes] and kwargs["overlay_sources"] is overlay_sources
        assert kwargs["activation_binding"] is binding and kwargs["pinned_head_sha256"] == pin
        assert kwargs["horizons"] == expected_horizons
        assert (report._PREOPEN_H1_ATTACHER.get() is not None,
                report._H63_XS_ATTACHER.get() is not None) == expected_hooks
        generated.append(query)

    monkeypatch.setattr(single.selected, "generate_selected_reports", generate)
    assert single.main(horizon, ["--stock", "2330", "--pinned-head-sha256", pin, "--output-dir", str(tmp_path), *extra]) == 0
    assert generated == ["2330"]
    assert report._PREOPEN_H1_ATTACHER.get() is None and report._H63_XS_ATTACHER.get() is None


def test_selected_overlay_pin_failure_closes_lease_without_generation_or_legacy_fallback(monkeypatch, tmp_path, capsys):
    closed = []
    binding = single.selected._HeadLeaseBinding({"head_sha256": "a" * 64},
        SimpleNamespace(close=lambda: closed.append("closed")))
    monkeypatch.setattr(single.selected, "analysis_binding", lambda: binding)

    def pin(*, h1_source, h63_source):
        assert (h1_source, h63_source) == ("auto", None) and not closed
        raise single.selected.SelectedDeploymentError("fixture_overlay_source_pin_failed")

    monkeypatch.setattr(single.selected, "pin_selected_overlay_sources", pin)
    monkeypatch.setattr(single.selected, "generate_selected_reports", lambda *a, **k: pytest.fail("no selected report"))
    monkeypatch.setattr(single, "generate_estimate", lambda *a, **k: pytest.fail("no legacy fallback"))
    assert single.main(1, ["--stock", "2330", "--h1-source", "auto", "--output-dir", str(tmp_path)]) == 2
    assert closed == ["closed"] and not binding._source_finalizer.alive
    assert "fixture_overlay_source_pin_failed" in capsys.readouterr().err


def test_selected_cli_forwards_stock_phase_callback(monkeypatch, tmp_path, capsys, overlay_pins):
    monkeypatch.setenv("DSTOCK_SINGLE_STOCK_PHASE_PROGRESS", "1")
    monkeypatch.setattr(single.selected, "analysis_binding", lambda: {"fixture": True})

    def generate(stock, **kwargs):
        assert stock == "2330"
        for phase in ("data_check", "data_prepare", "model", "pdf"):
            kwargs["progress_callback"](phase)

    monkeypatch.setattr(single.selected, "generate_selected_reports", generate)
    assert single.main(63, ["--stock", "2330", "--output-dir", str(tmp_path), "--h63-source", "auto"]) == 0
    assert overlay_pins[0] == [(None, "auto")]
    import json
    lines = capsys.readouterr().out.splitlines()
    assert all(line.startswith("[SINGLE_STOCK_PHASE] ") for line in lines)
    events = [json.loads(line.split(" ", 1)[1]) for line in lines]
    assert [event["phase"] for event in events] == ["data_check", "data_prepare", "model", "pdf"]
    assert all(event["stock_id"] == "2330" and event["schema"] == "single-stock-progress-v1" for event in events)


def test_explicit_c0_is_qa_even_when_selected_pointer_is_invalid(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(single.selected, "analysis_binding", lambda: pytest.fail("explicit QA must not load activation"))
    monkeypatch.setattr(single, "generate_estimate", lambda *args, **kwargs: calls.append(kwargs))
    assert single.main(1, ["--stock", "2330", "--c0-model", "qa.json", "--output-dir", str(tmp_path)]) == 0
    assert calls[0]["model_path"] == Path("qa.json")


@pytest.mark.parametrize("fail_at", ["binding", "generation"])
def test_selected_failure_never_falls_back(monkeypatch, tmp_path, fail_at, overlay_pins):
    def fail(*args, **kwargs):
        raise ValueError("selected_integrity_failure")
    monkeypatch.setattr(single.selected, "analysis_binding", fail if fail_at == "binding" else lambda: {"fixture": True})
    monkeypatch.setattr(single.selected, "generate_selected_reports", fail)
    monkeypatch.setattr(single, "generate_estimate", lambda *a, **k: pytest.fail("no legacy fallback"))
    assert single.main(1, ["--stock", "2330", "--output-dir", str(tmp_path), "--h1-source", "auto"]) == 2
    assert overlay_pins[0] == ([] if fail_at == "binding" else [("auto", None)])


@pytest.mark.parametrize(("query", "match"), [("2330", "exact"), ("\u53f0\u7a4d\u96fb", "exact"),
    ("\u7a4d\u96fb", "contains")])
def test_resolver_does_not_load_any_model(monkeypatch, tmp_path, capsys, query, match):
    context = {"current_identity": {"records": [{"stock_id": "2330", "stock_name": "台積電", "market": "TWSE"}]},
        "descriptor": {"snapshot_fingerprint": "a" * 64}, "asof": "2026-10-16",
        "data_time": {"price_physical_verified": False}, "verification_scope": "stock_resolution_only"}
    monkeypatch.setattr(single.selected, "load_selected_resolution_context", lambda *a, **k: context)
    monkeypatch.setattr(single.selected, "load_selected_context", lambda *a, **k: pytest.fail("resolver must not build full context"))
    monkeypatch.setattr(single.contract, "load_active_c0_model", lambda *a, **k: pytest.fail("resolver must not load C0"))
    output = tmp_path / "resolution.json"
    assert single.main(1, ["--resolve-stock", query, "--output-json", str(output)]) == 0
    assert f"1. 2330 台積電｜{match}｜score={1.0 if match == 'exact' else 0.8}" in capsys.readouterr().out
    import json
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["schema"] == "single-current-selected-stock-resolution-v1"
    assert result["verification_scope"] == "stock_resolution_only"
    assert result["data_time"]["price_physical_verified"] is False


def test_resolver_closes_inherited_job_lease_on_error(monkeypatch):
    pin = "a" * 64
    closed = []
    lease = SimpleNamespace(close=lambda: closed.append(pin))
    job = single.selected._HeadLeaseBinding({"head_sha256": pin}, lease)
    monkeypatch.setenv(single.selected.BINDING_ENV, "fixture")
    monkeypatch.setattr(single.selected, "analysis_binding", lambda: job)

    def fail(digest, *, activation_binding):
        assert digest == pin and activation_binding is job and not closed
        raise ValueError("fixture_resolution_failure")

    monkeypatch.setattr(single.selected, "load_selected_resolution_context", fail)
    assert single.main(1, ["--resolve-stock", "2330"]) == 2
    assert closed == [pin]


def test_candidate_flag_dispatches_without_legacy_contract_validator(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(single, "generate_estimate", lambda *args, **kwargs: pytest.fail("不可分派至舊C0"))
    monkeypatch.setattr(single.contract, "load_active_c0_model", lambda *args, **kwargs: pytest.fail("入口不可先載入舊C0模型"))
    monkeypatch.setitem(sys.modules, "stock_daily_candidate_runtime", SimpleNamespace(
        _horizons=lambda text: tuple(int(value) for value in text.split(",")),
        generate_candidate_reports=lambda *args, **kwargs: calls.append((args, kwargs))))
    model = tmp_path / "candidate.json"
    assert single.main(63, ["--stock", "2330", "--candidate-model", str(model),
        "--horizons", "1,63", "--output-dir", str(tmp_path), "--pinned-head-sha256", "a" * 64]) == 0
    assert calls[0][0] == ("2330",)
    assert calls[0][1]["model_path"] == model
    assert calls[0][1]["horizons"] == (1, 63)
    assert calls[0][1]["pinned_head_sha256"] == "a" * 64
    assert "forward_db" not in calls[0][1]


def test_candidate_default_output_is_research_run_not_formal_report_root(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setitem(sys.modules, "stock_daily_candidate_runtime", SimpleNamespace(
        CANDIDATE_ROOT=tmp_path / "candidates", _new_run=lambda root: root / "fixture-run",
        generate_candidate_reports=lambda *args, **kwargs: calls.append(kwargs)))
    assert single.main(1, ["--stock", "2330", "--candidate-model", str(tmp_path / "model.json")]) == 0
    assert calls[0]["horizons"] == (1,)
    assert calls[0]["output_dir"] == tmp_path / "candidates" / "reports" / "fixture-run" / "reports"
    assert calls[0]["output_dir"] != single.DEFAULT_OUTPUT


@pytest.mark.parametrize("extra", [["--c0-model", "old.json"], ["--forward-db", "ledger.sqlite"], ["--resolve-only"]])
def test_candidate_rejects_formal_qa_or_resolution_arguments(extra):
    with pytest.raises(SystemExit) as exc:
        single.main(1, ["--stock", "2330", "--candidate-model", "candidate.json", *extra])
    assert exc.value.code == 2


def test_horizons_without_candidate_flag_is_not_new_legacy_behavior():
    with pytest.raises(SystemExit) as exc:
        single.main(63, ["--stock", "2330", "--horizons", "1,63"])
    assert exc.value.code == 2


def test_candidate_failure_returns_nonzero_and_never_falls_back(monkeypatch, tmp_path):
    def fail(*args, **kwargs):
        raise ValueError("候選模型缺失")

    monkeypatch.setattr(single, "generate_estimate", lambda *args, **kwargs: pytest.fail("不可退回正式模型"))
    monkeypatch.setitem(sys.modules, "stock_daily_candidate_runtime", SimpleNamespace(generate_candidate_reports=fail))
    assert single.main(1, ["--stock", "2330", "--candidate-model", "missing.json",
        "--output-dir", str(tmp_path)]) == 2


def test_fixed_candidate_entry_is_explicit_subcommand_and_no_auto_training():
    entry = Path(__file__).resolve().parents[1] / "tools" / "RUN_SHARED_MODEL_CANDIDATE.cmd"
    text = entry.read_text(encoding="utf-8")
    assert '"%ENTRY%" %*' in text
    assert '"%ENTRY%" --help' in text
    assert "find_python.cmd\" analysis" in text
    assert "current.json" not in text

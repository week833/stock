"""Isolated adoption/report contracts; execution belongs to centralized QA."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
from contextlib import nullcontext
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import stock_daily_selected_deployment as selected


def assert_native_clone(original, cloned):
    assert type(cloned) is type(original)
    if type(original) is dict:
        assert cloned is not original
        assert list(cloned) == list(original)
        for key in original:
            assert_native_clone(original[key], cloned[key])
    elif type(original) is list:
        assert cloned is not original
        assert len(cloned) == len(original)
        for item, other in zip(original, cloned):
            assert_native_clone(item, other)
    elif type(original) is float:
        assert cloned.hex() == original.hex()
    else:
        assert cloned == original


@pytest.mark.parametrize("value,encoded", [
    pytest.param(None, "null", id="null"),
    pytest.param(True, "true", id="bool"),
    pytest.param(2 ** 63, "9223372036854775808", id="integer"),
    pytest.param(1.25, "1.25", id="finite-float"),
    pytest.param(-0.0, "-0.0", id="negative-zero"),
    pytest.param(float.fromhex("0x0.0000000000001p-1022"), "5e-324", id="subnormal"),
    pytest.param(float.fromhex("0x1.fffffffffffffp+1023"), "1.7976931348623157e+308", id="max-float"),
    pytest.param("台積電\n\"2330\"", '"台積電\\n\\"2330\\""', id="unicode-escaping"),
    pytest.param([], "[]", id="empty-list"),
    pytest.param({}, "{}", id="empty-dict"),
    pytest.param({"z": [None, False, -0.0, {"b": 1.25, "a": "中文"}], "a": 7},
        '{"a":7,"z":[null,false,-0.0,{"a":"中文","b":1.25}]}', id="nested-key-order"),
])
def test_native_canonical_and_detached_clone_preserve_bytes_types_and_order(monkeypatch, value, encoded):
    expected = encoded.encode("utf-8")
    assert selected.runtime._canonical(value) == expected
    monkeypatch.setattr(selected.runtime, "_canonical", lambda *a: pytest.fail("native must not clean again"))
    monkeypatch.setattr(selected.copy, "deepcopy", lambda *a: pytest.fail("native must not deepcopy"))
    assert selected._canonical_compatible(value) == expected
    assert selected._digest(value) == hashlib.sha256(expected).hexdigest()
    assert_native_clone(value, selected._detached_clone(value))


class NativeLikeString(str):
    pass


class NativeLikeDict(dict):
    pass


class NativeLikeList(list):
    pass


class NativeLikeTuple(tuple):
    pass


class NativeLikeInt(int):
    pass


class NativeLikeFloat(float):
    pass


@pytest.mark.parametrize("value", [
    pytest.param({True: 1}, id="bool-key"),
    pytest.param({1: "integer", "1": "string"}, id="key-collision-string-last"),
    pytest.param({"1": "string", 1: "integer"}, id="key-collision-integer-last"),
    pytest.param({None: "null-key"}, id="none-key"),
    pytest.param(NativeLikeTuple((1, {"nested": [2]})), id="tuple-subclass"),
    pytest.param({7}, id="set"),
    pytest.param(np.int64(7), id="numpy-int"),
    pytest.param(np.float64(1.25), id="numpy-float"),
    pytest.param(np.bool_(True), id="numpy-bool"),
    pytest.param(np.array(3), id="numpy-array"),
    pytest.param(date(2026, 10, 18), id="date"),
    pytest.param(datetime(2026, 10, 18, 1, 2, tzinfo=timezone.utc), id="datetime"),
    pytest.param(float("nan"), id="nan"),
    pytest.param(float("inf"), id="positive-infinity"),
    pytest.param(float("-inf"), id="negative-infinity"),
    pytest.param(NativeLikeString("中文"), id="str-subclass"),
    pytest.param(NativeLikeDict(value=[1]), id="dict-subclass"),
    pytest.param(NativeLikeList([1]), id="list-subclass"),
    pytest.param(NativeLikeInt(7), id="int-subclass"),
    pytest.param(NativeLikeFloat(1.25), id="float-subclass"),
    pytest.param({NativeLikeString("key"): 1}, id="str-subclass-key"),
    pytest.param({"nested": [np.float64(1.25)]}, id="nested-nonnative"),
])
def test_non_native_canonical_and_clone_use_unchanged_fallback(monkeypatch, value):
    canonical, deepcopy = selected.runtime._canonical, copy.deepcopy
    expected = canonical(value)
    expected_clone = deepcopy(value)
    calls = []

    def old_canonical(item):
        assert item is value
        calls.append("canonical")
        return canonical(item)

    def old_deepcopy(item):
        assert item is value
        calls.append("deepcopy")
        return deepcopy(item)

    monkeypatch.setattr(selected.runtime, "_canonical", old_canonical)
    monkeypatch.setattr(selected.copy, "deepcopy", old_deepcopy)
    assert selected._canonical_compatible(value) == expected
    cloned = selected._detached_clone(value)
    assert type(cloned) is type(expected_clone)
    assert canonical(cloned) == canonical(expected_clone)
    if isinstance(value, dict):
        assert [type(key) for key in cloned] == [type(key) for key in expected_clone]
    if isinstance(value, np.ndarray):
        assert cloned is not value
        assert cloned.dtype == value.dtype
        assert np.array_equal(cloned, expected_clone)
    assert calls == ["canonical", "deepcopy"]


@pytest.mark.parametrize("value", [object(), np.array([1, 2])], ids=["unsupported-object", "multi-item-array"])
def test_non_native_canonical_retains_original_exception(value):
    with pytest.raises((TypeError, ValueError)) as original:
        selected.runtime._canonical(value)
    with pytest.raises(type(original.value)) as compatible:
        selected._canonical_compatible(value)
    assert str(compatible.value) == str(original.value)


@pytest.mark.parametrize("shared", [[], {}], ids=["list-alias", "dict-alias"])
def test_shared_containers_keep_deepcopy_alias_and_input_isolation(monkeypatch, shared):
    value = {"left": shared, "nested": [shared]}
    canonical, deepcopy = selected.runtime._canonical, copy.deepcopy
    expected = canonical(value)
    calls = []

    def old_deepcopy(item):
        calls.append("deepcopy")
        return deepcopy(item)

    monkeypatch.setattr(selected.runtime, "_canonical", lambda *a: pytest.fail("aliases must not reclean"))
    monkeypatch.setattr(selected.copy, "deepcopy", old_deepcopy)
    assert selected._canonical_compatible(value) == expected
    cloned = selected._detached_clone(value)
    assert calls == ["deepcopy"]
    assert cloned["left"] is cloned["nested"][0]
    assert cloned["left"] is not shared
    if type(shared) is list:
        cloned["left"].append("changed")
        assert shared == []
    else:
        cloned["left"]["changed"] = True
        assert shared == {}


def test_tuple_alias_seal_matches_runtime_and_rechecks_mutation(monkeypatch):
    shared = {"name": "\u53f0\u80a1", "values": (-0.0, [True, None, 2 ** 63])}
    value = {"right": (shared, shared), "left": shared}
    canonical = selected.runtime._canonical
    before = hashlib.sha256(canonical(value)).hexdigest()
    monkeypatch.setattr(selected.runtime, "_canonical", lambda *a: pytest.fail("tuples must not reclean"))
    assert selected._digest(value) == before
    cloned = selected._detached_clone(value)
    assert type(cloned["right"]) is tuple
    assert cloned["right"][0] is cloned["right"][1] is cloned["left"]
    assert cloned["left"] is not shared
    shared["values"][1].append("+")
    assert selected._digest(value) == hashlib.sha256(canonical(value)).hexdigest() != before
    assert cloned["left"]["values"][1] == [True, None, 2 ** 63]


@pytest.mark.parametrize("kind", [list, dict], ids=["list-cycle", "dict-cycle"])
def test_cycles_keep_canonical_failure_and_deepcopy_graph(monkeypatch, kind):
    value = kind()
    if kind is list:
        value.append(value)
    else:
        value["self"] = value
    canonical, deepcopy = selected.runtime._canonical, copy.deepcopy
    calls = []

    def old_canonical(item):
        calls.append("canonical")
        return canonical(item)

    def old_deepcopy(item):
        calls.append("deepcopy")
        return deepcopy(item)

    monkeypatch.setattr(selected.runtime, "_canonical", old_canonical)
    monkeypatch.setattr(selected.copy, "deepcopy", old_deepcopy)
    with pytest.raises(RecursionError):
        selected._canonical_compatible(value)
    cloned = selected._detached_clone(value)
    assert cloned is not value
    assert (cloned[0] if kind is list else cloned["self"]) is cloned
    assert calls == ["canonical", "deepcopy"]


def test_native_clone_and_digest_recheck_caller_mutation():
    value = {"left": [{"number": -0.0}], "right": []}
    cloned = selected._detached_clone(value)
    first_digest = selected._digest(value)
    value["left"][0]["number"] = 2.5
    assert cloned["left"][0]["number"].hex() == "-0x0.0p+0"
    assert selected._digest(value) != first_digest
    assert selected._digest(value) == hashlib.sha256(selected.runtime._canonical(value)).hexdigest()
    value["right"] = value["left"]
    alias_clone = selected._detached_clone(value)
    assert alias_clone["left"] is alias_clone["right"]
    alias_clone["left"][0]["number"] = 3.5
    assert value["left"][0]["number"] == 2.5
    value["left"][0]["number"] = np.float64(4.5)
    nonnative_clone = selected._detached_clone(value)
    assert type(nonnative_clone["left"][0]["number"]) is np.float64


def test_native_clone_retains_deepcopy_support_for_large_integers():
    value = {"integer": 1 << 20000}
    cloned = selected._detached_clone(value)
    assert cloned == value and cloned is not value
    assert type(cloned["integer"]) is int


def test_descriptor_reproduction_matches_complete_content_without_encoding(monkeypatch):
    shared = {"unit": "\u80a1", "available": True, "revision": 2 ** 64, "delta": -0.0}
    submitted = {"pinned_sources": [{"entries": [(shared, {"sequence": i}) for i in range(256)]}]}
    reproduced = selected.runtime._clean(submitted)
    assert selected.runtime._canonical(submitted) == selected.runtime._canonical(reproduced)
    monkeypatch.setattr(selected, "_canonical_compatible", lambda *a: pytest.fail("must not encode matching descriptors"))
    assert selected._same_descriptor_encoding(submitted, reproduced) is True


@pytest.mark.parametrize("left,right", [
    pytest.param({"a": True}, {"a": 1}, id="bool-vs-integer"),
    pytest.param({"a": 1}, {"a": 1.0}, id="integer-vs-float"),
    pytest.param({"a": -0.0}, {"a": 0.0}, id="zero-sign"),
    pytest.param({"a": 0, "b": 1}, {"b": 1, "a": 0}, id="reordered-keys"),
    pytest.param({"a": float("nan")}, {"a": None}, id="normalized-nan"),
    pytest.param({1: "first", "1": "second"}, {"1": "second"}, id="normalized-key"),
    pytest.param({"a": 1 << 2049}, {"a": 1 << 2049}, id="large-integer"),
])
def test_descriptor_reproduction_falls_back_to_both_canonical_values(monkeypatch, left, right):
    canonical = selected.runtime._canonical
    calls = []

    def counted(value):
        calls.append(value)
        return canonical(value)

    monkeypatch.setattr(selected, "_canonical_compatible", counted)
    assert selected._same_descriptor_encoding(left, right) is (canonical(left) == canonical(right))
    assert len(calls) == 2 and calls[0] is left and calls[1] is right


@pytest.mark.parametrize("value", [{"a": "\ud800"}, {"\udfff": 1}], ids=["value", "key"])
def test_descriptor_reproduction_does_not_accept_unencodable_text(value):
    with pytest.raises(UnicodeEncodeError):
        selected._same_descriptor_encoding(value, copy.deepcopy(value))


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


@pytest.fixture
def adoption(monkeypatch, tmp_path):
    root = tmp_path / "single"
    pointer = root / "models" / "selected_current.json"
    model = tmp_path / "research" / "candidate_model.json"
    model.parent.mkdir()
    model.write_bytes(b'{"frozen_model_fixture":true}')
    model_hash = hashlib.sha256(model.read_bytes()).hexdigest()
    model.with_suffix(".json.sha256").write_text(model_hash, encoding="utf-8")
    monkeypatch.setattr(selected, "SINGLE_ROOT", root)
    monkeypatch.setattr(selected, "SELECTED_CURRENT", pointer)
    monkeypatch.setattr(selected, "APPROVED_MODEL_PATH", model)
    monkeypatch.delenv(selected.BINDING_ENV, raising=False)
    selected._DIGEST_CACHE.clear()
    selected._MODEL_CACHE.clear()
    feature = Path(selected.__file__).with_name("stock_daily_feature_catalog.py")
    feature_hash = selected._file_sha(feature)
    monkeypatch.setattr(selected, "_load_model", lambda binding: ({"metadata": {
        "runtime_input_contract": {"feature_module_sha256": feature_hash}}}, model))
    note = "User explicitly authorizes the existing model despite mixed benchmark metrics."
    research = save(tmp_path / "research_acceptance.json", {"acceptance": "passed_research_reports_only",
        "research_only": True, "promotion": False, "can_deliver_research_report": True, "model_sha256": model_hash})
    tests = save(tmp_path / "focused_tests.json", {"exit_code": 0, "command": "python -m pytest selected_tests"})
    source = tmp_path / "report_source.py"
    source.write_text("version = 1\n", encoding="utf-8")
    acceptance = tmp_path / "preactivation_acceptance.json"
    save(acceptance, {"schema": selected.ACCEPTANCE_SCHEMA, "consumer_id": "single",
        "status": "passed_preactivation_review", "formal_adoption_authorized": True,
        "model_path": str(model), "model_sha256": model_hash,
        "authorization_note_sha256": selected._authorization(note)["sha256"],
        "research_acceptance": research, "focused_tests": tests,
        "source_bindings": [{"path": str(source), "sha256": selected._file_sha(source)}]})
    published = tmp_path / "published"
    raw = b'{"schema":"head-fixture"}'
    head_hash = hashlib.sha256(raw).hexdigest()
    (published / "_metadata").mkdir(parents=True)
    (published / "_manifests").mkdir()
    (published / "_metadata" / "stock_data_current.json").write_bytes(raw)
    (published / "_manifests" / (head_hash + ".json")).write_bytes(raw)
    monkeypatch.setattr(selected.runtime, "PUBLISHED_ROOT", published)
    binding = {"schema": selected.DEPLOYMENT_SCHEMA, "consumer_id": "single",
        "activation_id": "preactivation-fixture", "approved_at": "2026-10-17T12:00:00+00:00",
        "model_path": str(model), "model_sha256": model_hash, "cache_dir": str(tmp_path / "cache"),
        "authorization": selected._authorization(note), "prior": None}
    return SimpleNamespace(root=root, pointer=pointer, model=model, model_hash=model_hash,
        note=note, acceptance=acceptance, binding=binding, source=source, published=published, head_hash=head_hash)


def activate(case):
    return selected.activate_selected_model(case.model, cache_dir=case.binding["cache_dir"],
        authorization_note=case.note, acceptance_path=case.acceptance)


def candidate_payload(case, horizon=1):
    payload = {"schema": selected.runtime.REPORT_SCHEMA, "language": "zh-TW", "research_only": True, "promotion": False,
        "stock": {"stock_id": "2330", "stock_name": "台積電", "market": "TWSE"},
        "horizon_sessions": horizon, "asof": "2026-10-16", "target_session_date": None,
        "prediction": {"prob_up": 0.58, "expected_return": -0.0123},
        "model_binding": {"path": str(case.model), "sha256": case.model_hash},
        "snapshot_binding": {"head_sha256": case.head_hash, "version_labels": []},
        "source_manifest": [{"route_id": "finmind_month_revenue", "status": "PARTIAL"}],
        "feature_values": [{"value": 0.023}], "analysis_context": {}, "metrics": {"brier": 0.29},
        "feature_limitations": [], "limitations": ["本報告為候選研究，未正式採用，不更新既有模型、指標或前瞻帳本。"],
        "price_history": [{"date": "2026-10-16", "close": 102.0}], "price_volume_unit": "股",
        "data_quality_assessment": {"status": "complete"}, "generated_at": "2026-10-17T12:00:00+00:00"}
    payload["report_context"] = {"schema": "single-stock-report-context-v1", "stock_id": "2330",
        "asof": payload["asof"], "sources": [], "statuses": {}}
    payload["runtime_payload_sha256"] = selected._digest(payload)
    return payload


def test_absent_pointer_has_no_model_or_snapshot_work(adoption, monkeypatch):
    monkeypatch.setattr(selected, "_model_digest", lambda *a: pytest.fail("absent must not read model"))
    monkeypatch.setattr(selected, "load_selected_context", lambda *a: pytest.fail("environment must not build context"))
    assert selected.active_selected_binding() is None
    assert selected.selected_analysis_environment() is None


def test_explicit_activation_is_isolated_and_receipts_are_create_only(adoption):
    shared = adoption.pointer.parents[2] / "shared_current.json"
    shared.write_bytes(b"unchanged-shared-current")
    before = adoption.model.read_bytes()
    first = activate(adoption)
    receipts = {path: path.read_bytes() for path in adoption.pointer.parent.joinpath("selected_receipts").glob("*.json")}
    assert len(receipts) == 2
    assert first == selected.active_selected_binding()
    second = activate(adoption)
    assert second["prior"]["activation_id"] == first["activation_id"]
    assert second["activation_id"] != first["activation_id"]
    assert all(path.read_bytes() == raw for path, raw in receipts.items())
    assert shared.read_bytes() == b"unchanged-shared-current"
    assert adoption.model.read_bytes() == before


def test_old_research_receipt_alone_is_not_activation_acceptance(adoption):
    old = json.loads(adoption.acceptance.read_text(encoding="utf-8"))["research_acceptance"]["path"]
    with pytest.raises(ValueError, match="preactivation_acceptance_required"):
        selected.activate_selected_model(adoption.model, cache_dir=adoption.binding["cache_dir"],
            authorization_note=adoption.note, acceptance_path=old)
    assert not adoption.pointer.exists()


@pytest.mark.parametrize("field,value", [("formal_adoption_authorized", False),
    ("authorization_note_sha256", "0" * 64), ("model_sha256", "0" * 64)])
def test_acceptance_cannot_substitute_authorization_or_model(adoption, field, value):
    document = json.loads(adoption.acceptance.read_text(encoding="utf-8"))
    document[field] = value
    save(adoption.acceptance, document)
    with pytest.raises(ValueError):
        activate(adoption)
    assert not adoption.pointer.exists()


def test_deployment_checks_source_but_later_non_numeric_drift_is_label(adoption):
    adoption.source.write_text("version = 2\n", encoding="utf-8")
    with pytest.raises(ValueError, match="accepted_source_changed"):
        activate(adoption)
    adoption.source.write_text("version = 1\n", encoding="utf-8")
    binding = activate(adoption)
    adoption.source.write_text("version = 3\n", encoding="utf-8")
    assert selected.active_selected_binding() == binding
    environment, job = selected.selected_analysis_environment()
    assert any(item["code"] == "selected_non_numeric_source_differs" for item in job["version_labels"])
    assert json.loads(environment[selected.BINDING_ENV]) == job


def test_environment_refreshes_activation_without_context_or_model_parse(adoption, monkeypatch):
    first = activate(adoption)
    monkeypatch.setattr(selected, "load_selected_context", lambda *a, **k: pytest.fail("no full context"))
    monkeypatch.setattr(selected, "_load_model", lambda *a, **k: pytest.fail("no model parse"))
    env, job = selected.selected_analysis_environment()
    assert job["deployment_binding"] == first
    assert job["head_sha256"] == adoption.head_hash
    assert job["report_context_schema"] == selected.REPORT_CONTEXT_SCHEMA
    identities = [("shared_market_data", adoption.head_hash, None)]
    assert job["snapshot_fingerprint"] == hashlib.sha256(json.dumps(identities, ensure_ascii=True).encode()).hexdigest()
    assert json.loads(env[selected.BINDING_ENV]) == job


def test_model_same_size_restored_mtime_tamper_is_not_cached(adoption):
    activate(adoption)
    stat = adoption.model.stat()
    raw = adoption.model.read_bytes()
    adoption.model.write_bytes(b"x" * len(raw))
    os.utime(adoption.model, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(ValueError, match="model_digest_mismatch"):
        selected.active_selected_binding()


def test_acceptance_byte_tamper_is_not_version_drift(adoption):
    activate(adoption)
    with adoption.acceptance.open("a", encoding="utf-8") as handle:
        handle.write("\n")
    with pytest.raises(ValueError, match="evidence_digest_mismatch"):
        selected.active_selected_binding()


def test_job_retains_legal_activation_and_head_after_new_activation(adoption, monkeypatch):
    first = activate(adoption)
    env, job = selected.selected_analysis_environment()
    second = activate(adoption)
    monkeypatch.setenv(selected.BINDING_ENV, env[selected.BINDING_ENV])
    pinned = selected.analysis_binding()
    assert pinned["deployment_binding"] == first
    assert pinned["head_sha256"] == job["head_sha256"]
    assert any(label["code"] == "selected_activation_changed_after_job_start" for label in pinned["version_labels"])
    assert second["activation_id"] != first["activation_id"]


def test_preactivation_needs_no_pointer_and_keeps_all_numbers(adoption):
    original = candidate_payload(adoption)
    payload = selected._formal_payload(original, adoption.binding, audit=True)
    assert not adoption.pointer.exists()
    assert payload["schema"] == selected.REPORT_SCHEMA
    assert payload["research_only"] is False and payload["promotion"] is True
    assert payload["deployment_status"] == "preactivation_audit"
    for field in ("prediction", "metrics", "feature_values", "price_history", "source_manifest"):
        assert payload[field] == original[field]
    assert payload["target_session_date"] is None
    assert original["schema"] == selected.runtime.REPORT_SCHEMA


@pytest.mark.parametrize("audit", [False, True])
def test_formal_payload_native_path_matches_old_bytes_and_isolates_callers(adoption, monkeypatch, audit):
    original = candidate_payload(adoption)
    binding = adoption.binding
    expected = copy.deepcopy(original)
    candidate_sha = expected.pop("runtime_payload_sha256")
    expected.update(schema=selected.REPORT_SCHEMA, language="zh-TW", research_only=False, promotion=True,
        deployment_binding=copy.deepcopy(binding), deployment_status="preactivation_audit" if audit else "active",
        candidate_runtime_payload_sha256=candidate_sha, report_context_schema=selected.REPORT_CONTEXT_SCHEMA)
    expected["limitations"] = ["本報告為啟用前獨立驗收，不代表已啟用或可傳送。" if audit else
        "本模型已獲授權用於單股報告；採用不代表全面勝過基準，不改共用模型或前瞻帳本。"]
    expected["runtime_payload_sha256"] = hashlib.sha256(selected.runtime._canonical(expected)).hexdigest()
    expected_bytes = selected.runtime._canonical(expected)
    monkeypatch.setattr(selected.runtime, "_canonical", lambda *a: pytest.fail("native formal payload must not reclean"))
    monkeypatch.setattr(selected.copy, "deepcopy", lambda *a: pytest.fail("native formal payload must not deepcopy"))
    result = selected._formal_payload(original, binding, audit=audit)
    second = selected._formal_payload(original, binding, audit=audit)
    assert json.dumps(result, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), allow_nan=False).encode("utf-8") == expected_bytes
    assert_native_clone(expected, result)
    result["prediction"]["prob_up"] = 0.1
    result["deployment_binding"]["authorization"]["note"] = "caller mutation"
    assert original["prediction"]["prob_up"] == second["prediction"]["prob_up"] == 0.58
    assert binding["authorization"]["note"] == second["deployment_binding"]["authorization"]["note"] == adoption.note
    original["source_manifest"][0]["status"] = "caller mutation"
    assert second["source_manifest"][0]["status"] == "PARTIAL"


@pytest.mark.parametrize("audit", [False, True])
@pytest.mark.parametrize("notes", [None, [],
    ["保留原始限制。"],
    ["本報告為候選研究，未正式採用，不更新既有模型、指標或前瞻帳本。"],
    ["保留原始限制。", "本報告為候選研究，未正式採用，不更新既有模型、指標或前瞻帳本。",
        "本報告為候選研究，未正式採用，不更新既有模型、指標或前瞻帳本。",
        "本報告為候選研究，未正式採用，不更新既有模型、指標或前瞻帳本。 "]])
def test_formal_limitations_preserve_exact_values_and_input(notes, audit):
    before = copy.deepcopy(notes)
    old = "本報告為候選研究，未正式採用，不更新既有模型、指標或前瞻帳本。"
    replacement = ("本報告為啟用前獨立驗收，不代表已啟用或可傳送。" if audit else
        "本模型已獲授權用於單股報告；採用不代表全面勝過基準，不改共用模型或前瞻帳本。")
    expected = [replacement if note == old else note for note in (notes or [])]
    result = selected._formal_limitations(notes, audit=audit)
    assert result == expected
    assert result is not notes
    assert notes == before


@pytest.mark.parametrize("audit", [False, True])
def test_unsealed_formal_payload_preserves_final_digest_and_input(adoption, monkeypatch, audit):
    original = candidate_payload(adoption)
    before = selected.runtime._canonical(original)
    binding_before = selected.runtime._canonical(adoption.binding)
    sealed = selected._formal_payload(original, adoption.binding, audit=audit)
    monkeypatch.setattr(selected, "_digest", lambda *a: pytest.fail("unsealed payload must not hash"))
    unsealed = selected._formal_payload(original, adoption.binding, audit=audit, seal=False)
    assert "runtime_payload_sha256" not in unsealed
    assert unsealed == {key: value for key, value in sealed.items() if key != "runtime_payload_sha256"}
    assert unsealed["candidate_runtime_payload_sha256"] == original["runtime_payload_sha256"]
    for value in (sealed, unsealed):
        value["inference_horizons"] = [1, 63]
        value["inference_cache_dir"] = adoption.binding["cache_dir"]
        unsigned = {key: item for key, item in value.items() if key != "runtime_payload_sha256"}
        raw = json.dumps(unsigned, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode("utf-8")
        value["runtime_payload_sha256"] = hashlib.sha256(raw).hexdigest()
    assert unsealed == sealed
    unsealed["prediction"]["prob_up"] = 0.1
    unsealed["deployment_binding"]["authorization"]["note"] = "caller mutation"
    assert selected.runtime._canonical(original) == before
    assert selected.runtime._canonical(adoption.binding) == binding_before


def test_preactivation_report_cannot_pass_delivery_validator(adoption):
    payload = selected._formal_payload(candidate_payload(adoption), adoption.binding, audit=True)
    result = selected.validate_selected_report(payload, b"%PDF-1.4\n%%EOF\n", stock_id="2330", horizon=1)
    assert result["valid"] is False
    assert "preactivation_report_not_deliverable" in str(result["errors"])


def test_pdf_marker_is_not_a_real_pdf_validation(adoption, monkeypatch):
    import stock_candidate_report as report
    monkeypatch.setattr(report, "build_report_sections", lambda payload: [])
    payload = selected._formal_payload(candidate_payload(adoption), adoption.binding, audit=True)
    raw = b"%PDF-1.4\nmarker-only\n%%EOF\n"
    bundle = {"schema": report._BUNDLE_V1, "payload": payload, "payload_sha256": report._digest(payload),
        "sections": [], "sections_sha256": report._digest([]),
        "pdf": {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}}
    checked = selected.validate_selected_report(bundle, raw, stock_id="2330", horizon=1, require_active=False)
    assert checked["valid"] is False
    assert "PDF" in str(checked["errors"])


@pytest.fixture
def legacy_reader_plan(monkeypatch):
    # These comparison tests stub inference; real locator replay is covered separately.
    monkeypatch.setattr(selected.runtime, "read_plan_from_manifest", lambda manifest, cache, head:
        selected.runtime._seal_read_plan(selected.runtime._empty_read_plan(cache, head, legacy=True)))


def test_real_reproduction_rejects_changed_prediction(adoption, monkeypatch, legacy_reader_plan):
    import stock_candidate_report as report
    original = candidate_payload(adoption)
    payload = selected._formal_payload(original, adoption.binding, audit=True)
    payload["prediction"]["prob_up"] = 0.99
    payload["runtime_payload_sha256"] = selected._digest({key: value for key, value in payload.items()
        if key != "runtime_payload_sha256"})
    monkeypatch.setattr(report, "build_report_sections", lambda payload: [])
    monkeypatch.setattr(report, "_inspect_structure", lambda *a: {"pages": 1})
    monkeypatch.setattr(selected, "_inference", lambda *a, **k: [copy.deepcopy(original)])
    raw = b"%PDF-1.4\nfixture-isolated-structure\n%%EOF\n"
    bundle = {"schema": report._BUNDLE_V1, "payload": payload, "payload_sha256": report._digest(payload),
        "sections": [], "sections_sha256": report._digest([]),
        "pdf": {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}}
    checked = selected.validate_selected_report(bundle, raw, stock_id="2330", horizon=1, require_active=False)
    assert checked["valid"] is False
    assert "prediction_or_evidence_mismatch:prediction" in str(checked["errors"])


@pytest.mark.parametrize("scope,field", [
    ("payload", field) for field in ("stock", "asof", "target_session_date", "prediction", "model_binding",
        "feature_values", "analysis_context", "metrics", "feature_limitations", "limitations", "price_history",
        "price_volume_unit", "data_quality_assessment", "source_manifest", "report_context")
] + [
    ("snapshot_binding", field) for field in ("head_sha256", "snapshot_fingerprint", "descriptor",
        "identity_binding", "retention_binding", "capture_binding", "asof_by_market", "window_by_market")
])
def test_formal_validator_keeps_each_evidence_comparison(adoption, monkeypatch, legacy_reader_plan, scope, field):
    import stock_candidate_report as report
    original = candidate_payload(adoption)
    payload = selected._formal_payload(original, adoption.binding, audit=True)
    target = payload if scope == "payload" else payload[scope]
    if field == "head_sha256":
        target[field] = "0" * 64
    elif isinstance(target.get(field), dict):
        target[field]["tampered"] = True
    elif isinstance(target.get(field), list):
        target[field].append("tampered")
    else:
        target[field] = "tampered"
    if scope == "payload" and field == "asof":
        payload["report_context"]["asof"] = payload["asof"]
    payload["runtime_payload_sha256"] = selected._digest({key: item for key, item in payload.items()
        if key != "runtime_payload_sha256"})
    monkeypatch.setattr(report, "build_report_sections", lambda payload: [])
    monkeypatch.setattr(report, "_inspect_structure", lambda *a: {"pages": 1})
    calls = []

    def inference(*args, read_only, read_plan):
        assert read_only is True and read_plan["legacy"] is True
        calls.append(args)
        return [copy.deepcopy(original)]

    monkeypatch.setattr(selected, "_inference", inference)
    raw = b"%PDF-1.4\nfixture-isolated-structure\n%%EOF\n"
    bundle = {"schema": report._BUNDLE_V1, "payload": payload, "payload_sha256": report._digest(payload),
        "sections": [], "sections_sha256": report._digest([]),
        "pdf": {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}}
    result = selected.validate_selected_report(bundle, raw, stock_id="2330", horizon=1, require_active=False)
    assert result["valid"] is False and result["prediction_reproduced"] is False
    mismatch = "prediction_or_evidence_mismatch:" if scope == "payload" else "snapshot_reproduction_mismatch:"
    assert mismatch + field in str(result["errors"])
    assert len(calls) == 1


@pytest.mark.parametrize("audit", [False, True])
def test_validator_reproduces_every_call_without_mutating_input(adoption, monkeypatch, legacy_reader_plan, audit):
    import stock_candidate_report as report
    originals = [candidate_payload(adoption, horizon) for horizon in (1, 63)]
    originals_before = selected.runtime._canonical(originals)
    payload = selected._formal_payload(originals[0], adoption.binding, audit=audit)
    payload["inference_horizons"] = [1, 63]
    payload["runtime_payload_sha256"] = selected._digest({key: item for key, item in payload.items()
        if key != "runtime_payload_sha256"})
    raw = b"%PDF-1.4\nfixture-isolated-structure\n%%EOF\n"
    bundle = {"schema": report._BUNDLE_V1, "payload": payload, "payload_sha256": report._digest(payload),
        "sections": [], "sections_sha256": report._digest([]),
        "pdf": {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}}
    before = selected.runtime._canonical(bundle)
    calls = []
    clone_inputs, formal_digests = [], []
    detached_clone, digest = selected._detached_clone, selected._digest

    def clone(value):
        assert all(value is not original for original in originals), "reproduced evidence must not be cloned"
        clone_inputs.append(value)
        return detached_clone(value)

    def counted_digest(value):
        if value.get("schema") == selected.REPORT_SCHEMA:
            formal_digests.append(value)
        return digest(value)

    def inference(stock_query, binding, horizons, cache, head, *, read_only, read_plan):
        assert read_only is True and read_plan["legacy"] is True
        calls.append((stock_query, horizons, head))
        return originals

    monkeypatch.setattr(report, "build_report_sections", lambda payload: [])
    monkeypatch.setattr(report, "_inspect_structure", lambda *a: {"pages": 1})
    monkeypatch.setattr(selected, "_inference", inference)
    monkeypatch.setattr(selected, "_detached_clone", clone)
    monkeypatch.setattr(selected, "_digest", counted_digest)
    for _ in range(2):
        result = selected.validate_selected_report(bundle, raw, stock_id="2330", horizon=1, require_active=False)
        assert result["valid"] is True and result["prediction_reproduced"] is True
        assert result["activation_verified"] is False
    assert calls == [("2330", (1, 63), adoption.head_hash)] * 2
    assert len(clone_inputs) == 2 and all(value is payload for value in clone_inputs)
    assert len(formal_digests) == 2
    assert selected.runtime._canonical(bundle) == before
    assert selected.runtime._canonical(originals) == originals_before


@pytest.mark.parametrize("with_pdf_path", [False, True])
def test_validator_builds_sections_once_per_branch(adoption, monkeypatch, legacy_reader_plan, tmp_path, with_pdf_path):
    import stock_candidate_report as report
    original = candidate_payload(adoption)
    payload = selected._formal_payload(original, adoption.binding, audit=True)
    raw = b"%PDF-1.4\nfixture-isolated-structure\n%%EOF\n"
    bundle = {"schema": report._BUNDLE_V1, "payload": payload, "payload_sha256": report._digest(payload),
        "sections": [], "sections_sha256": report._digest([]),
        "pdf": {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}}
    section_calls, structure_calls = [], []

    def sections(value):
        section_calls.append(value)
        return []

    def structure(path, values):
        structure_calls.append((path, values))
        return {"pages": 1}

    monkeypatch.setattr(report, "build_report_sections", sections)
    monkeypatch.setattr(report, "_inspect_structure", structure)
    monkeypatch.setattr(report, "_load_fonts", lambda: SimpleNamespace(check=lambda values: None))
    monkeypatch.setattr(report, "_extract_if_available", lambda *a: {"status": "passed"})
    monkeypatch.setattr(selected, "_inference", lambda *a, **k: [original])
    pdf_path = None
    if with_pdf_path:
        pdf_path = tmp_path / "report.pdf"
        pdf_path.write_bytes(raw)
        pdf_path.with_suffix(".json").write_text(json.dumps(bundle, ensure_ascii=False), encoding="utf-8")
    result = selected.validate_selected_report(bundle, raw, stock_id="2330", horizon=1,
        pdf_path=pdf_path, require_active=False)
    assert result["valid"] is True, result["errors"]
    assert len(section_calls) == len(structure_calls) == 1
    if with_pdf_path:
        assert result["pdf_validation"]["scope"] == "language_font_sections_pdf_integrity_preflight"
        assert Path(structure_calls[0][0]) == pdf_path


def test_output_accepts_only_the_approved_new_report_roots(adoption, monkeypatch, tmp_path):
    report_paths = selected.report_paths
    root = tmp_path / "report"
    local = root / "個股分析"
    telegram = root / "Telegram個股"
    archived = telegram / "早期"
    monkeypatch.setattr(report_paths, "REPORT_OUTPUT_ROOTS", (local, telegram))
    monkeypatch.setattr(report_paths, "TELEGRAM_ARCHIVE_ROOT", archived)

    assert selected._output_root(local / "c0", audit=False) == local / "c0"
    assert selected._output_root(telegram / "tg-123" / "H1_stamp", audit=False) == telegram / "tg-123" / "H1_stamp"
    assert selected._output_root(adoption.root / "reports", audit=False) == adoption.root / "reports"
    with pytest.raises(ValueError, match="selected_output_outside_consumer_scope"):
        selected._output_root(root / "other", audit=False)
    with pytest.raises(ValueError, match="selected_output_outside_consumer_scope"):
        selected._output_root(local, audit=True)
    with pytest.raises(ValueError, match="single_report_output_in_read_only_archive"):
        selected._output_root(archived / "tg-123", audit=False)

    original_resolve = type(local).resolve
    redirected = local / "c0"

    def resolve(path, *args, **kwargs):
        if path == redirected:
            return telegram / "tg-other"
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(type(local), "resolve", resolve)
    with pytest.raises(ValueError, match="single_report_output_outside_approved_root"):
        selected._output_root(redirected, audit=False)


def test_output_boundaries_and_interactive_scan_policy(adoption):
    with pytest.raises(ValueError, match="output_outside_consumer_scope"):
        selected._output_root(adoption.root / "reports", audit=True)
    assert selected._output_root(adoption.root / "audit" / "preactivation", audit=True).is_relative_to(adoption.root)
    source = Path(selected.__file__).read_text(encoding="utf-8")
    assert "allow_full_scan=read_only" in source and "read_only=True" in source
    assert "load_active_c0_model(" not in source


@pytest.mark.parametrize("pinned", [False, True])
def test_selected_context_never_loads_old_model(adoption, monkeypatch, pinned):
    calls = []
    monkeypatch.setattr(selected.contract, "c0_policy_binding", lambda **k: {"consumer_id": "single"})
    monkeypatch.setattr(selected.contract, "load_active_c0_model", lambda *a, **k: pytest.fail("no old model"))
    monkeypatch.setattr(selected.contract, "load_c0_published_context", lambda *a, **k: calls.append((a, k)) or {})
    selected.load_selected_context(adoption.head_hash if pinned else None, adoption.binding)
    assert calls[0][1]["consumer_id"] == "single"
    assert calls[0][1]["runtime_binding"]["artifact_binding"]["sha256"] == adoption.model_hash
    assert calls[0][1].get("selected_single_build", False) is pinned
    assert (calls[0][0][0] is not None) is pinned


@pytest.mark.parametrize("cold", [False, True])
@pytest.mark.parametrize("borrowed", [False, True])
def test_non_training_stock_uses_projection_but_cold_effective_feature_blocks(adoption, monkeypatch, cold, borrowed):
    feature = Path(selected.__file__).with_name("stock_daily_feature_catalog.py")
    model = {"metadata": {"feature_metadata": {"effective_x": {"source_route": "finmind_per"}},
        "runtime_input_contract": {"horizons": [1], "feature_module_sha256": selected._file_sha(feature),
            "source_plan_by_horizon": {"1": [{"route_id": "finmind_per", "usage": "used"}]}}},
        "horizons": {"1": {"selected": {"direction": "expanded_linear"},
            "candidates": {"expanded_linear": {"transformer": {"effective_feature_order": ["effective_x"]}}}}}}
    monkeypatch.setattr(selected, "_load_model", lambda binding: (model, adoption.model))
    source_closes, context_loads = [], []
    sources = SimpleNamespace(close=lambda: source_closes.append(True))
    context = {
        "sources": sources,
        "current_identity": {"records": [{"stock_id": "2330", "stock_name": "台積電", "market": "TWSE"}]}}
    monkeypatch.setattr(selected, "load_selected_context", lambda *a: context_loads.append(a) or context)
    calls = []
    def inputs(stock_ids, **kwargs):
        calls.append((stock_ids, kwargs))
        return {"prepared": {}, "source_frames": {}, "source_manifest": [{"route_id": "finmind_per",
            "status": "projection_not_ready" if cold else "SUCCESS"}],
            "snapshot": {"head_sha256": adoption.head_hash, "version_labels": []}}
    monkeypatch.setattr(selected.runtime, "load_candidate_inputs", inputs)
    monkeypatch.setattr(selected.runtime, "_apply_frozen_schema", lambda *a: None)
    monkeypatch.setattr(selected.runtime, "_predict_payloads", lambda *a, **k: [candidate_payload(adoption)])
    monkeypatch.setitem(sys.modules, "stock_report_analysis", SimpleNamespace(build_report_context=lambda *a, **k:
        copy.deepcopy(candidate_payload(adoption)["report_context"])))
    options = {"verified_context": context} if borrowed else {}
    if cold:
        with pytest.raises(ValueError, match="required_feature_projection_not_ready:finmind_per"):
            selected._inference("2330", adoption.binding, (1,), adoption.root / "cache", adoption.head_hash, **options)
    else:
        assert selected._inference("2330", adoption.binding, (1,), adoption.root / "cache", adoption.head_hash, **options)
    assert calls[0][0] == ["2330"]
    assert calls[0][1]["allow_full_scan"] is False
    assert calls[0][1]["context"]["sources"] is sources
    assert len(context_loads) == (0 if borrowed else 1)
    assert source_closes == ([] if borrowed else [True])


@pytest.mark.parametrize("horizons", [(1,), (1, 63)])
@pytest.mark.parametrize("with_progress", [False, True])
def test_preactivation_generation_keeps_exact_output_protocol(adoption, monkeypatch, capsys, horizons, with_progress):
    originals = [candidate_payload(adoption, horizon) for horizon in horizons]
    for original in originals:
        original["storage_policy"] = selected.READ_ONLY_STORAGE_POLICY
        original["read_plan"] = selected.runtime._seal_read_plan(
            selected.runtime._empty_read_plan(adoption.binding["cache_dir"], adoption.head_hash))
        original["runtime_payload_sha256"] = selected._digest(
            {key: value for key, value in original.items() if key != "runtime_payload_sha256"})
    before = selected.runtime._canonical(originals)
    expected_payloads = [selected._formal_payload(value, adoption.binding, audit=True) for value in originals]
    for expected in expected_payloads:
        expected["inference_horizons"] = list(horizons)
        unsigned = {key: value for key, value in expected.items() if key != "runtime_payload_sha256"}
        expected["runtime_payload_sha256"] = hashlib.sha256(json.dumps(unsigned, ensure_ascii=False,
            sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    formal_digests, rendered, phases, validated = [], [], [], []
    expected_phases = ["data_check", "data_prepare", "model", "pdf"] if with_progress else []
    digest = selected._digest

    def counted_digest(value):
        if value.get("schema") == selected.REPORT_SCHEMA:
            formal_digests.append(value)
        return digest(value)

    def write(payload, output):
        assert phases == expected_phases
        index = len(rendered)
        assert payload == expected_payloads[index]
        assert len(formal_digests) == index + 1
        rendered.append(copy.deepcopy(payload))
        directory = output / ("selected_2330_H" + str(payload["horizon_sessions"])) / "unique"
        directory.mkdir(parents=True)
        stem = "selected_2330_H" + str(payload["horizon_sessions"])
        pdf, data = directory / (stem + ".pdf"), directory / (stem + ".json")
        pdf.write_bytes(b"%PDF-1.4\nfixture-dispatch-only\n%%EOF\n")
        data.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return {"pdf_path": str(pdf), "json_path": str(data)}
    monkeypatch.setitem(sys.modules, "stock_candidate_report", SimpleNamespace(_write_candidate_report=write,
        _parsed_evidence_operation=lambda *, paired: nullcontext()))
    def inference(*args, read_only, progress_callback=None):
        assert read_only is True
        assert (progress_callback is not None) is with_progress
        if progress_callback is not None:
            for phase in ("data_check", "data_prepare", "model"):
                progress_callback(phase)
        return originals

    monkeypatch.setattr(selected, "_inference", inference)
    monkeypatch.setattr(selected, "_digest", counted_digest)
    def validate(payload, *args, **kwargs):
        assert phases == expected_phases and "progress_callback" not in kwargs
        assert kwargs["expected_runtime_binding"]["report_context_schema"] == selected.REPORT_CONTEXT_SCHEMA
        assert payload["report_context_schema"] == selected.REPORT_CONTEXT_SCHEMA
        validated.append(payload["horizon_sessions"])
        return {"valid": True}

    monkeypatch.setattr(selected, "_validate_selected_report", validate)
    output = adoption.root / "audit" / "preactivation"
    payloads = selected.generate_selected_reports("2330", output_dir=output,
        horizons=horizons, activation_binding=adoption.binding, progress_callback=phases.append if with_progress else None)
    assert not adoption.pointer.exists()
    lines = capsys.readouterr().out.splitlines()
    assert lines == [line for payload in payloads
        for line in ("PDF：" + payload["output_pdf"], "JSON：" + payload["output_json"])]
    assert len(formal_digests) == len(rendered) == len(horizons)
    assert phases == expected_phases and tuple(validated) == horizons
    assert rendered == expected_payloads
    assert selected.runtime._canonical(originals) == before
    for payload in payloads:
        assert Path(payload["output_pdf"]).parent == Path(payload["output_json"]).parent
        assert output in Path(payload["output_pdf"]).parents


@pytest.mark.parametrize("tamper",
    [None, "head", "scope", "identity", "calendar", "axis", "policy", "prediction", "descriptor"])
def test_generation_shares_only_one_independent_rebuild_per_report(adoption, monkeypatch, tamper):
    import stock_candidate_report as report

    root = adoption.published.resolve()
    head_bytes = b'{"schema":"stock-data-publication-v2","value":1}'
    head = hashlib.sha256(head_bytes).hexdigest()
    head_path = root / "_manifests" / (head + ".json")
    head_path.write_bytes(head_bytes)
    pin = {"manifest_path": str(head_path), "manifest_sha256": head,
        "publication_schema": "stock-data-publication-v2"}
    source = {"source_id": "shared_market_data", "kind": "manifest_json", "root": str(root), "snapshot_id": head}
    descriptor = {"schema": "stock-data-published-inputs-v1", "snapshot_fingerprint": "e" * 64,
        "sources": [dict(source, **pin)],
        "pinned_sources": [dict(source, identity=pin, entries={"fixture": [{"delta": -0.0}]})]}
    descriptor["descriptor_sha256"] = report._digest(descriptor)
    model = {"schema": "frozen-fixture", "metadata": {"snapshot_binding": {"head_sha256": "a" * 64, "descriptor": {}}}}
    raw_model = report._json_bytes(model)
    model_sha = hashlib.sha256(raw_model).hexdigest()
    adoption.model.write_bytes(raw_model)
    adoption.model.with_suffix(".json.sha256").write_text(model_sha, encoding="utf-8")
    adoption.binding["model_sha256"] = model_sha

    def physical(directory, name):
        raw = b'{"value":1}'
        sha = hashlib.sha256(raw).hexdigest()
        path = root / directory / (name + "_" + sha + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        return {"root": str(root), "path": str(path), "ref": path.relative_to(root).as_posix(),
            "sha256": sha, "size": len(raw)}

    scope = {"root": str(root), "binding": physical("scope", "retention"), "capture_binding": physical("scope", "capture")}
    identity = {"identity": physical("_identity/current_ordinary", "identity"), "verified_sources": [
        {"raw": physical("_identity/raw", "raw"), "http_receipt": physical("_identity/receipts", "receipt")}],
        "head_sha256": head, "snapshot_fingerprint": "e" * 64}
    validator = Path(selected.contract.__file__).resolve().with_name("stock_daily_calendar.py").resolve()
    calendar = {"binding": {"verified_market_calendar": physical("_calendar/verified", "proof"),
        "physical_refs": [physical("_calendar", "axis")], "application_retention_scope": scope["binding"],
        "snapshot_fingerprint": "e" * 64}, "code_identity": {"calendar_validator_path": str(validator),
        "calendar_validator_sha256": hashlib.sha256(validator.read_bytes()).hexdigest(), "calendar_month_parser_sha256": None}}
    for proof in (identity, calendar["binding"]):
        proof["binding_sha256"] = hashlib.sha256(selected.contract._canonical(proof)).hexdigest()
    tamper_paths = {"head": head_path, "scope": Path(scope["binding"]["path"]),
        "identity": Path(identity["verified_sources"][0]["raw"]["path"]),
        "calendar": Path(calendar["binding"]["verified_market_calendar"]["path"]),
        "axis": Path(calendar["binding"]["physical_refs"][0]["path"])}
    policy = {"policy_sha256": "b" * 64}
    plan = selected.runtime._seal_read_plan(selected.runtime._empty_read_plan(adoption.binding["cache_dir"], head))
    originals = [candidate_payload(adoption, horizon) for horizon in (1, 63)]
    for value in originals:
        value["model_binding"].update(sha256=model_sha, schema=model["schema"])
        value["snapshot_binding"].update(head_sha256=head, snapshot_fingerprint="e" * 64,
            descriptor=copy.deepcopy(descriptor))
        value.update(storage_policy=selected.READ_ONLY_STORAGE_POLICY, read_plan=copy.deepcopy(plan))
        value["runtime_payload_sha256"] = selected._digest(
            {key: item for key, item in value.items() if key != "runtime_payload_sha256"})
    loads, snapshots, closed, reproduced, preflight, head_parses = [], [], [], [], [], []
    descriptor_canonicals = []
    identity_json = selected.contract._identity_json
    canonical = selected._canonical_compatible

    def count_descriptor_canonical(value):
        if type(value) is dict and value.get("schema") == descriptor["schema"]:
            descriptor_canonicals.append(value)
        return canonical(value)

    def parse(raw):
        if raw == head_bytes:
            head_parses.append(raw)
        return identity_json(raw)

    class Sources:
        def snapshot_descriptor(self):
            pytest.fail("resolver must consume this reader's already verified descriptor")

        def close(self):
            assert self not in closed
            closed.append(self)

    def load_context(pin, binding):
        assert pin == head and binding == adoption.binding
        reader = Sources()
        loads.append(reader)
        assert selected.runtime._selected_session_bucket("selected_manifest_headers") is not None
        snapshots.append(reader)
        return {"sources": reader, "application_scope": scope, "current_identity": {"binding": identity},
            "calendar_evidence": calendar, "policy_binding": dict(policy),
            "_selected_verified_descriptor": copy.deepcopy(descriptor)}

    def infer(*args, read_only, read_plan=None, verified_context=None):
        assert read_only is True
        result = copy.deepcopy(originals)
        if read_plan is None:
            assert not loads and verified_context is None
        else:
            assert read_plan == plan
            reader = verified_context["sources"]
            assert reader is loads[-1] and reader not in closed and reader not in reproduced
            assert report._borrow_selected_context(head, adoption.binding) is None
            reproduced.append(reader)
            if tamper == "prediction":
                result[0]["prediction"]["prob_up"] = 0.99
            elif tamper == "descriptor":
                node = result[0]["snapshot_binding"]["descriptor"]
                node["pinned_sources"][0]["entries"]["fixture"][0]["delta"] = 0.0
                assert node == descriptor  # Same claimed digest and ordinary Python equality.
        return result

    def inspect(path, sections):
        preflight.append(path)
        if len(preflight) == 2 and tamper is not None:
            if tamper == "policy":
                policy["policy_sha256"] = "c" * 64
            elif tamper in tamper_paths:
                target = tamper_paths[tamper]
                stamp = target.stat()
                target.write_bytes(target.read_bytes().replace(b'"value":1', b'"value":2'))
                os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        return {"pages": 1}

    monkeypatch.setattr(report, "_PUBLISHED_ROOT", root)
    monkeypatch.setattr(report, "_converter", lambda: lambda text: text)
    monkeypatch.setattr(report, "_check_output_path", lambda *a: None)
    monkeypatch.setattr(report, "attach_report_comparison", lambda *a: None)
    monkeypatch.setattr(report, "_load_fonts", lambda: SimpleNamespace(check=lambda texts: None))
    monkeypatch.setattr(report, "_render_pdf", lambda path, *a: path.write_bytes(b"%PDF-1.4\nfixture\n%%EOF\n"))
    monkeypatch.setattr(report, "_inspect_structure", inspect)
    monkeypatch.setattr(report, "_extract_if_available", lambda *a: {"status": "fixture"})
    monkeypatch.setattr(selected.contract, "c0_policy_binding", lambda **kw: dict(policy))
    monkeypatch.setattr(selected.contract, "_identity_json", parse)
    monkeypatch.setattr(selected, "load_selected_context", load_context)
    monkeypatch.setattr(selected, "_inference", infer)
    monkeypatch.setattr(selected, "_canonical_compatible", count_descriptor_canonical)
    options = {"output_dir": adoption.root / "audit" / "pair", "activation_binding": adoption.binding,
        "pinned_head_sha256": head}
    if tamper is None:
        reports = selected.generate_selected_reports("2330", **options)
        assert [value["horizon_sessions"] for value in reports] == [1, 63]
        assert all(value["verification"]["prediction_reproduced"] for value in reports)
        overlay_fields = {"overlay_verification", "prediction_reproduction_scope", "external_model_rerun"}
        assert all(overlay_fields.isdisjoint(value["verification"]) for value in reports)
        assert loads == snapshots == closed == reproduced and len(loads) == 2 and loads[0] is not loads[1]
        assert len(preflight) == 4
        assert len(head_parses) == 1
        assert selected.runtime._selected_session_bucket("selected_manifest_headers") is None

        def validate(value):
            path = Path(value["output_pdf"])
            return selected.validate_selected_report(value, path.read_bytes(), stock_id="2330",
                horizon=value["horizon_sessions"], pdf_path=path, require_active=False)

        with selected.runtime.selected_read_session():
            assert [validate(value) for value in reports] == [value["verification"] for value in reports]
            assert len(head_parses) == 2
            assert loads == snapshots == closed == reproduced and len({id(reader) for reader in loads}) == 4
            stamp = head_path.stat()
            head_path.write_bytes(head_bytes.replace(b'"value":1', b'"value":2'))
            os.utime(head_path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            assert validate(reports[-1])["valid"] is False
            assert len(reproduced) == 4 and len(head_parses) == 2
        assert not descriptor_canonicals
    else:
        with pytest.raises(selected.SelectedDeploymentError, match="selected_generated_report_validation_failed") as error:
            selected.generate_selected_reports("2330", **options)
        assert len(preflight) == 2 and loads == snapshots == closed and len(loads) == 1
        assert len(reproduced) == (1 if tamper in {"prediction", "descriptor"} else 0)
        if tamper in {"scope", "identity", "calendar", "axis"}:
            assert "current_identity_content_digest_or_size_mismatch" in str(error.value)
        if tamper == "prediction":
            assert "selected_prediction_or_evidence_mismatch:prediction" in str(error.value)
        if tamper == "descriptor":
            assert "selected_snapshot_reproduction_mismatch:descriptor" in str(error.value)
            assert len(descriptor_canonicals) == 2
    assert report._PARSED_EVIDENCE.get() is report._SELECTED_CONTEXTS.get() is None
    assert selected.runtime._selected_session_bucket("selected_manifest_headers") is None


@pytest.mark.parametrize("change", ["missing", "schema", "stock_id", "asof", "sources", "statuses", "nonfinite"])
def test_new_formal_payload_requires_bound_json_report_context(adoption, change):
    original = candidate_payload(adoption)
    context = original["report_context"]
    if change == "missing":
        original.pop("report_context")
    elif change in {"sources", "statuses"}:
        context.pop(change)
    elif change == "nonfinite":
        context["unexpected"] = float("nan")
    else:
        context[change] = "wrong"
    with pytest.raises(selected.SelectedDeploymentError, match="selected_report_context"):
        selected._formal_payload(original, adoption.binding, audit=True)


@pytest.mark.parametrize("removed", [("report_context",), ("report_context_schema",),
    ("report_context", "report_context_schema")])
def test_current_job_cannot_downgrade_to_context_free_legacy(adoption, removed):
    payload = selected._formal_payload(candidate_payload(adoption), adoption.binding, audit=True)
    for key in removed:
        payload.pop(key)
    payload["runtime_payload_sha256"] = selected._digest(
        {key: value for key, value in payload.items() if key != "runtime_payload_sha256"})
    job = {"deployment_binding": adoption.binding, "report_context_schema": selected.REPORT_CONTEXT_SCHEMA}
    checked = selected.validate_selected_report(payload, b"%PDF-1.4\n%%EOF\n", stock_id="2330", horizon=1,
        expected_runtime_binding=job, require_active=False)
    assert checked["valid"] is False
    assert "selected_report_context" in str(checked["errors"])


@pytest.mark.parametrize("version", [None, "single-stock-report-context-v99"])
def test_unknown_job_context_policy_is_not_legacy(adoption, version):
    payload = selected._formal_payload(candidate_payload(adoption), adoption.binding, audit=True)
    checked = selected.validate_selected_report(payload, b"%PDF-1.4\n%%EOF\n", stock_id="2330", horizon=1,
        expected_runtime_binding={"deployment_binding": adoption.binding, "report_context_schema": version},
        require_active=False)
    assert checked["valid"] is False
    assert "selected_job_report_context_schema_invalid" in str(checked["errors"])


def test_unmarked_legacy_report_still_reproduces_existing_evidence(adoption, monkeypatch, legacy_reader_plan):
    import stock_candidate_report as report
    original = candidate_payload(adoption)
    payload = selected._formal_payload(original, adoption.binding, audit=True)
    payload.pop("report_context")
    payload.pop("report_context_schema")
    payload["runtime_payload_sha256"] = selected._digest(
        {key: value for key, value in payload.items() if key != "runtime_payload_sha256"})
    raw = b"%PDF-1.4\nfixture-legacy-comparison\n%%EOF\n"
    bundle = {"schema": report._BUNDLE_V1, "payload": payload, "payload_sha256": report._digest(payload),
        "sections": [], "sections_sha256": report._digest([]),
        "pdf": {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}}
    monkeypatch.setattr(report, "build_report_sections", lambda payload: [])
    monkeypatch.setattr(report, "_inspect_structure", lambda *a: {"pages": 1})
    calls = []
    monkeypatch.setattr(selected, "_inference", lambda *a, **k: calls.append((a, k)) or [original])
    result = selected.validate_selected_report(bundle, raw, stock_id="2330", horizon=1, require_active=False)
    assert result["valid"] is True, result["errors"]
    assert result["prediction_reproduced"] is True and len(calls) == 1


def test_overlay_job_pins_only_relevant_local_source_evidence(monkeypatch):
    controls = {
        ("1", "predictions/latest.json"): {"snapshot": "predictions/h1.parquet",
            "snapshot_csv": "predictions/h1.csv"},
        ("63", "predictions/latest.json"): {"header": "predictions/h63.json"},
        ("63", "predictions/h63.json"): {"parquet_file": "h63.parquet"},
        ("63", "models/current.json"): {"model_sha256": "a" * 64},
    }
    reads = []
    monkeypatch.setattr(selected, "selected_overlay_root", lambda horizon: Path(str(horizon)))

    def state(root, relative, *, read_json=False):
        reads.append((root.name, relative, read_json))
        return ["present", relative], controls.get((root.name, relative), {}) if read_json else {}

    monkeypatch.setattr(selected, "_overlay_file_state", state)
    job = selected.pin_selected_overlay_sources(h1_source="auto", h63_source="xs")
    assert set(job["horizons"]["1"]["files"]) == {
        "predictions/latest.json", "predictions/h1.parquet", "predictions/h1.csv"}
    assert set(job["horizons"]["63"]["files"]) == {
        "predictions/latest.json", "predictions/h63.json", "predictions/h63.parquet",
        "models/current.json", "models/artifacts/" + "a" * 64 + ".json", "state/summary.json",
        "config/display.json"}
    assert len(reads) == len(set(reads)) == 10
    selected.verify_selected_job_overlays({selected.OVERLAY_SOURCES_KEY: job}, horizon=63)
    for horizon, relative in ((1, "predictions/h1.parquet"), (1, "predictions/h1.csv"),
            (63, "predictions/h63.json"), (63, "predictions/h63.parquet"),
            (63, "models/artifacts/" + "a" * 64 + ".json")):
        reduced = copy.deepcopy(job)
        del reduced["horizons"][str(horizon)]["files"][relative]
        with pytest.raises(selected.SelectedDeploymentError, match=f"selected_overlay_source_changed:H{horizon}:"):
            selected.verify_selected_job_overlays({selected.OVERLAY_SOURCES_KEY: reduced}, horizon=horizon)
    reads.clear()
    selected.pin_selected_overlay_sources(h1_source="c0", h63_source="off")
    assert reads == [("63", "config/display.json", True)]
    reads.clear()
    controls[("1", "predictions/latest.json")]["snapshot"] = "../other-source.parquet"
    with pytest.raises(selected.SelectedDeploymentError, match="selected_overlay_source_reference_outside_scope"):
        selected.pin_selected_overlay_sources(h1_source="auto")
    assert reads == [("1", "predictions/latest.json", True)]


@pytest.mark.parametrize("relative", ["predictions/latest.json", "predictions/h1.parquet"])
def test_overlay_source_hash_detects_same_size_content_change_without_identity_change(monkeypatch, tmp_path, relative):
    from io import BytesIO

    pointer = "predictions/latest.json"
    snapshot = "predictions/h1.parquet"
    originals = {pointer: b'{"snapshot":"predictions/h1.parquet","run_id":"old"}', snapshot: b"old"}
    contents = originals.copy()
    reads = []

    class SourceHandle(BytesIO):
        def __init__(self, path):
            super().__init__(contents[path])
            self.path = path

        def read(self, size=-1):
            reads.append((self.path, size))
            return super().read(size)

    def open_source(path, mode):
        assert mode == "rb"
        return SourceHandle(path.relative_to(tmp_path).as_posix())

    monkeypatch.setattr(selected, "selected_overlay_root", lambda horizon: tmp_path)
    monkeypatch.setattr(Path, "open", open_source)
    monkeypatch.setattr(selected, "_handle_identity", lambda handle: ("unchanged metadata",))
    monkeypatch.setattr(selected, "_file_sha", lambda path: pytest.fail("overlay must not use the global SHA cache"))
    sources = selected.pin_selected_overlay_sources(h1_source="auto")
    files = sources["horizons"]["1"]["files"]
    assert files[relative][1] == hashlib.sha256(originals[relative]).hexdigest()
    assert reads.count((pointer, -1)) == 1
    assert any(path == snapshot and size > 0 for path, size in reads)
    contents[relative] = originals[relative].replace(b"old", b"new")
    assert len(contents[relative]) == len(originals[relative])
    with pytest.raises(selected.SelectedDeploymentError, match="selected_overlay_source_changed:H1:" + relative):
        selected.verify_selected_job_overlays({selected.OVERLAY_SOURCES_KEY: sources}, horizon=1)


@pytest.mark.parametrize("failure", [None, "pin", "encode"])
def test_bind_selected_job_transfers_lease_only_after_success(monkeypatch, failure):
    releases = []
    env = {selected.BINDING_ENV: "old env", "ordinary": "unchanged"}
    job = selected._HeadLeaseBinding({"schema": "single-stock-selected-runtime-binding-v1",
        "head_sha256": "a" * 64}, SimpleNamespace(close=lambda: releases.append(True)))
    capture = selected.pin_selected_overlay_sources

    def pin(**modes):
        if failure == "pin":
            raise selected.SelectedDeploymentError("pin work failed")
        return capture(**modes)

    monkeypatch.setattr(selected, "pin_selected_overlay_sources", pin)
    if failure == "encode":
        def encode(value):
            raise ValueError("encode work failed")
        monkeypatch.setattr(selected.runtime, "_canonical", encode)
    if failure is not None:
        with pytest.raises(ValueError, match="work failed"):
            selected.bind_selected_job_overlays(env, job, h1_source="c0")
        assert job._source_finalizer.alive and not releases
        selected.close_source_lease(job)
    else:
        new_env, new_job = selected.bind_selected_job_overlays(env, job, h1_source="c0")
        assert json.loads(new_env[selected.BINDING_ENV]) == new_job
        assert new_env["ordinary"] == "unchanged" and new_job["head_sha256"] == job["head_sha256"]
        assert new_job._source_finalizer.alive and not job._source_finalizer.alive
        selected.close_source_lease(job)
        assert not releases
        selected.close_source_lease(new_job)
        selected.close_source_lease(new_job)
    assert env[selected.BINDING_ENV] == "old env" and selected.OVERLAY_SOURCES_KEY not in job
    assert releases == [True]


@pytest.fixture
def selected_overlay_case(adoption, monkeypatch, legacy_reader_plan):
    raw = b"%PDF-1.4\nfixture-overlay-reproduction\n%%EOF\n"
    pdf_path = adoption.source.resolve(strict=True)
    stable_file_bytes = selected.contract._stable_file_bytes
    checks, inferences = [], []
    source_versions = {}
    monkeypatch.setattr(selected, "_OVERLAY_ROOTS", {
        "1": adoption.root / "h1", "63": adoption.root / "h63"})

    def pdf_only_bytes(path):
        return raw if Path(path) == pdf_path else stable_file_bytes(path)

    def source_state(root, relative, *, read_json=False):
        state = source_versions.get((root.name, relative), ["missing"])
        return state, {}

    def pin(horizon, mode):
        return selected.pin_selected_overlay_sources(**{f"h{horizon}_source": mode})

    def bundle_for(payload):
        unsigned = {key: item for key, item in payload.items() if key != "runtime_payload_sha256"}
        payload["runtime_payload_sha256"] = selected._digest(unsigned)
        return {"payload": copy.deepcopy(payload)}

    def structural(value, path):
        checks.append((value["horizon_sessions"], path))
        return {"valid": True, "pages": 1}

    def validate(payload, sources):
        bundle = bundle_for(payload)
        monkeypatch.setattr(selected, "_json", lambda path: (bundle, "fixture"))
        job = {"schema": "single-stock-selected-runtime-binding-v1", "deployment_binding": adoption.binding,
            "head_sha256": adoption.head_hash}
        if sources is not None:
            job[selected.OVERLAY_SOURCES_KEY] = sources
        return selected.validate_selected_report(bundle, raw, stock_id="2330", horizon=payload["horizon_sessions"],
            expected_runtime_binding=job, pdf_path=pdf_path, require_active=True)

    def prepare(horizon):
        original = candidate_payload(adoption, horizon)
        original["target_session_date"] = "2026-10-19" if horizon == 1 else None
        monkeypatch.setattr(selected, "_inference", lambda *a, **k: inferences.append(a) or [original])
        return original, selected._formal_payload(original, adoption.binding)

    report = SimpleNamespace(_parsed_evidence_operation=lambda **kwargs: nullcontext(),
        validate_candidate_report=structural)
    monkeypatch.setitem(sys.modules, "stock_candidate_report", report)
    monkeypatch.setattr(selected.contract, "_stable_file_bytes", pdf_only_bytes)
    monkeypatch.setattr(selected, "_overlay_file_state", source_state)
    monkeypatch.setattr(selected, "_validate_receipt", lambda binding: None)
    return SimpleNamespace(pin=pin, prepare=prepare, validate=validate, versions=source_versions,
        report=report, raw=raw, checks=checks, inferences=inferences)


@pytest.mark.parametrize("horizon,mode,status,outcome", [
    (1, "preopen", "used", "snapshot_reproduced"),
    (1, "auto", "fallback", "fallback_reproduced"),
    (63, "xs", "used", "snapshot_reproduced"),
    (63, "auto", "fallback", "fallback_reproduced"),
    (63, "off", "disabled", "disabled_reproduced"),
])
def test_independent_overlay_compares_full_block_and_uses_only_job_inputs(
        selected_overlay_case, monkeypatch, horizon, mode, status, outcome):
    case = selected_overlay_case
    original, payload = case.prepare(horizon)
    field = "preopen_h1" if horizon == 1 else "h63_xs"
    module = "single_stock_preopen" if horizon == 1 else "single_stock_h63_xs"
    mode_field = f"h{horizon}_source_mode"
    root = selected.selected_overlay_root(horizon)
    block = {"status": status, mode_field: mode, "root": str(root), "notice": "original",
        "identity": {"row_sha256": "original-digest"}, "disclosure_rows": [["name", "original"]]}
    if status == "used":
        block["row"] = {"p_up" if horizon == 1 else "p": 0.55, "rank": 3}
    calls = []

    def rebuild(stock, asof, **kwargs):
        assert stock == original["stock"] and asof == original["asof"]
        assert kwargs.pop("root") == root and kwargs.pop("source") == mode
        assert kwargs == ({"base_label": "pinned selected", "consumer": "single_selected",
            "base_target_date": original["target_session_date"]} if horizon == 1 else {})
        calls.append(horizon)
        return copy.deepcopy(block)

    monkeypatch.setitem(sys.modules, module, SimpleNamespace(SELECTED_BASE_LABEL="pinned selected",
        **{f"build_h{horizon}_block": rebuild}))
    sources = case.pin(horizon, mode)
    payload[field] = copy.deepcopy(block)
    result = case.validate(payload, sources)
    assert result["valid"] is True and result["activation_verified"] is True
    assert result["prediction_reproduction_scope"] == "selected_base_model"
    assert result["overlay_verification"] == {"status": outcome, "mode": mode, "field": field}
    assert result["external_model_rerun"] is False
    for key, value in (("root", "untrusted-path"), (mode_field, "legacy"), ("notice", "forged"),
                       ("disclosure_rows", [["name", "forged"]]), ("identity", {"row_sha256": "forged"}),
                       ("extra", True), ("row", {"p": 0.95, "rank": 1})):
        payload[field] = {**copy.deepcopy(block), key: value}
        result = case.validate(payload, sources)
        assert result["valid"] is False
        assert result["prediction_reproduced"] is True
        assert result["overlay_verification"]["status"] == "failed"
        assert "selected_overlay_reproduction_mismatch:" + field in str(result["errors"])
    assert len(calls) == len(case.checks) == len(case.inferences) == 8


@pytest.mark.parametrize("horizon,mode", [(1, "c0"), (63, "legacy")])
def test_explicit_no_overlay_is_not_a_legacy_downgrade(selected_overlay_case, horizon, mode):
    case = selected_overlay_case
    _, payload = case.prepare(horizon)
    sources = case.pin(horizon, mode)
    result = case.validate(payload, sources)
    assert result["valid"] is True
    assert result["overlay_verification"] == {"status": "not_requested", "mode": mode}
    payload["preopen_h1" if horizon == 1 else "h63_xs"] = None
    result = case.validate(payload, sources)
    assert result["valid"] is False and "selected_overlay_required_or_unexpected" in str(result["errors"])
    assert len(case.inferences) == len(case.checks) == 1


@pytest.mark.parametrize("change,code", [
    ("missing", "selected_overlay_required_or_unexpected"),
    ("present_without_job", "selected_overlay_job_policy_required"),
    ("runtime_without_pin", "selected_overlay_job_policy_required"),
    ("wrong_horizon", "selected_overlay_wrong_horizon"),
    ("wrong_policy", "selected_overlay_job_policy_invalid"),
])
def test_required_overlay_cannot_be_removed_or_downgraded(selected_overlay_case, change, code):
    case = selected_overlay_case
    _, payload = case.prepare(1)
    sources = case.pin(1, "auto")
    if change == "present_without_job":
        sources = None
        payload["preopen_h1"] = {}
    elif change == "runtime_without_pin":
        sources = None
    elif change == "wrong_horizon":
        payload["h63_xs"] = {}
    elif change == "wrong_policy":
        sources["schema"] = "unknown"
    result = case.validate(payload, sources)
    assert result["valid"] is False and code in str(result["errors"])
    assert not case.inferences and not case.checks


@pytest.mark.parametrize("drift", ["before_build", "during_build", "fallback_changed"])
def test_overlay_source_drift_never_verifies_a_fallback(selected_overlay_case, monkeypatch, drift):
    case = selected_overlay_case
    _, payload = case.prepare(1)
    block = {"status": "fallback", "reason": "preopen_no_latest"}
    payload["preopen_h1"] = block.copy()
    sources = case.pin(1, "auto")
    changed = ("h1", "predictions/latest.json")
    calls = []

    def rebuild(*args, **kwargs):
        calls.append(True)
        if drift == "during_build":
            case.versions[changed] = ["present", 1]
        return {**block, "status": "used"} if drift == "fallback_changed" else block.copy()

    monkeypatch.setitem(sys.modules, "single_stock_preopen",
        SimpleNamespace(build_h1_block=rebuild, SELECTED_BASE_LABEL="selected"))
    if drift == "before_build":
        case.versions[changed] = ["present", 1]
    result = case.validate(payload, sources)
    code = "selected_overlay_reproduction_mismatch" if drift == "fallback_changed" else "selected_overlay_source_changed"
    assert result["valid"] is False and code in str(result["errors"])
    assert result["prediction_reproduced"] is True
    assert len(calls) == (0 if drift == "before_build" else 1)


@pytest.mark.parametrize("changed", ["predictions/latest.json", "models/current.json",
    "state/summary.json", "config/display.json"])
def test_cached_overlay_check_requires_pinned_current_sources_only(selected_overlay_case, changed):
    case = selected_overlay_case
    parent = {selected.OVERLAY_SOURCES_KEY:
        selected.pin_selected_overlay_sources(h1_source="c0", h63_source="auto")}
    with pytest.raises(selected.SelectedDeploymentError, match="selected_overlay_job_policy_required"):
        selected.verify_selected_job_overlays({}, horizon=63)
    selected.verify_selected_job_overlays(parent, horizon=63)
    case.versions["h63", changed] = ["present", 1]
    selected.verify_selected_job_overlays(parent, horizon=1)
    with pytest.raises(selected.SelectedDeploymentError, match="selected_overlay_source_changed:H63:" + changed):
        selected.verify_selected_job_overlays(parent, horizon=63)
    assert not case.inferences and not case.checks


@pytest.mark.parametrize("child,code", [
    ("matching_subset", None),
    ("whole_parent", "selected_overlay_child_horizon_subset_mismatch"),
    ("mode_changed", "selected_overlay_explicit_policy_differs_from_job"),
    ("source_changed", "selected_overlay_explicit_policy_differs_from_job"),
    ("missing", "selected_overlay_job_policy_required"),
])
def test_cli_repin_compares_only_the_child_horizons(adoption, selected_overlay_case, monkeypatch, child, code):
    case = selected_overlay_case
    parent_sources = selected.pin_selected_overlay_sources(h1_source="auto", h63_source="legacy")
    job = {"schema": "single-stock-selected-runtime-binding-v1", "deployment_binding": adoption.binding,
        "head_sha256": adoption.head_hash, selected.OVERLAY_SOURCES_KEY: parent_sources}
    source = case.pin(1, "auto")
    if child == "whole_parent":
        source = parent_sources
    elif child == "mode_changed":
        source = case.pin(1, "preopen")
    elif child == "source_changed":
        case.versions["h1", "predictions/latest.json"] = ["present", 1]
        source = case.pin(1, "auto")
    elif child == "missing":
        source = None
    monkeypatch.setattr(selected, "_inference", lambda *a, **k: pytest.fail("repin check must run before inference"))
    options = {"output_dir": adoption.root / "audit", "horizons": (1,), "activation_binding": job,
        "overlay_sources": source}
    if code is not None:
        with pytest.raises(selected.SelectedDeploymentError, match=code):
            selected.generate_selected_reports("2330", **options)
    else:
        monkeypatch.setattr(selected, "_inference", lambda *a, **k: case.inferences.append(a) or [])
        assert selected.generate_selected_reports("2330", **options) == []
        assert len(case.inferences) == 1


@pytest.mark.parametrize("attached", [True, False])
def test_generation_checks_required_overlay_before_emitting_paths(
        adoption, selected_overlay_case, monkeypatch, capsys, attached):
    case = selected_overlay_case
    original, _ = case.prepare(1)
    original["storage_policy"] = selected.READ_ONLY_STORAGE_POLICY
    original["read_plan"] = selected.runtime._seal_read_plan(
        selected.runtime._empty_read_plan(adoption.binding["cache_dir"], adoption.head_hash))
    block = {"status": "fallback", "reason": "preopen_no_latest"}
    sources = case.pin(1, "auto")
    calls = []
    stored = {}
    monkeypatch.setattr(selected, "_output_root", lambda output, audit: adoption.root.parent.parent)
    monkeypatch.setattr(selected, "_json", lambda path: (stored, "fixture"))
    monkeypatch.setitem(sys.modules, "single_stock_preopen", SimpleNamespace(
        build_h1_block=lambda *a, **k: calls.append(True) or block.copy(), SELECTED_BASE_LABEL="selected"))

    def writer(payload, output):
        assert selected.OVERLAY_SOURCES_KEY not in payload
        if attached:
            payload["preopen_h1"] = block.copy()
        payload["runtime_payload_sha256"] = selected._digest(
            {key: item for key, item in payload.items() if key != "runtime_payload_sha256"})
        stored["payload"] = copy.deepcopy(payload)
        return {"pdf_path": str(adoption.source), "json_path": str(adoption.acceptance)}

    case.report._write_candidate_report = writer
    options = {"output_dir": adoption.root / "audit", "horizons": (1,),
        "activation_binding": adoption.binding, "overlay_sources": sources}
    if attached:
        [result] = selected.generate_selected_reports("2330", **options)
        assert result["verification"]["valid"] is True
        assert selected.OVERLAY_SOURCES_KEY not in result
        assert "verification" not in stored["payload"] and "overlay_verification" not in stored["payload"]
        assert result["verification"]["prediction_reproduction_scope"] == "selected_base_model"
        assert result["verification"]["overlay_verification"] == {
            "status": "fallback_reproduced", "mode": "auto", "field": "preopen_h1"}
        assert result["verification"]["external_model_rerun"] is False
        assert len(calls) == 1 and len(case.inferences) == 2
        assert "PDF" in capsys.readouterr().out
    else:
        with pytest.raises(selected.SelectedDeploymentError, match="selected_overlay_required_or_unexpected"):
            selected.generate_selected_reports("2330", **options)
        assert not calls and len(case.inferences) == 1
        assert not capsys.readouterr().out


@pytest.mark.parametrize("outcome,error", [
    ("success", None),
    ("overlay_drift", "selected_generated_report_validation_failed:.*selected_overlay_source_changed"),
    ("existing_destination", "selected_publish_destination_exists"),
    ("final_bytes_changed", "selected_publish_bundle_bytes_changed"),
])
def test_active_overlay_bundle_publishes_only_after_validation(
        adoption, selected_overlay_case, monkeypatch, capsys, tmp_path, outcome, error):
    case = selected_overlay_case
    original, _ = case.prepare(1)
    original["storage_policy"] = selected.READ_ONLY_STORAGE_POLICY
    original["read_plan"] = selected.runtime._seal_read_plan(
        selected.runtime._empty_read_plan(adoption.binding["cache_dir"], adoption.head_hash))
    binding = dict(adoption.binding, activation_receipt={"fixture": True})
    sources = case.pin(1, "auto")
    block = {"status": "fallback", "reason": "preopen_no_latest"}
    rebuilds, written = [], {}
    monkeypatch.setitem(sys.modules, "single_stock_preopen", SimpleNamespace(
        build_h1_block=lambda *a, **k: rebuilds.append(True) or block.copy(), SELECTED_BASE_LABEL="selected"))

    with selected.tempfile.TemporaryDirectory(prefix="p", dir=tmp_path) as temporary:
        root = Path(temporary).resolve(strict=True)
        monkeypatch.setattr(selected, "SINGLE_ROOT", root)
        output = root / "reports"
        stem = "single_stock_2330_H1"
        bundle_name = stem + "_" + selected.uuid.uuid4().hex
        published = output / bundle_name
        previous = published if outcome == "existing_destination" else output / (stem + "_" + "0" * 32)
        previous.mkdir(parents=True)
        old = {previous / (stem + ".pdf"): b"existing PDF", previous / (stem + ".json"): b"existing JSON"}
        for path, raw in old.items():
            path.write_bytes(raw)

        def writer(payload, work):
            assert payload["deployment_status"] == "active"
            assert work.parent == output and work != output
            assert set(output.iterdir()) == {work, previous}
            bundle = work / bundle_name
            bundle.mkdir()
            pdf, data = bundle / (stem + ".pdf"), bundle / (stem + ".json")
            payload["preopen_h1"] = block.copy()
            payload["runtime_payload_sha256"] = selected._digest(
                {key: value for key, value in payload.items() if key != "runtime_payload_sha256"})
            sidecar = json.dumps({"payload": payload}, ensure_ascii=False).encode("utf-8")
            written.update({pdf.name: case.raw, data.name: sidecar})
            for path in (pdf, data):
                path.write_bytes(written[path.name])
            if outcome == "overlay_drift":
                case.versions["h1", "predictions/latest.json"] = ["present", 1]
            return {"valid": True, "html_path": None, "bundle_dir": str(bundle),
                "pdf_path": str(pdf), "json_path": str(data),
                "pdf": {"sha256": hashlib.sha256(case.raw).hexdigest(), "size": len(case.raw)},
                "json": {"sha256": hashlib.sha256(sidecar).hexdigest(), "size": len(sidecar)}}

        case.report._write_candidate_report = writer
        if outcome == "final_bytes_changed":
            stable_file_bytes = selected.contract._stable_file_bytes

            def changed_final_json(path):
                raw = stable_file_bytes(path)
                return raw + b" " if Path(path) == published / (stem + ".json") else raw

            monkeypatch.setattr(selected.contract, "_stable_file_bytes", changed_final_json)
        options = {"output_dir": output, "horizons": (1,), "activation_binding": binding,
            "overlay_sources": sources}
        if error is not None:
            with pytest.raises(selected.SelectedDeploymentError, match=error):
                selected.generate_selected_reports("2330", **options)
            assert set(output.iterdir()) == {previous}
            assert not capsys.readouterr().out
        else:
            [result] = selected.generate_selected_reports("2330", **options)
            assert set(output.iterdir()) == {previous, published}
            assert set(published.iterdir()) == {published / name for name in written}
            assert all((published / name).read_bytes() == raw for name, raw in written.items())
            assert Path(result["output_pdf"]) == published / (stem + ".pdf")
            assert Path(result["output_json"]) == published / (stem + ".json")
            assert result["verification"]["overlay_verification"] == {
                "status": "fallback_reproduced", "mode": "auto", "field": "preopen_h1"}
            assert capsys.readouterr().out.splitlines() == [
                "PDF：" + result["output_pdf"], "JSON：" + result["output_json"]]
        assert len(case.inferences) == 2
        assert len(rebuilds) == (0 if outcome == "overlay_drift" else 1)
        assert set(previous.iterdir()) == old.keys()
        assert all(path.read_bytes() == raw for path, raw in old.items())


@pytest.mark.parametrize("horizons,distinct_asof", [((1,), False), ((1, 63), False), ((1, 63), True)])
def test_inference_context_uses_all_memory_frames_once_per_stock_asof_without_io(
        adoption, monkeypatch, horizons, distinct_asof):
    feature_sha = "f" * 64
    model = {"metadata": {"snapshot_binding": {"head_sha256": adoption.head_hash},
        "runtime_input_contract": {"horizons": [1, 63], "feature_module_sha256": feature_sha,
            "source_plan_by_horizon": {"1": [], "63": []}}},
        "horizons": {"1": {"selected": {}}, "63": {"selected": {}}}}
    frames = {"finmind_per": [{"stock_id": "2330", "value": 12.0}],
        "context_only": [{"stock_id": "2330", "value": 7.0}]}
    manifest = [{"route_id": "finmind_per", "status": "PARTIAL"},
        {"route_id": "context_only", "status": "SUCCESS"}]
    prepared = {"frozen_features": list(range(38)), "comparison_values": list(range(42))}
    plan = selected.runtime._seal_read_plan(selected.runtime._empty_read_plan(
        adoption.binding["cache_dir"], adoption.head_hash))
    loaded = {"prepared": prepared, "source_frames": frames, "source_manifest": manifest,
        "snapshot": {"head_sha256": adoption.head_hash, "version_labels": []}, "read_plan": plan}
    payloads = [candidate_payload(adoption, horizon) for horizon in horizons]
    if distinct_asof:
        payloads[-1]["asof"] = "2026-10-15"
    before = copy.deepcopy((prepared, manifest, frames, payloads, model))
    events, builds, reads = [], [], []
    context = {"current_identity": {"records": [copy.deepcopy(payloads[0]["stock"])]},
        "sources": SimpleNamespace(close=lambda: events.append("close"))}

    def inputs(ids, **kwargs):
        assert ids == ["2330"] and kwargs["context"] is context
        assert kwargs["read_only"] is True and kwargs["persist_cache"] is False
        assert kwargs["allow_full_scan"] is True and kwargs["read_plan"] is plan
        reads.append(kwargs)
        return loaded

    def apply_frozen(actual_prepared, actual_model, actual_horizons, actual_plan):
        assert actual_prepared is prepared and actual_model is model
        assert actual_horizons == horizons and actual_plan == []
        events.append("features")

    def predict(actual_model, path, actual_inputs, actual_horizons, **kwargs):
        assert actual_model is model and actual_inputs is loaded and actual_horizons == horizons
        assert kwargs["expected_model_sha256"] == adoption.model_hash
        assert prepared == before[0] and manifest == before[1]
        events.append("prediction")
        return copy.deepcopy(payloads)

    def build(actual_frames, actual_manifest, *, stock, asof):
        assert actual_frames is frames and actual_manifest is manifest
        assert stock == payloads[0]["stock"] and events[-1] in {"prediction", "report_context"}
        builds.append((stock["stock_id"], asof, loaded["snapshot"]["head_sha256"]))
        events.append("report_context")
        return {"schema": selected.REPORT_CONTEXT_SCHEMA, "stock_id": stock["stock_id"], "asof": asof,
            "sources": copy.deepcopy(actual_manifest), "statuses": {"context_only": actual_frames["context_only"][0]["value"]}}

    def forbidden(*args, **kwargs):
        pytest.fail("report context must not perform filesystem or cache I/O")

    monkeypatch.setattr(selected, "_load_model", lambda binding: (model, adoption.model))
    monkeypatch.setattr(selected, "_file_sha", lambda path: feature_sha)
    monkeypatch.setattr(selected, "load_selected_context", forbidden)
    monkeypatch.setitem(sys.modules, "stock_daily_feature_catalog", SimpleNamespace(__file__="frozen-feature-fixture.py"))
    monkeypatch.setitem(sys.modules, "stock_report_analysis", SimpleNamespace(build_report_context=build))
    monkeypatch.setattr(selected.runtime, "load_candidate_inputs", inputs)
    monkeypatch.setattr(selected.runtime, "_apply_frozen_schema", apply_frozen)
    monkeypatch.setattr(selected.runtime, "_predict_payloads", predict)
    monkeypatch.setattr("builtins.open", forbidden)
    for name in ("open", "read_bytes", "read_text", "write_bytes", "write_text", "mkdir", "unlink"):
        monkeypatch.setattr(Path, name, forbidden)
    first = selected._inference("2330", adoption.binding, horizons, adoption.binding["cache_dir"], adoption.head_hash,
        read_only=True, read_plan=plan, verified_context=context)
    count = len(set(value["asof"] for value in payloads))
    assert len(builds) == count and len(reads) == 1 and "close" not in events
    for actual, original in zip(first, payloads):
        assert {key: value for key, value in actual.items()
            if key not in {"report_context", "storage_policy", "read_plan", "runtime_payload_sha256"}} == {
            key: value for key, value in original.items() if key not in {"report_context", "runtime_payload_sha256"}}
        assert actual["storage_policy"] == selected.READ_ONLY_STORAGE_POLICY and actual["read_plan"] == plan
        assert actual["runtime_payload_sha256"] == selected._digest(
            {key: value for key, value in actual.items() if key != "runtime_payload_sha256"})
        formal = selected._formal_payload(actual, adoption.binding, audit=True)
        assert formal["candidate_runtime_payload_sha256"] == actual["runtime_payload_sha256"]
        assert formal["runtime_payload_sha256"] == selected._digest(
            {key: value for key, value in formal.items() if key != "runtime_payload_sha256"})
    if len(first) == 2 and not distinct_asof:
        assert first[0]["report_context"] == first[1]["report_context"]
        assert first[0]["report_context"] is not first[1]["report_context"]
        first[0]["report_context"]["sources"].append({"caller": "mutation"})
        assert len(first[1]["report_context"]["sources"]) == len(manifest)
    assert (prepared, manifest, frames, payloads, model) == before
    loaded["snapshot"]["head_sha256"] = "a" * 64
    frames["context_only"][0]["value"] = 9.0
    second = selected._inference("2330", adoption.binding, horizons, adoption.binding["cache_dir"], "a" * 64,
        read_only=True, read_plan=plan, verified_context=context)
    assert len(builds) == 2 * count and len(reads) == 2
    assert builds[-1][2] == "a" * 64
    assert second[0]["report_context"]["statuses"]["context_only"] == 9.0
    assert first[0]["report_context"]["statuses"]["context_only"] == 7.0

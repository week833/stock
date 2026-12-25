"""Selected build isolation and native pin checks; run only in delegated QA."""
from __future__ import annotations

import contextlib
import copy
import datetime
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "single_stock_analysis" / "src"))
import stock_daily_contract as contract
import stock_data_sources as published


def _write_json(root, relative, value):
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(raw).hexdigest()
    relative = (Path(relative).parent / (digest + ".json")).as_posix()
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"ref": relative, "sha256": digest, "size": len(raw)}


@pytest.fixture
def case(tmp_path, monkeypatch):
    day = "2026-10-16"
    observed = "2026-10-17T00:00:00+00:00"
    url = "https://isin.twse.com.tw/isin/C_public.jsp?strMode=2"
    raw_ref = _write_json(tmp_path, "_identity/raw/authority.json", {"fixture": "official-source"})
    receipt = {"schema": "twstock-updater.current-ordinary-source-receipt.v1", "schema_version": 1,
        "market": "TWSE", "http_status": 200, "source_url": url, "observed_at": observed,
        "observed_date": day, "raw": raw_ref, "classification_schema": "tw-stock-current-ordinary-identity-v1"}
    receipt_ref = _write_json(tmp_path, "_identity/receipts/authority.json", receipt)
    record = {"stock_id": "2330", "market": "TWSE", "stock_name": "fixture",
        "board": "TWSE", "is_ordinary_share": True, "security_type": "ordinary_share",
        "current_ordinary_classification_verified": True, "source_security_section": "\u80a1\u7968",
        "source_cfi": "ESVUFR", "source_sha256": raw_ref["sha256"],
        "classification_effective_date": None, "historical_classification_verified": False}
    identity = {"schema": "tw-stock-current-ordinary-identity-v1", "schema_version": 1,
        "source_asof": day, "classification_verified_asof": day, "classification_observed_date": day,
        "classification_observed_at": observed, "classification_scope": "current_inference_only",
        "classification_effective_date": None, "historical_classification_verified": False,
        "historical_universe_verified": False, "record_count": 1, "records": [record],
        "known_excluded_records": [], "sources": [{"board": "TWSE", "source_url": url,
            "raw_ref": raw_ref, "raw_sha256": raw_ref["sha256"], "raw_size": raw_ref["size"],
            "http_receipt_ref": receipt_ref, "http_status": 200, "observed_at": observed, "source_asof": day}]}
    scope_ref = _write_json(tmp_path, "_scope/retention.json", {"fixture": "retention"})
    capture_ref = _write_json(tmp_path, "_scope/capture.json", {"fixture": "capture"})
    calendar_ref = _write_json(tmp_path, "_calendar/verified/calendar.json", {"fixture": "invalid-proof"})
    calendar_ref.update(schema="twstock-updater.verified-market-calendar.v2", schema_version=2)
    native_scope = contract._load_application_scope
    native_calendar = contract._published_calendar_axes_from_sources
    state = SimpleNamespace(root=tmp_path, day=day, identity=identity, raw_ref=raw_ref,
        receipt=receipt, receipt_ref=receipt_ref, scope_ref=scope_ref, calendar_ref=calendar_ref,
        native_scope=native_scope, native_calendar=native_calendar, calendar_hook=None, omit_head_ref=None)

    def publish():
        reference = _write_json(tmp_path, "_identity/current_ordinary/identity.json", state.identity)
        reference.update(schema=state.identity["schema"], historical=False, effective_date=None,
            source_asof=day, verified_asof=day, observed_date=day)
        state.identity_ref = reference
        metadata = {"application_retention_scope": scope_ref, "application_capture_scope": capture_ref,
            "current_ordinary_identity": reference, "verified_market_calendar": calendar_ref,
            "actual_max_date": day}
        document = {"schema": "stock-data-publication-v1", "producer_id": "fixture",
            "run_id": "selected-context-fixture", "published_at": observed,
            "metadata": {key: value for key, value in metadata.items() if key != state.omit_head_ref},
            "datasets": [{"route_id": route, "path": "data/" + route + ".json", "sha256": "a" * 64,
                "size": 2, "status": "SUCCESS", "metadata": copy.deepcopy(metadata)}
                for route in contract._REQUIRED_CORE_ROUTES]}
        raw = contract._canonical(document)
        digest = hashlib.sha256(raw).hexdigest()
        archive = tmp_path / "_manifests" / (digest + ".json")
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(raw)
        current = tmp_path / "_metadata" / "stock_data_current.json"
        current.parent.mkdir(parents=True, exist_ok=True)
        current.write_bytes(raw)
        state.archive, state.current, state.head = archive, current, digest
        state.reference = {"root": str(tmp_path), "manifest_path": str(archive), "manifest_sha256": digest}

    state.publish = publish
    publish()
    state.scope = {"root": str(tmp_path), "binding": dict(scope_ref), "capture_binding": dict(capture_ref),
        "body": {"scope_id": "fixture-scope", "capture_scope_id": "fixture-capture", "asof": day,
            "ordinary_universe_ref": {"sha256": state.identity_ref["sha256"]},
            "allowed_stock_market_pairs": [{"stock_id": "2330", "market": "TWSE"}],
            "markets": {"TWSE": {"historical_sessions": ["2026-10-15", day], "future_sessions": []}}}}

    def scope(sources, catalog, active, drift=None, *, selected_single_build=False, selected_manifest_memo=None):
        # Only policy/scope fixture assembly is stubbed; PublishedSources validation is native.
        descriptor = sources.descriptor() if selected_single_build else sources.snapshot_descriptor()
        assert descriptor["sources"][0]["manifest_sha256"] == state.head
        if selected_manifest_memo is not None:
            contract._selected_immutable_manifest_summary(state.root, state.archive, state.head, selected_manifest_memo)
        result = copy.deepcopy(state.scope)
        result["body"]["ordinary_universe_ref"]["sha256"] = state.identity_ref["sha256"]
        return result

    def calendar(sources, start=None, end=None, *, application_scope=None, drift=None,
                 snapshot_fingerprint=None):
        if state.calendar_hook is not None:
            state.calendar_hook(sources)
        if snapshot_fingerprint is None:
            snapshot_fingerprint = sources.snapshot_descriptor()["snapshot_fingerprint"]
        return {"TWSE": ["2026-10-15", day]}, {"calendar_verified_by_market": {"TWSE": True},
            "verified_asof": day, "binding": {"snapshot_fingerprint": snapshot_fingerprint,
                "physical_refs": [copy.deepcopy(calendar_ref)]}}

    policy = SimpleNamespace(requirements_for=lambda *a, **k: {"required_routes": list(contract._REQUIRED_CORE_ROUTES)},
        bind_snapshot=lambda policy, profile, descriptor: descriptor,
        assess_readiness=lambda *a: {"status": "fixture_only"})
    monkeypatch.setattr(contract, "load_daily_policy", lambda: (policy, {}))
    monkeypatch.setattr(contract, "_load_application_scope", scope)
    monkeypatch.setattr(contract, "_published_calendar_axes_from_sources", calendar)
    monkeypatch.setattr(contract, "load_active_c0_model", lambda **k: pytest.fail("must not load shared C0"))
    real_datetime = datetime.datetime

    class FrozenDatetime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            value = cls(2026, 10, 17, 8, tzinfo=datetime.timezone.utc)
            return value.astimezone(tz) if tz is not None else value.replace(tzinfo=None)

    monkeypatch.setattr(datetime, "datetime", FrozenDatetime)
    state.active = {key: None for key in contract._DUAL_BINDING_KEYS}
    state.active.update(policy_binding={}, current_policy_binding={}, contract_adoption_verified=False,
        contract_adoption_status="not_applicable_selected_model", artifact_binding={"sha256": "b" * 64})
    return state


def _load(case, **kwargs):
    return contract.load_c0_published_context(case.reference, consumer_id="single",
        runtime_binding=case.active, **kwargs)


@pytest.fixture
def resolution_case(case, monkeypatch):
    import stock_daily_native_coverage as coverage
    import stock_daily_selected_deployment as selected

    prior_scope = contract._load_application_scope
    prior_close = published.PublishedSources.close
    closed = []
    scanned = []
    case.selected = selected
    case.closed = closed
    case.scanned = scanned
    monkeypatch.setattr(selected.runtime, "PUBLISHED_ROOT", case.root)
    monkeypatch.setattr(contract, "c0_policy_binding", lambda *, consumer_id: {"consumer_id": consumer_id})

    def scope(*args, **kwargs):
        result = prior_scope(*args, **kwargs)
        raw = case.archive.read_bytes()
        metadata = json.loads(raw)["metadata"]
        result["_native_coverage_refs"] = (
            {"head": {"sha256": hashlib.sha256(raw).hexdigest()}}
            if all(key in metadata for key in ("application_capture_scope", "application_retention_scope",
                "verified_market_calendar", "current_ordinary_identity")) else None
        )
        return result

    def close(reader):
        prior_close(reader)
        closed.append(not reader._reader_owner.leases)

    prior_projection = published.PublishedSources.projection_artifacts

    def projection(reader, route):
        scanned.append(route)
        return prior_projection(reader, route)

    def forbidden(*args, **kwargs):
        pytest.fail("resolver must not build the full context or read market payloads")

    monkeypatch.setattr(contract, "_load_application_scope", scope)
    monkeypatch.setattr(coverage, "enrich_native_coverage", forbidden)
    monkeypatch.setattr(contract, "load_c0_published_context", forbidden)
    monkeypatch.setattr(published.PublishedSources, "snapshot_descriptor", forbidden)
    monkeypatch.setattr(published.PublishedSources, "iter_artifact_rows", forbidden)
    monkeypatch.setattr(published.PublishedSources, "projection_artifacts", projection)
    monkeypatch.setattr(published.PublishedSources, "close", close)
    return case


@pytest.mark.parametrize("pinned", [True, False])
def test_resolution_only_keeps_head_scope_identity_dates_and_closes_reader(resolution_case, pinned):
    case = resolution_case
    out_of_scope = dict(case.identity["records"][0], stock_id="6488", stock_name="other")
    case.identity["records"].append(out_of_scope)
    case.identity["record_count"] = 2
    case.publish()
    case.scope["body"]["allowed_stock_market_pairs"] += [
        {"stock_id": "0050", "market": "TWSE"}, {"stock_id": "9999", "market": "TWSE"}]
    case.scope["body"]["markets"]["TWSE"]["historical_sessions"].append("2026-10-19")
    if pinned:
        case.current.write_bytes(b"new current head must not be read for a pinned job")
    context = case.selected.load_selected_resolution_context(case.head if pinned else None)
    assert context["descriptor"]["sources"][0]["manifest_sha256"] == case.head
    assert context["descriptor"]["artifacts"] == []
    assert context["verification_scope"] == "stock_resolution_only"
    assert context["current_identity"]["current_positive_pairs"] == [["2330", "TWSE"]]
    assert [row["stock_id"] for row in context["current_identity"]["records"]] == ["2330"]
    assert context["asof"] == context["data_time"]["price_max_date"] == case.day
    assert context["data_time"]["scope_asof"] == "2026-10-19"
    assert context["data_time"]["price_physical_verified"] is False
    assert {"price_lags_scope", "scope_identity_universe_differs"} <= {
        item["code"] for item in context["version_labels"]}
    assert set(case.scanned) == set(contract._REQUIRED_CORE_ROUTES)
    assert case.closed == [True]


def test_resolution_accepts_older_head_without_native_coverage_refs(resolution_case):
    case = resolution_case
    case.omit_head_ref = "verified_market_calendar"
    case.publish()
    head = json.loads(case.archive.read_bytes())
    assert case.omit_head_ref not in head["metadata"]
    calendar = next(item for item in head["datasets"] if item["route_id"] == "official_calendar")
    assert calendar["metadata"][case.omit_head_ref] == case.calendar_ref
    result = case.selected.load_selected_resolution_context(case.head)
    assert result["descriptor"]["sources"][0]["manifest_sha256"] == case.head
    assert result["current_identity"]["current_positive_pairs"] == [["2330", "TWSE"]]
    assert result["calendar_evidence"]["verified_asof"] == case.day
    assert result["data_time"]["price_physical_verified"] is False
    assert case.closed == [True]


@pytest.mark.parametrize("failure", ["invalid_pin", "job_pin_mismatch", "archive_tampered", "drift_during_read"])
def test_resolution_failure_preserves_pin_and_closes_reader(resolution_case, failure):
    case = resolution_case
    pin, binding = case.head, None
    if failure == "invalid_pin":
        pin, expected = "not-a-sha", "selected_pinned_head_sha256_invalid"
    elif failure == "job_pin_mismatch":
        binding = {"head_sha256": "f" * 64}
        expected = "selected_resolver_pin_differs_from_job"
    elif failure == "archive_tampered":
        case.archive.write_bytes(case.archive.read_bytes() + b"\n")
        expected = "selected_pinned_head_digest_mismatch"
    else:
        case.calendar_hook = lambda reader: case.archive.write_bytes(case.archive.read_bytes() + b"\n")
        expected = "selected_pinned_head_digest_mismatch"
    with pytest.raises(ValueError, match=expected):
        case.selected.load_selected_resolution_context(pin, activation_binding=binding)
    assert case.closed == ([True] if failure in {"archive_tampered", "drift_during_read"} else [])


def test_selected_build_matches_complete_default_context_and_snapshot(case):
    baseline = _load(case)
    selected = _load(case, selected_single_build=True)
    assert baseline["sources"].snapshot_descriptor() == selected["sources"].snapshot_descriptor()
    assert {key: value for key, value in baseline.items() if key != "sources"} == {
        key: value for key, value in selected.items() if key != "sources"}
    assert contract.classify_current_ordinary(selected["current_identity"], "2330", "TWSE")["eligible"] is True
    assert contract.classify_current_ordinary(selected["current_identity"], "0050", "TWSE")["eligible"] is False


@pytest.mark.parametrize("session", [False, True])
def test_selected_build_keeps_two_native_checks_when_reusing_an_export(case, monkeypatch, session):
    import stock_daily_candidate_runtime as runtime

    calls = {"snapshot": 0, "restore": 0, "proofs": [], "readers": []}
    original_snapshot = published.PublishedSources.snapshot_descriptor
    original_restore = published.PublishedSources.from_descriptor
    original_validate = published.PublishedSources.validate_pinned_context

    def snapshot(self, *args, **kwargs):
        calls["snapshot"] += 1
        return original_snapshot(self, *args, **kwargs)

    def restore(cls, *args, **kwargs):
        calls["restore"] += 1
        return original_restore(*args, **kwargs)

    def validate(self, *args, **kwargs):
        proof = original_validate(self, *args, **kwargs)
        calls["readers"].append(id(self))
        calls["proofs"].append(proof)
        return proof

    monkeypatch.setattr(published.PublishedSources, "snapshot_descriptor", snapshot)
    monkeypatch.setattr(published.PublishedSources, "from_descriptor", classmethod(restore))
    monkeypatch.setattr(published.PublishedSources, "validate_pinned_context", validate)
    with (runtime.selected_read_session() if session else contextlib.nullcontext()):
        selected = _load(case, selected_single_build=True)
        with selected["sources"]:
            assert calls["snapshot"] == (1 if session else 2)
            assert calls["readers"] == [id(selected["sources"])] * 2
            if session:
                assert selected["_selected_verified_descriptor"] == original_snapshot(selected["sources"])
    assert calls["restore"] == len(calls["proofs"]) == 2
    assert all(proof["verified_pin_paths"] == (str(case.archive),) for proof in calls["proofs"])
    assert all(proof["pin_bytes_read"] == case.archive.stat().st_size for proof in calls["proofs"])
    assert all(proof["repinned"] is False and proof["large_artifacts_verified"] is False for proof in calls["proofs"])


@pytest.mark.parametrize("change", ["diagnostics", "runtime_errors"])
def test_selected_session_exports_fresh_snapshot_if_reader_metadata_changed(case, monkeypatch, change):
    import stock_daily_candidate_runtime as runtime

    exported = []
    actual = published.PublishedSources.snapshot_descriptor

    def snapshot(reader, *args, **kwargs):
        descriptor = actual(reader, *args, **kwargs)
        exported.append(descriptor)
        return descriptor

    def change_during_calendar(reader):
        if change == "diagnostics":
            reader.diagnostics.append("fixture diagnostic")
        else:
            reader._record_route_runtime_error(reader._sources[0], "finmind_per", "fixture runtime error")

    case.calendar_hook = change_during_calendar
    monkeypatch.setattr(published.PublishedSources, "snapshot_descriptor", snapshot)
    with runtime.selected_read_session():
        selected = _load(case, selected_single_build=True)
        with selected["sources"]:
            assert len(exported) == 2
            assert selected["_selected_verified_descriptor"] == exported[1] == actual(selected["sources"])
            field = "diagnostics" if change == "diagnostics" else "runtime_route_errors"
            assert exported[1][field] != exported[0][field]


@pytest.mark.parametrize("consumer", ["single", "mix", None])
def test_default_consumers_keep_three_native_checks(case, monkeypatch, consumer):
    original = published.PublishedSources.validate_pinned_context
    calls = []

    def validate(self, descriptor):
        calls.append(self)
        return original(self, descriptor)

    monkeypatch.setattr(published.PublishedSources, "validate_pinned_context", validate)
    contract.load_c0_published_context(case.reference, consumer_id=consumer, runtime_binding=case.active)
    assert len(calls) == 3
    assert all(reader is calls[0] for reader in calls)


@pytest.mark.parametrize("change", ["consumer", "no_reference", "reader_mapping", "reader_like_mapping",
                                   "no_runtime", "mutable_head"])
def test_opt_in_requires_single_and_explicit_immutable_reference(case, change):
    reference, consumer, active = case.reference, "single", case.active
    if change == "consumer":
        consumer = "mix"
    elif change == "no_reference":
        reference = None
    elif change == "reader_mapping":
        reference = {"sources": object()}
    elif change == "reader_like_mapping":
        class ReaderMapping(dict):
            def projection_artifacts(self, route):
                return ()

        reference = ReaderMapping(reference)
    elif change == "no_runtime":
        active = None
    else:
        reference = dict(reference, manifest_path=str(case.current))
    with pytest.raises(ValueError):
        contract.load_c0_published_context(reference, consumer_id=consumer, runtime_binding=active,
            selected_single_build=True)


@pytest.mark.parametrize("enabled", [False, True])
def test_identity_classification_gate_is_not_bypassed(case, enabled):
    case.identity["records"][0]["is_ordinary_share"] = False
    case.publish()
    with pytest.raises(ValueError, match="current_identity_positive_record_evidence_invalid"):
        _load(case, selected_single_build=enabled)


@pytest.mark.parametrize("reference", ["identity_ref", "raw_ref", "receipt_ref"])
def test_selected_identity_sidecars_still_verify_exact_bytes(case, reference):
    (case.root / getattr(case, reference)["ref"]).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="current_identity_content_digest_or_size_mismatch"):
        _load(case, selected_single_build=True)


@pytest.mark.parametrize("part", ["scope", "calendar"])
def test_private_content_functions_keep_sidecar_hash_and_schema_gates(case, part):
    reader = contract._published_sources(case.reference)
    catalog = {route: tuple(reader.projection_artifacts(route)) for route in contract._REQUIRED_CORE_ROUTES}
    if part == "scope":
        path = case.root / case.scope_ref["ref"]
        call = lambda: case.native_scope(reader, catalog, case.active, selected_single_build=True)
    else:
        path = case.root / case.calendar_ref["ref"]
        call = lambda: case.native_calendar(reader, application_scope=case.scope,
            snapshot_fingerprint=reader.fingerprint)
    # The bound fixture intentionally has invalid domain content, not a fake successful validator.
    with pytest.raises(ValueError):
        call()
    path.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="current_identity_content_digest_or_size_mismatch"):
        call()


@pytest.mark.parametrize("session", [False, True])
@pytest.mark.parametrize("change", ["bytes", "same_stamp_bytes", "missing_archive", "catalog", "fingerprint"])
def test_exit_native_postcheck_rejects_pin_drift_or_repin(case, change, session):
    import stock_daily_candidate_runtime as runtime

    def change_during_calendar(reader):
        if change == "bytes":
            case.archive.write_bytes(case.archive.read_bytes() + b" ")
        elif change == "same_stamp_bytes":
            stamp = case.archive.stat()
            raw = case.archive.read_bytes()
            mutated = raw.replace(b'"producer_id":"fixture"', b'"producer_id":"tamperX"')
            assert mutated != raw and len(mutated) == len(raw)
            case.archive.write_bytes(mutated)
            os.utime(case.archive, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            assert case.archive.stat().st_mtime_ns == stamp.st_mtime_ns
        elif change == "missing_archive":
            case.archive.unlink()
        elif change == "catalog":
            reader._sources[0]["entries"]["finmind_price_adj"][0][1]["status"] = "PARTIAL"
        else:
            reader.fingerprint = "c" * 64

    case.calendar_hook = change_during_calendar
    with (runtime.selected_read_session() if session else contextlib.nullcontext()):
        with pytest.raises(ValueError):
            _load(case, selected_single_build=True)


def test_entry_repin_is_rejected_before_any_sidecar_work(case, monkeypatch):
    original = published.PublishedSources.validate_pinned_context
    calls = []

    def remove_archive_before_native_validation(reader, descriptor):
        calls.append(reader)
        case.archive.unlink()
        return original(reader, descriptor)

    monkeypatch.setattr(published.PublishedSources, "validate_pinned_context", remove_archive_before_native_validation)
    monkeypatch.setattr(contract, "_load_application_scope", lambda *a, **k: pytest.fail("entry repin must stop"))
    with pytest.raises(ValueError, match="selected_context_pin_changed_during_build"):
        _load(case, selected_single_build=True)
    assert len(calls) == 1


def test_current_head_advance_keeps_immutable_pin_and_builds_are_isolated(case):
    first = _load(case, selected_single_build=True)
    advanced = json.loads(case.current.read_text(encoding="utf-8"))
    advanced["run_id"] = "new-current-not-adopted"
    case.current.write_bytes(contract._canonical(advanced))
    second = _load(case, selected_single_build=True)
    assert second["descriptor"]["sources"] == first["descriptor"]["sources"]
    assert second["sources"] is not first["sources"]
    assert second["sources"].snapshot_descriptor() == first["sources"].snapshot_descriptor()
    assert not any("selected_single_build" in key for key in second)


def test_selected_session_parses_one_header_but_keeps_fresh_readers_and_pin_checks(case, monkeypatch):
    import stock_daily_candidate_runtime as runtime

    ordinary = _load(case, selected_single_build=True)
    raw = case.archive.read_bytes()
    actual_parse, actual_validate = contract._identity_json, published.PublishedSources.validate_pinned_context
    parses, checked = [], []

    def parse(value):
        if value == raw:
            parses.append(value)
        return actual_parse(value)

    def validate(reader, descriptor):
        checked.append(reader)
        return actual_validate(reader, descriptor)

    monkeypatch.setattr(contract, "_identity_json", parse)
    monkeypatch.setattr(published.PublishedSources, "validate_pinned_context", validate)
    with ordinary["sources"], runtime.selected_read_session():
        first = _load(case, selected_single_build=True)
        second = _load(case, selected_single_build=True)
        with first["sources"], second["sources"]:
            for context in (first, second):
                assert context.pop("_selected_verified_descriptor") == context["sources"].snapshot_descriptor()
                assert {key: value for key, value in context.items() if key != "sources"} == {
                    key: value for key, value in ordinary.items() if key != "sources"}
            assert first["sources"] is not second["sources"] and first["sources"] is not ordinary["sources"]
            assert checked == [first["sources"]] * 2 + [second["sources"]] * 2
            assert len(parses) == 1
        memo = runtime._selected_session_bucket("selected_manifest_headers")
        metadata, _, _ = contract._selected_immutable_manifest_summary(case.root, case.archive, case.head, memo)
        metadata["application_capture_scope"].clear()
        unchanged, _, _ = contract._selected_immutable_manifest_summary(case.root, case.archive, case.head, memo)
        assert unchanged["application_capture_scope"]
        stamp = case.archive.stat()
        case.archive.write_bytes(raw.replace(b'"producer_id":"fixture"', b'"producer_id":"tamperX"'))
        os.utime(case.archive, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        assert case.archive.stat().st_size == stamp.st_size
        with pytest.raises(ValueError, match="selected_manifest_digest_mismatch"):
            contract._selected_immutable_manifest_summary(case.root, case.archive, case.head, memo)
        assert len(parses) == 1
    assert runtime._selected_session_bucket("selected_manifest_headers") is None


def test_native_coverage_opt_in_preserves_the_original_call_outside_selected_session(case, monkeypatch):
    import stock_daily_candidate_runtime as runtime
    import stock_daily_native_coverage as coverage

    scope = contract._load_application_scope
    calls = []

    def with_refs(*args, **kwargs):
        return dict(scope(*args, **kwargs), _native_coverage_refs={"head": {"sha256": case.head}})

    def adapter(*args, **kwargs):
        assert len(args) == 9
        calls.append(kwargs)
        return {"status": "fixture_only"}

    monkeypatch.setattr(contract, "_load_application_scope", with_refs)
    monkeypatch.setattr(coverage, "enrich_native_coverage", adapter)
    for selected in (False, True):
        with _load(case, selected_single_build=selected)["sources"]:
            pass
    with runtime.selected_read_session():
        for selected in (False, True):
            with _load(case, selected_single_build=selected)["sources"]:
                pass
    assert calls == [{}, {}, {}, {"selected_single_build": True}]


@pytest.fixture
def native_case(tmp_path, monkeypatch):
    import stock_daily_candidate_runtime as runtime
    import stock_daily_native_coverage as coverage

    root, updater, base = (tmp_path / name for name in ("store", "updater", "base"))
    package, venv = updater / "src/twstock_updater", updater / "runtime/.venv"
    executable = venv / "Scripts/python.exe"
    site = venv / "Lib/site-packages"

    def write(path, raw):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)

    for path in (executable, base / "python.exe", base / "python314.dll"):
        write(path, b"fixture-runtime")
    write(venv / "pyvenv.cfg", (f"home = {base}\ninclude-system-site-packages = false\n"
                              f"version = 3.14.1\nexecutable = {base / 'python.exe'}\n").encode("utf-8"))
    write(site / "fixture-editable.pth", (str(package.parent) + "\n").encode("utf-8"))
    grammar = {}
    for name in sorted(coverage._ENGINE_FILES):
        source = f"# {name}\n".encode("utf-8")
        write(package / name, source)
        grammar[name] = (hashlib.sha256(source).hexdigest(), len(source))
    engine = {"schema": coverage._ENGINE, "files": [
        {"path": name, "sha256": sha, "size": size} for name, (sha, size) in grammar.items()]}
    engine["fingerprint"] = coverage._digest(engine)
    for name, value in {"_UPDATER": updater, "_PYTHON": executable, "_PACKAGE": package,
                        "_STORE": root, "_APPROVED_GRAMMAR": grammar}.items():
        monkeypatch.setattr(coverage, name, value)

    days = [(datetime.date(2025, 1, 1) + datetime.timedelta(days=n)).isoformat() for n in range(253)]
    asof = days[-1]
    axes = dict.fromkeys(coverage._MARKETS, days)
    analysis = dict.fromkeys(coverage._MARKETS, asof)
    calendar = {"calendar_verified_by_market": dict.fromkeys(coverage._MARKETS, True)}
    scope = {"markets": {market: {"historical_sessions": days} for market in ("TWSE", "TPEx")},
             "allowed_stock_market_pairs": [{"stock_id": "2330", "market": "TWSE"}]}
    manifest = _write_json(root, "_manifests/fixture.json", {"fixture": "head"})
    refs = {key: _write_json(root, f"_scope/{key}/fixture.json", {"fixture": key}) for key in coverage._HEAD_REFS}
    refs["calendar"].update(verified_asof=asof, future_targets_verified=True)
    refs["head"] = {key: manifest[key] for key in ("sha256", "size")}
    transitive = _write_json(root, "_objects/fixture.json", {"fixture": "partition"})
    dependencies = [manifest, *(refs[key] for key in coverage._HEAD_REFS), transitive]
    catalog = {}
    for route in coverage._ROUTES:
        body = _write_json(root, f"_objects/{route}/fixture.json", {"body": route})
        sidecar = _write_json(root, f"_metadata/coverage/{route}/fixture.json", {"coverage": route})
        dependencies.extend((body, sidecar))
        # An explicit false in the local catalog must not be overwritten by a native hit.
        native = {"completion_verified": False} if route == coverage._PRICE else {}
        catalog[route] = ({"parent_identity": manifest["sha256"], "root": str(root),
            "artifact_descriptor": dict(path=body["ref"], sha256=body["sha256"], size=body["size"]),
            "metadata": {"coverage_ref": sidecar, "metadata": native}},)

    state = SimpleNamespace(calls=[], mode=None, partial=None, runtime=runtime, coverage=coverage,
        executable=executable, base=base, source=package / "c0_native_coverage.py",
        dependency=root / transitive["ref"], policy={"route_windows": copy.deepcopy(coverage._V1_WINDOWS)})

    def run(argv, *, input, **kwargs):
        state.calls.append(input)
        assert argv[0] == str(executable) and argv[-1] == coverage._MODULE
        producer = coverage.subprocess.CompletedProcess
        if state.mode == "nonzero":
            return producer(argv, 2, b"", b'{"code":"c0_native_coverage_fixture_failed"}')
        physical = []
        for item in sorted(dependencies, key=lambda item: item["ref"]):
            path = root / item["ref"]
            raw = path.read_bytes()
            if (hashlib.sha256(raw).hexdigest(), len(raw)) != (item["sha256"], item["size"]):
                return producer(argv, 2, b"", b'{"code":"c0_native_coverage_fixture_dependency_changed"}')
            physical.append({key: item[key] for key in ("ref", "sha256", "size")} | {"identity": coverage._identity(path)})
        request = json.loads(input.decode("utf-8"))
        assert input == coverage._canonical(request)
        window = coverage._digest(request["sessions_by_market"])
        evidence = {
            coverage._CALENDAR: dict(window_sha256=window, historical_by_market=dict.fromkeys(axes, 253),
                future_by_market=dict.fromkeys(axes, 63), future_required=63, future_missing_by_market=dict.fromkeys(axes, 0),
                calendar_verified_asof=asof),
            coverage._OFFICIAL: dict(window_sha256=window, required_units=506, proved_units=506,
                proved_by_market=dict.fromkeys(axes, 253), missing_by_reason={}),
            coverage._STOCK_INFO: dict(ordinary_identity_verified=True, ordinary_pair_count=1, ordinary_scope_pair_count=1,
                source_asof=asof, classification_verified_asof=asof, source_observed_at=asof + "T00:00:00+00:00",
                classification_observed_at=asof + "T00:00:00+00:00"),
            coverage._PRICE: dict(window_sha256=window, required_pairs=1, assessed_pairs=1, required_pair_sessions=253,
                missing_price_keys=0, pairs_with_missing_price_keys=0, sealed_assessment_basis="finite_positive_adjusted_close_only",
                current_price_window_verified=True, price_body_rehashed=True, body_conflicts_by_reason={}),
        }
        for route, peer in (coverage._EVENT_ROUTES, coverage._EVENT_ROUTES[::-1]):
            evidence[route] = dict(window_sha256=window, event_span=[days[0], asof], confirm_through=asof,
                pending_tail=[], required_event_days=253, proved_event_days=253, unmatched_counterpart_keys=0,
                cross_route_dependencies=[peer], anchors={anchor: {"required": 0, "proved": 0, "unproved_by_reason": {}}
                    for anchor in coverage._EVENT_ANCHORS})
        routes = {route: dict(request["routes"][route], status="VERIFIED", reason="fixture_verified",
                   completion_verified=True, coverage_verified=True, evidence=evidence[route]) for route in coverage._ROUTES}
        routes[coverage._STOCK_INFO]["reason"] = "native_snapshot_and_current_ordinary_identity_verified"
        if state.partial is not None:
            routes[state.partial].update(status="PARTIAL", reason="published_event_status_partial", completion_verified=False)
        if state.mode == "incomplete":
            routes[coverage._PRICE].update(status="UNKNOWN", reason="native_route_evidence_unavailable",
                completion_verified=None, coverage_verified=None, evidence={})
        elif state.mode == "unproved_partial":
            event = routes[coverage._EVENT_ROUTES[0]]
            event.update(status="PARTIAL", reason="native_event_anchor_evidence_incomplete", completion_verified=False)
            event["evidence"]["anchors"]["announcement_time"].update(required=1, unproved_by_reason={"fixture_missing": 1})
        response = dict(schema=coverage._RESPONSE, head=request["head"], request_sha256=hashlib.sha256(input).hexdigest(),
                        engine=engine, physical_dependencies=physical, routes=routes)
        response["response_sha256"] = "0" * 64 if state.mode == "unsealed" else coverage._digest(response)
        return producer(argv, 0, coverage._canonical(response), b"")

    def read(*, selected=True):
        reader = SimpleNamespace()
        evidence = {route: {"status": "PARTIAL" if route == state.partial else "SUCCESS",
                            "coverage_verified": False, "completion_verified": False} for route in coverage._ROUTES}
        result = coverage.enrich_native_coverage(reader, refs, catalog, scope, analysis, axes, calendar,
                                                state.policy, evidence, selected_single_build=selected)
        return result, evidence

    def advance_head():
        new_head = _write_json(root, "_manifests/fixture.json", {"fixture": "next head"})
        refs["head"] = {key: new_head[key] for key in ("sha256", "size")}
        dependencies[0] = new_head
        for (item,) in catalog.values():
            item["parent_identity"] = new_head["sha256"]

    monkeypatch.setattr(coverage.subprocess, "run", run)
    state.read = read
    state.advance_head = advance_head
    return state


@pytest.mark.parametrize("partial", [False, True])
def test_native_coverage_reuses_exact_response_and_revalidates_for_each_reader(native_case, monkeypatch, partial):
    case = native_case
    event = case.coverage._EVENT_ROUTES[0]
    if partial:
        case.partial = event
    baseline = case.read()
    assert baseline[0]["status"] == "verified_response"
    assert baseline[0]["routes"][event]["status"] == ("PARTIAL" if partial else "VERIFIED")
    assert baseline[1][event]["completion_verified"] is (not partial)
    assert baseline[1][case.coverage._PRICE]["completion_verified"] is False
    assert baseline[0]["routes"][event]["evidence"]["anchors"]["announcement_time"]["required"] == 0
    validate = case.coverage._validate_response
    validations = []

    def validate_response(response, *args, **kwargs):
        validations.append(response)
        return validate(response, *args, **kwargs)

    monkeypatch.setattr(case.coverage, "_validate_response", validate_response)
    with case.runtime.selected_read_session():
        first = case.read()
        assert first == baseline
        first[0]["routes"][event]["evidence"]["anchors"].clear()
        with case.runtime.selected_read_session():
            assert case.read() == baseline
        assert len(case.calls) == len(validations) == 2
        assert validations[0] is not validations[1]
        assert case.read(selected=False) == baseline
        assert len(case.calls) == 3
        case.policy["fixture_revision"] = 2
        assert case.read() == baseline
        assert len(case.calls) == 4 and len(set(case.calls)) == 1
    assert case.runtime._selected_session_bucket(case.coverage._SESSION_BUCKET) is None
    with case.runtime.selected_read_session():
        assert case.read() == baseline
        assert len(case.calls) == 5
        case.advance_head()
        next_head = case.read()
        assert next_head[0]["status"] == "verified_response"
        assert next_head[0]["request_sha256"] != baseline[0]["request_sha256"]
        assert case.read() == next_head and len(case.calls) == 6


def _overwrite_preserving_size_and_mtime(path):
    before = path.stat()
    raw = path.read_bytes()
    path.write_bytes(bytes([raw[0] ^ 1]) + raw[1:])
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)


def test_native_coverage_rehashes_transitive_dependency_even_if_identity_appears_unchanged(native_case, monkeypatch):
    case = native_case
    with case.runtime.selected_read_session():
        assert case.read()[0]["status"] == "verified_response"
        identity = case.coverage._identity
        prior = identity(case.dependency)
        _overwrite_preserving_size_and_mtime(case.dependency)
        # Simulate an identity-only check missing this change; other files use real identities.
        monkeypatch.setattr(case.coverage, "_identity", lambda path: prior if path == case.dependency else identity(path))
        assert case.read()[0] == {"status": "unavailable", "reason": "c0_native_coverage_fixture_dependency_changed"}
        assert len(case.calls) == 2


def test_native_coverage_rechecks_physical_identity_even_with_identical_content(native_case):
    case = native_case
    with case.runtime.selected_read_session():
        baseline = case.read()
        assert baseline[0]["status"] == "verified_response"
        replacement = case.dependency.with_suffix(".replacement")
        replacement.write_bytes(case.dependency.read_bytes())
        replacement.replace(case.dependency)
        refreshed = case.read()
        assert refreshed == baseline and case.read() == refreshed
        assert len(case.calls) == 2


@pytest.mark.parametrize("target", ["executable", "base_executable", "approved_source"])
def test_native_coverage_refuses_stale_engine_identity(native_case, target):
    case = native_case
    path = {"executable": case.executable, "base_executable": case.base / "python.exe", "approved_source": case.source}[target]
    with case.runtime.selected_read_session():
        baseline = case.read()
        assert baseline[0]["status"] == "verified_response"
        _overwrite_preserving_size_and_mtime(path)
        actual = case.read()
        if target == "approved_source":
            assert actual[0] == {"status": "unavailable", "reason": "native_coverage_engine_not_approved"}
            assert len(case.calls) == 1  # The original transport rejects changed approved code before launch.
        else:
            assert actual == baseline and len(case.calls) == 2


@pytest.mark.parametrize("mode, reason", [
    ("nonzero", "c0_native_coverage_fixture_failed"), ("unsealed", "native_coverage_response_binding_mismatch"),
    ("incomplete", "native_route_evidence_unavailable"), ("unproved_partial", "native_event_anchor_evidence_incomplete"),
])
def test_native_coverage_does_not_remember_failures_or_incomplete_responses(native_case, mode, reason):
    case = native_case
    with case.runtime.selected_read_session():
        case.mode = mode
        failed, _ = case.read()
        if mode == "incomplete":
            unproved = failed["routes"][case.coverage._PRICE]
            assert unproved["status"] == "UNKNOWN" and unproved["reason"] == reason
        elif mode == "unproved_partial":
            unproved = failed["routes"][case.coverage._EVENT_ROUTES[0]]
            assert unproved["status"] == "PARTIAL" and unproved["reason"] == reason and not unproved["promoted_flags"]
        else:
            assert failed == {"status": "unavailable", "reason": reason}
        assert not case.runtime._selected_session_bucket(case.coverage._SESSION_BUCKET)
        case.mode = None
        fresh = case.read()
        assert fresh[0]["status"] == "verified_response" and case.read() == fresh
        assert len(case.calls) == 2

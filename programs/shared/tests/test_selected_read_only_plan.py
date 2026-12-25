"""Small temporary fixtures for selected-only read plans; run in centralized QA."""

from __future__ import annotations

import contextlib
import contextvars
import copy
import hashlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

SHARED = Path(__file__).resolve().parents[1]
for directory in (SHARED, SHARED.parent / "single_stock_analysis" / "src"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

import stock_data_sources as sealed
import stock_daily_candidate_runtime as runtime
import stock_daily_selected_deployment as selected
import stock_query_projection as query


@pytest.fixture
def case(monkeypatch):
    with tempfile.TemporaryDirectory(prefix="selected-read-only-tests-") as directory:
        root = Path(directory)
        central, cache = root / "central", root / "consumer"
        central.mkdir()
        rows = [{"stock_id": "2330", "date": "2026-09-30", "revenue": 120, "available_time": "2026-10-10"},
            {"stock_id": "2317", "date": "2026-09-30", "revenue": 999},
            {"stock_id": "2330", "observation_date": "2026-08-31", "revenue": 100},
            {"period_end": "2026-09-30", "shared": 7},
            {"stock_id": "2330", "date": "unknown", "revenue": None},
            {"stock_id": "2330", "date": "2020-01-01", "revenue": 1}]
        raw = runtime._canonical({"records": rows})
        source = central / "source.json"
        source.write_bytes(raw)
        route, head = "finmind_month_revenue", "b" * 64
        item = {"root": central, "artifact_descriptor": {"path": "source.json",
            "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw), "status": "complete"},
            "source_identity": {"source": "fixture"}, "parent_identity": head}
        start, end, stocks = "2025-01-01", "2026-10-23", ["2330"]
        # Native shards start from parsed source bytes, including their field order.
        expected = [row for row in json.loads(raw)["records"]
            if runtime._row_selected(row, route, stocks, start, end)]
        state = SimpleNamespace(streams=0, exhausted=0, iterator_closed=0, examined=0,
            native_calls=0, native_closed=0, sources_closed=0, spool=False, native_failure=False, scratch=[])
        monkeypatch.setattr(runtime, "PUBLISHED_ROOT", central)

        class Sources:
            fingerprint = "c" * 64

            def projection_artifacts(self, requested):
                return (item,) if requested in {route, "official_calendar", "finmind_stock_info"} else ()

            def snapshot_descriptor(self):
                return {"sources": [{"root": str(central), "manifest_sha256": head}]}

            def close(self):
                state.sources_closed += 1

            def iter_artifact_rows(self, requested):
                assert requested == route
                state.streams += 1
                artifact = SimpleNamespace(content_sha256=item["artifact_descriptor"]["sha256"],
                    snapshot_id=head, status="complete", metadata={"selected_ref": {
                        "sha256": item["artifact_descriptor"]["sha256"], "size": len(raw)}})

                def iterator():
                    try:
                        current = source.read_bytes()
                        for row in json.loads(current)["records"]:
                            state.examined += 1
                            yield copy.deepcopy(row)
                        if len(current) != len(raw) or hashlib.sha256(current).hexdigest() != artifact.content_sha256:
                            raise ValueError("fixture source full hash/size mismatch at EOF")
                        state.exhausted += 1
                    finally:
                        state.iterator_closed += 1
                yield artifact, iterator()

        native_root = runtime.cache_lifecycle.source_registry(central)
        key = "a" * 64

        class NativeResult:
            def __init__(self):
                self.cache_key = key
                self.index_manifest_path = native_root / "indexes" / (key + ".json")
                self.completion_path = native_root / "complete" / (key + ".json")
                self.predicate = {"stock_ids": stocks, "start_date": start, "end_date": end,
                    "before_count": 0, "carry_dates": [], "carry_dates_by_stock": {}, "carry_dates_missing_stock": []}
                self.lineage, self.metrics = {"source": head}, {"cache_hit": True}
                self.consumer_temp_root = None
                count = query._MAX_OPEN_ROWS_SHARDS + 1 if state.spool else 1
                self.selected = [{"first_ordinal": 0, "last_ordinal": 10, "size_bytes": 1024,
                    "path": str(index)} for index in range(count)]

            def iter_rows(self):
                if state.spool:
                    assert self.consumer_temp_root is not None and Path(self.consumer_temp_root).is_dir()
                    path = Path(self.consumer_temp_root) / "fixture.sqlite"
                    path.write_bytes(b"temporary scratch")
                    state.scratch.append(path)
                if state.native_failure:
                    raise OSError("fixture native read failure")
                yield from copy.deepcopy(expected)

            def close(self):
                state.native_closed += 1

        def native(*args, **kwargs):
            assert kwargs["allow_build"] is False and kwargs.get("columns") is None
            state.native_calls += 1
            if not (native_root / "indexes" / (key + ".json")).is_file():
                raise query.ProjectionUnavailableError("projection_not_built")
            return NativeResult()

        monkeypatch.setattr(query, "query_published_rows", native)

        def seed_native():
            for name, content in (("indexes", b'{"fixture":"index"}'), ("complete", b'{"fixture":"complete"}')):
                path = native_root / name / (key + ".json")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)

        def seed_cache():
            evidence = {"reader": "sealed_stream_fallback", "fallback_reason": "fixture original stream",
                "artifacts": [{"sha256": item["artifact_descriptor"]["sha256"], "snapshot_id": head, "status": "complete"}],
                "predicate": {"stock_ids": stocks, "start": start, "end": end},
                "source_provenance": runtime._cache_provenance(item)}
            return runtime._save_consumer_cache(cache, runtime._cache_identity(item, route),
                runtime._query_scope(route, stocks, start, end), expected, evidence)

        def forbid_writes():
            def forbidden(*args, **kwargs):
                pytest.fail("read-only mode attempted cache publication or GC")
            for name in ("_save_consumer_cache", "_save_cache_document", "_write_cache_component",
                    "_atomic_bytes", "_prune_after_cache_build"):
                monkeypatch.setattr(runtime, name, forbidden)

        def read(plan=None, *, legacy=False, legacy_binding=None, **kwargs):
            return runtime._read_route(Sources(), item, route, stocks, start, end, cache,
                read_only=True, persist_cache=False, reader_plan=plan, legacy_plan=legacy,
                legacy_binding=legacy_binding, **kwargs)

        def manifest(binding):
            return [{"route_id": route, "usage": "used", "status": "complete",
                "object": item["artifact_descriptor"], "query_binding": copy.deepcopy(binding)}]

        yield SimpleNamespace(root=root, central=central, cache=cache, source=source, raw=raw, rows=rows,
            expected=expected, route=route, head=head, item=item, start=start, end=end, stocks=stocks,
            state=state, read=read, manifest=manifest, seed_cache=seed_cache, seed_native=seed_native,
            forbid_writes=forbid_writes, native_root=native_root, key=key, Sources=Sources)


def take_plan(binding):
    return binding.pop("_selected_read_plan")


def cache_contents(root):
    if not root.exists():
        return {}
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}


def test_cold_stream_does_not_create_consumer_root_and_exhausts_full_source(case):
    case.forbid_writes()
    rows, binding = case.read()
    plan = take_plan(binding)
    assert rows == case.expected and plan["reader"] == "sealed_stream_fallback"
    assert binding["fallback_reason"] == "read_only_verified_stream_v1"
    assert case.state.examined == len(case.rows) and case.state.exhausted == case.state.iterator_closed == 1
    assert not case.cache.exists() and not plan["files"]
    assert "consumer_cache" not in binding


def test_forced_stream_ignores_an_index_built_between_producer_and_validator(case):
    _, binding = case.read()
    plan = take_plan(binding)
    case.seed_native()
    case.forbid_writes()
    rows, reproduced = case.read(plan)
    assert rows == case.expected and take_plan(reproduced) == plan and reproduced == binding
    assert case.state.native_calls == 0 and case.state.exhausted == 2


def test_warm_cache_read_and_forced_reproduction_do_not_change_existing_files(case):
    case.seed_cache()
    before = cache_contents(case.cache)
    case.forbid_writes()
    rows, binding = case.read()
    plan = take_plan(binding)
    repeated, checked = case.read(plan)
    assert rows == repeated == case.expected
    assert plan == take_plan(checked) and checked == binding
    assert plan["reader"] == "consumer_sealed_cache"
    assert case.state.native_calls == case.state.streams == 0
    assert cache_contents(case.cache) == before
    assert not list(case.cache.rglob("*.lease.json"))


def test_forced_native_ignores_a_consumer_cache_created_later(case):
    case.seed_native()
    _, binding = case.read()
    plan = take_plan(binding)
    case.seed_cache()
    before = cache_contents(case.cache)
    case.forbid_writes()
    rows, checked = case.read(plan)
    assert rows == case.expected and take_plan(checked) == plan and checked == binding
    assert case.state.native_calls == case.state.native_closed == 2 and case.state.streams == 0
    assert cache_contents(case.cache) == before


@pytest.mark.parametrize("change", ["missing", "bytes", "escape"])
def test_forced_cache_reference_cannot_fallback_or_escape(case, change):
    case.seed_cache()
    _, binding = case.read()
    plan = take_plan(binding)
    path = case.cache / plan["files"]["manifest"]["path"]
    if change == "missing":
        path.unlink()
    elif change == "bytes":
        path.write_bytes(path.read_bytes() + b" ")
    else:
        plan["files"]["manifest"]["path"] = "../../source.json"
    case.forbid_writes()
    with pytest.raises((OSError, ValueError)):
        case.read(plan)
    assert case.state.native_calls == case.state.streams == 0


@pytest.mark.parametrize("kind", ["rows", "ordinals"])
def test_forced_cache_rehashes_rows_and_ordinals_even_with_same_size_and_mtime(case, kind):
    case.seed_cache()
    _, binding = case.read()
    plan = take_plan(binding)
    manifest = case.cache / plan["files"]["manifest"]["path"]
    document = runtime._cache_document(manifest)
    descriptor = document["rows"] if kind == "rows" else document["rows"]["ordinals"]
    path = manifest.parent.parent / kind / (descriptor["sha256"] + ".jsonl")
    raw, stamp = path.read_bytes(), path.stat()
    changed = raw.replace(b"120", b"999", 1) if kind == "rows" else b"2" + raw[1:]
    assert changed != raw and len(changed) == len(raw)
    path.write_bytes(changed)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    case.forbid_writes()
    with pytest.raises(ValueError):
        case.read(plan)
    assert case.state.native_calls == case.state.streams == 0


@pytest.mark.parametrize("field", ["route_id", "predicate", "source_identity", "parent_identity", "binding_sha256"])
def test_forced_plan_rejects_route_source_predicate_or_binding_changes(case, field):
    _, binding = case.read()
    plan = take_plan(binding)
    plan[field] = "invalid" if field != "binding_sha256" else "0" * 64
    case.forbid_writes()
    with pytest.raises(ValueError):
        case.read(plan)


def test_native_file_hash_change_is_failclosed_not_stream_fallback(case):
    case.seed_native()
    _, binding = case.read()
    plan = take_plan(binding)
    (case.native_root / plan["files"]["index"]["path"]).write_bytes(b"changed")
    case.forbid_writes()
    with pytest.raises(ValueError):
        case.read(plan)
    assert case.state.native_calls == case.state.native_closed == 1 and case.state.streams == 0


def test_native_without_spool_does_not_require_disk_capacity(case, monkeypatch):
    case.seed_native()
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda *args: pytest.fail("pure read must not check scratch space"))
    monkeypatch.setattr(runtime.tempfile, "gettempdir", lambda *args: pytest.fail("pure read must not resolve scratch"))
    monkeypatch.setattr(runtime.tempfile, "TemporaryDirectory", lambda *args, **kwargs:
        pytest.fail("pure read must not create scratch"))
    case.forbid_writes()
    rows, binding = case.read()
    assert rows == case.expected and take_plan(binding)["reader"] == "sealed_projection"
    assert not case.state.scratch and not case.cache.exists()


def test_auto_native_spool_low_space_chooses_stream_but_forced_native_refuses(case, monkeypatch):
    case.seed_native()
    case.state.spool = True
    free = [10 ** 12]
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda *args: SimpleNamespace(total=10 ** 12, free=free[0]))
    _, native_binding = case.read()
    native_plan = take_plan(native_binding)
    assert case.state.scratch and all(not path.exists() for path in case.state.scratch)
    free[0] = 0
    case.forbid_writes()
    rows, binding = case.read()
    assert rows == case.expected and take_plan(binding)["reader"] == "sealed_stream_fallback"
    count = case.state.streams
    with pytest.raises(ValueError, match="read_plan_native_unavailable"):
        case.read(native_plan)
    assert case.state.streams == count and all(not path.exists() for path in case.state.scratch)


def test_spool_capacity_is_based_on_selected_shards_and_failure_cleans_scratch(case, monkeypatch):
    case.seed_native()
    case.state.spool = True
    selected_size = (query._MAX_OPEN_ROWS_SHARDS + 1) * 1024
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda *args: SimpleNamespace(
        total=100 * 1024 ** 3, free=selected_size * 8 + 64 * 1024 * 1024 + 20 * 1024 ** 3 + 1))
    case.state.native_failure = True
    case.forbid_writes()
    with pytest.raises(OSError, match="fixture native"):
        case.read()
    assert case.state.scratch and all(not path.exists() for path in case.state.scratch)
    assert case.state.native_closed == 1 and case.state.streams == 0 and not case.cache.exists()


@pytest.mark.parametrize("total", [100 * 1024 ** 3, 1024 ** 4])
def test_spool_capacity_preserves_larger_of_twenty_gib_or_five_percent(case, monkeypatch, total):
    case.seed_native()
    case.state.spool = True
    peak = (query._MAX_OPEN_ROWS_SHARDS + 1) * 1024 * 8 + 64 * 1024 * 1024
    reserve = max(20 * 1024 ** 3, (total + 19) // 20)
    free = [peak + reserve]
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda *args: SimpleNamespace(total=total, free=free[0]))
    _, binding = case.read()
    assert take_plan(binding)["reader"] == "sealed_projection"
    free[0] -= 1
    case.forbid_writes()
    _, binding = case.read()
    assert take_plan(binding)["reader"] == "sealed_stream_fallback"
    assert all(not path.exists() for path in case.state.scratch)


@pytest.mark.parametrize("unavailable", ["disk_usage", "temp_root", "mkdir"])
def test_scratch_location_unavailable_falls_back_only_for_auto_reader(case, monkeypatch, unavailable):
    case.seed_native()
    case.state.spool = True
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda *args: SimpleNamespace(total=10 ** 12, free=10 ** 12))
    _, binding = case.read()
    native_plan = take_plan(binding)

    def unusable(*args, **kwargs):
        raise OSError("fixture scratch location unavailable")

    if unavailable == "disk_usage":
        monkeypatch.setattr(runtime.shutil, "disk_usage", unusable)
    elif unavailable == "temp_root":
        monkeypatch.setattr(runtime.tempfile, "gettempdir", unusable)
    else:
        monkeypatch.setattr(runtime.tempfile, "TemporaryDirectory", unusable)
    case.forbid_writes()
    rows, binding = case.read()
    assert rows == case.expected and take_plan(binding)["reader"] == "sealed_stream_fallback"
    count = case.state.exhausted
    with pytest.raises(ValueError, match="read_plan_native_unavailable"):
        case.read(native_plan)
    assert case.state.exhausted == count and all(not path.exists() for path in case.state.scratch)


def test_query_integrity_error_is_not_scratch_unavailability(case, monkeypatch):
    case.seed_native()
    case.state.spool = True
    monkeypatch.setattr(runtime.shutil, "disk_usage", lambda *args: SimpleNamespace(total=10 ** 12, free=10 ** 12))
    original = query._ordinal_components

    def malformed(verified):
        original(verified)
        raise query.ProjectionIntegrityError("fixture native integrity failure")

    monkeypatch.setattr(query, "_ordinal_components", malformed)
    case.forbid_writes()
    with pytest.raises(query.ProjectionIntegrityError, match="native integrity"):
        case.read()
    assert case.state.streams == 0 and case.state.native_closed == 1


def test_stream_checks_hash_and_size_at_eof_without_disk_copy(case):
    case.source.write_bytes(case.raw + b" ")
    case.forbid_writes()
    with pytest.raises(ValueError, match="full hash/size"):
        case.read()
    assert case.state.iterator_closed == 1 and not case.cache.exists()


@pytest.fixture
def sealed_reader(case):
    @contextlib.contextmanager
    def open_reader(raw, route, **overrides):
        entry = {"route_id": route, "path": case.source.name, "status": "complete",
            "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw), **overrides}
        manifest = runtime._canonical({"schema": "stock-data-publication-v1", "datasets": [entry]})
        case.source.write_bytes(raw)
        (case.central / "manifest.json").write_bytes(manifest)
        item = dict(case.item, artifact_descriptor=entry, parent_identity=hashlib.sha256(manifest).hexdigest())
        with sealed.PublishedSources([sealed.SourceSpec("manifest_json", case.central, "manifest.json",
                "shared_market_data")], row_cache_dir=case.cache) as sources:
            yield sources, item
    return open_reader


@pytest.mark.parametrize("layout", ["root", "multi", "empty_preferred", "no_matches", "global"])
def test_sealed_stream_single_parse_preserves_rows_order_and_binding(case, sealed_reader, monkeypatch, layout):
    route = "global_market_history" if layout == "global" else case.route
    payloads = {"root": case.rows, "multi": {"rows": [42], "unknown": [False], "records": case.rows,
        "data": case.rows[::-1]}, "empty_preferred": {"records": case.rows, "data": [], "rows": [42]},
        "no_matches": {"records": [case.rows[1], case.rows[-1]]}, "global": {"records": case.rows}}
    expected = {"root": [0, 2, 3, 4], "multi": [4, 3, 2, 0], "empty_preferred": [],
        "no_matches": [], "global": [0, 1, 2, 3, 4]}[layout]
    calls, original = [], sealed._JSONStream.rows

    def counted_rows(self, selected, found, payload_metadata, row_callback=None, *, array_scan=None):
        calls.append(selected)
        yield from original(self, selected, found, payload_metadata, row_callback, array_scan=array_scan)

    monkeypatch.setattr(sealed._JSONStream, "rows", counted_rows)
    case.forbid_writes()
    with sealed_reader(json.dumps(payloads[layout]).encode("utf-8"), route) as (sources, item):
        args = (item, route, case.stocks, case.start, case.end, case.cache)
        legacy = SimpleNamespace(iter_artifact_rows=sources.iter_artifact_rows)
        old_rows, old_binding = runtime._read_route(legacy, *args, read_only=True)
        assert len(calls) == 2
        calls.clear()
        rows, binding = runtime._read_route(sources, *args, read_only=True)
        assert calls == [None]
        assert rows == old_rows == [case.rows[index] for index in expected]
        assert binding == old_binding and take_plan(binding)["reader"] == "sealed_stream_fallback"
        assert sources._reader_owner.users == 0 and not sources.diagnostics
    assert not case.cache.exists()


@pytest.mark.parametrize(("raw", "overrides", "message"), [
    (b'{"data":[{"stock_id":"2330"}]}', {"size": 1}, "artifact size mismatch"),
    (b'{"data":[],"rows":[{"stock_id":"2330"}]}', {"record_count": 1}, "record count mismatch"),
    (b'{"data":[{"stock_id":"2330"}]} trailing', {}, "trailing JSON content"),
    (b'{"data":[{"stock_id":"2330"}],"rows":[{"x":0,"x":1}]}', {}, "duplicate JSON key"),
    (b'{"data":[{"stock_id":"2330"}],"other":[NaN]}', {}, "nonstandard JSON number"),
    (b'{"unknown":[{"stock_id":"2330"}]}', {}, "unsupported row payload"),
])
def test_sealed_stream_invalid_artifact_exposes_no_rows(case, sealed_reader, raw, overrides, message):
    route = "official_market_daily"
    with sealed_reader(raw, route, **overrides) as (sources, item):
        with pytest.raises(runtime.CandidateRuntimeError, match="ambiguous_or_missing"):
            runtime._read_only_stream(sources, item, route, case.stocks, case.start, case.end)
        assert message in sources.diagnostics[-1]
        assert not sources.descriptor()["artifacts"]


def test_sealed_stream_detects_same_size_same_mtime_tamper(case, sealed_reader):
    with sealed_reader(case.raw, case.route) as (sources, item):
        stamp = case.source.stat()
        changed = case.raw.replace(b"120", b"900", 1)
        assert changed != case.raw and len(changed) == len(case.raw)
        case.source.write_bytes(changed)
        os.utime(case.source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with pytest.raises(runtime.CandidateRuntimeError, match="ambiguous_or_missing"):
            runtime._read_only_stream(sources, item, case.route, case.stocks, case.start, case.end)
        assert "artifact hash mismatch" in sources.diagnostics[-1]


def test_sealed_stream_rechecks_file_identity_before_exposing_buffered_rows(case, sealed_reader):
    with sealed_reader(case.raw, case.route) as (sources, _):
        with contextlib.closing(sources.iter_filtered_artifact_rows(case.route, lambda row: True)) as artifacts:
            _, rows = next(artifacts)
        with contextlib.closing(rows):
            assert sources._reader_owner.users == 1
            replacement = case.central / "replacement.json"
            replacement.write_bytes(b"[]")
            replacement.replace(case.source)
            with pytest.raises(ValueError, match="artifact changed before parsing"):
                next(rows)
        assert sources._reader_owner.users == 0


@pytest.mark.parametrize("use_session", [False, True])
def test_sealed_stream_selected_non_object_keeps_predicate_error(case, sealed_reader, use_session):
    with sealed_reader(b'{"data":[{},42]}', case.route) as (sources, _):
        with (runtime.selected_read_session() if use_session else contextlib.nullcontext()):
            if use_session:
                _session_pin(sources)
            with pytest.raises(runtime.CandidateRuntimeError, match="\u975e\u7269\u4ef6"):
                _session_read(case, sources, case.route, case.start, case.end)
            if use_session:
                assert runtime._selected_session_bucket("sealed_stream_rows") == {}


def test_partitioned_sealed_stream_retains_original_reader(case, sealed_reader, monkeypatch):
    calls = []
    route = "official_market_daily"

    def partition_rows(root, ref, *, route_id=None):
        calls.append(route_id)
        assert root == case.central and ref["route_id"] == route
        yield from case.rows

    bridge = sealed.market_daily_reader
    monkeypatch.setattr(bridge, "physical_refs", lambda *args: [])
    monkeypatch.setattr(bridge, "iter_rows", partition_rows)
    with sealed_reader(b"partition fixture", route, body_format=bridge.BODY_FORMAT,
            record_count=len(case.rows)) as (sources, item):
        rows, binding = runtime._read_only_stream(sources, item, route, case.stocks, case.start, case.end)
        assert calls == [None, route]
        assert rows == case.expected and binding["reader"] == "sealed_stream_fallback"


def test_selected_read_session_nested_buckets_cleanup_even_in_copied_context():
    assert runtime._selected_session_bucket("rows") is None
    with pytest.raises(RuntimeError, match="fixture failure"):
        with runtime.selected_read_session():
            rows = runtime._selected_session_bucket("rows")
            pins = runtime._selected_session_bucket("pins")
            saved_context = contextvars.copy_context()
            rows["fixture"] = [1]
            with runtime.selected_read_session():
                assert runtime._selected_session_bucket("rows") is rows
                assert runtime._selected_session_bucket("pins") is pins and not pins
            raise RuntimeError("fixture failure")
    assert rows == pins == {}
    assert runtime._selected_session_bucket("rows") is None
    assert saved_context.run(runtime._selected_session_bucket, "rows") is None


def _session_read(case, sources, route, start, end, *, stocks=None, plan=None):
    item, = sources.projection_artifacts(route)
    return runtime._read_route(sources, item, route, case.stocks if stocks is None else stocks, start,
        end, case.cache, read_only=True, reader_plan=plan)


def _session_pin(sources):
    return sources.validate_pinned_context(sources.snapshot_descriptor())


@pytest.fixture
def real_partition(case):
    def build(route, *, unkeyed=False):
        bridge = sealed.market_daily_reader
        codec = bridge._codec()
        objects = case.central / "_objects"
        objects.mkdir()

        def store(raw, digest, size):
            path = objects / (digest + ".json")
            path.write_bytes(raw)
            return {"path": path.relative_to(case.central).as_posix(), "sha256": digest, "size": size}

        rows = [
            {"date": "2026-08-31", "stock_id": "2317", "close": 991},
            {"date": "2026-09-01", "stock_id": "2330", "close": 100, "details": {"marks": [1]}},
            {"date": "2026-09-01", "stock_id": "2317", "close": 880},
            {"date": "2026-10-01", "stock_id": "2330", "close": 120},
            {"date": "2026-10-01", "stock_id": "2317", "close": 990},
        ]
        if unkeyed:
            rows.append({"date": "2026-10-01", "close": 123})
        writer = codec.PartitionWriter(route, store)
        for row in rows:
            writer.row(row["date"], codec.canonical_row(row))
        descriptor = writer.finish()
        raw = codec.canonical_row(descriptor)
        entry = dict(store(raw, hashlib.sha256(raw).hexdigest(), len(raw)), route_id=route,
            body_format=bridge.BODY_FORMAT, status="complete", record_count=len(rows))
        (case.central / "manifest.json").write_bytes(runtime._canonical({
            "schema": "stock-data-publication-v1", "datasets": [entry]}))
        spec = sealed.SourceSpec("manifest_json", case.central, "manifest.json", "shared_market_data")
        narrow = ({"2330": "2026-09-01"}, {"2330": "2026-09-30"})
        wide = ({"2330": "2026-08-01"}, {"2330": "2026-10-23"})
        unselected_day = case.central / descriptor["days"][0]["ref"]["path"]
        physical_paths = {entry["path"], *(day["ref"]["path"] for day in descriptor["days"])}
        return SimpleNamespace(route=route, entry=entry, rows=rows, narrow=narrow, wide=wide,
            unselected_day=unselected_day, physical_paths=physical_paths, logical_sha256=descriptor["logical_sha256"],
            open=lambda: sealed.PublishedSources([spec], row_cache_dir=case.cache))

    return build


@contextlib.contextmanager
def _count_partition_session():
    import dis

    bridge = sealed.market_daily_reader
    read_code, verify_code = bridge.iter_rows.__code__, bridge.verify_selected_partition.__code__
    instructions = {instruction.offset: instruction.opname for instruction in dis.get_instructions(read_code)}
    counts = SimpleNamespace(parses=[], eof_rows=[], binds=[], verifies=[], before_proofs=[], full_proofs=[], events=[])
    active = {}
    previous = sys.getprofile()
    if previous is not None and not callable(previous):
        pytest.fail("cannot safely layer the partition observer over a native profiler")

    def observe(frame, event, arg):
        if previous is not None:
            previous(frame, event, arg)
        code = frame.f_code
        if code is read_code:
            if event == "call" and frame not in active:
                args = frame.f_locals
                entry = args[code.co_varnames[1]]
                route = args["route_id"] or entry["route_id"]
                assert route == entry["route_id"]
                assert all(args[key] is None for key in ("start_date", "end_date", "as_of", "parse_float"))
                counts.parses.append((route, entry["sha256"]))
                counts.events.append("decode")
                active[frame] = 0
            elif event == "return" and frame in active:
                # Generators also emit call/return on each resume/yield.
                opcode = instructions.get(frame.f_lasti)
                if opcode in ("YIELD_VALUE", "YIELD_FROM") and arg is not None:
                    active[frame] += 1
                else:
                    rows = active.pop(frame)
                    if opcode in ("RETURN_VALUE", "RETURN_CONST"):
                        counts.eof_rows.append(rows)
        elif code is verify_code and event in ("call", "return"):
            args = frame.f_locals
            before = args["before_decode"]
            if event == "call":
                entry = args[code.co_varnames[1]]
                claim = (args["route_id"], entry["sha256"])
                (counts.binds if before else counts.verifies).append(claim)
                counts.events.append("bind" if before else "hash")
            elif arg is not None:
                (counts.before_proofs if before else counts.full_proofs).append(arg)

    try:
        sys.setprofile(observe)
        yield counts
    finally:
        sys.setprofile(previous)
        active.clear()


@pytest.mark.parametrize("route", ["official_market_daily", "finmind_price_adj"])
def test_partition_session_reuses_only_verified_stock_rows_across_readers_and_periods(case, real_partition, route):
    partition = real_partition(route)
    with partition.open() as first, partition.open() as second:
        baseline_narrow = _session_read(case, first, route, *partition.narrow)
        baseline_wide = _session_read(case, second, route, *partition.wide)
    selected_rows = [row for row in partition.rows if row["stock_id"] == "2330"]
    assert baseline_narrow[0] == selected_rows[:1] and baseline_wide[0] == selected_rows
    narrow_plan = baseline_narrow[1]["_selected_read_plan"]
    wide_plan = baseline_wide[1]["_selected_read_plan"]
    assert narrow_plan["predicate"] != wide_plan["predicate"]

    claim = (route, partition.entry["sha256"])
    case.forbid_writes()
    with (_count_partition_session() as counts, runtime.selected_read_session(),
            partition.open() as first, partition.open() as second):
        _session_pin(first)
        _session_pin(second)
        narrow = _session_read(case, first, route, *partition.narrow, plan=narrow_plan)
        assert narrow == baseline_narrow
        narrow[0][0]["details"]["marks"].append(99)
        assert counts.events == ["bind", "decode", "hash"]
        (_, receipt), = runtime._selected_session_bucket("sealed_stream_rows").values()
        before, = counts.before_proofs
        full, = counts.full_proofs
        assert before.bytes_verified is False and full.bytes_verified is True
        assert before == full == receipt.partition_proof
        assert receipt.partition_proof.bytes_verified is True
        assert full.logical_sha256 == partition.logical_sha256 and full.row_count == len(partition.rows)
        assert {record[0] for record in full.physical} == partition.physical_paths
        assert receipt.count == len(partition.rows)
        assert all(type(row) is sealed._SelectedPartitionObject for row in receipt.rows)
        thawed = [sealed._thaw_selected_partition_row(row) for row in receipt.rows]
        assert thawed == selected_rows
        details = dict(receipt.rows[0].items)["details"]
        assert type(details) is sealed._SelectedPartitionObject
        assert type(dict(details.items)["marks"]) is sealed._SelectedPartitionArray
        with pytest.raises(runtime.CandidateRuntimeError, match="read_plan_route_or_predicate_mismatch"):
            _session_read(case, second, route, *partition.wide, plan=narrow_plan)
        assert counts.events == ["bind", "decode", "hash"]
        assert _session_read(case, second, route, *partition.wide, plan=wide_plan) == baseline_wide
        assert _session_read(case, first, route, *partition.narrow, plan=narrow_plan) == baseline_narrow
        assert counts.parses == [claim] and counts.eof_rows == [len(partition.rows)]
        assert counts.binds == [claim] and counts.verifies == [claim] * 3
        assert counts.events == ["bind", "decode", "hash", "hash", "hash"]
        assert len(counts.full_proofs) == 3 and all(proof.bytes_verified for proof in counts.full_proofs)
    assert not case.cache.exists()


@pytest.mark.parametrize("replay", [False, True])
def test_partition_session_rejects_same_size_mtime_tamper_and_discards_receipt(case, real_partition, replay):
    route = "official_market_daily"
    partition = real_partition(route)
    path = partition.unselected_day
    old, stamp = path.read_bytes(), path.stat()
    changed = old.replace(b"991", b"992", 1)
    assert len(changed) == len(old) and changed != old
    case.forbid_writes()
    with _count_partition_session() as counts, runtime.selected_read_session():
        if replay:
            with partition.open() as first:
                _session_pin(first)
                _session_read(case, first, route, *partition.narrow)
            assert runtime._selected_session_bucket("sealed_stream_rows")
        before_event = len(counts.events)
        with partition.open() as damaged:
            _session_pin(damaged)
            path.write_bytes(changed)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            assert (path.stat().st_size, path.stat().st_mtime_ns) == (stamp.st_size, stamp.st_mtime_ns)
            with pytest.raises(ValueError):
                _session_read(case, damaged, route, *partition.narrow)
        assert runtime._selected_session_bucket("sealed_stream_rows") == {}
        if replay:
            assert counts.events[before_event:] == ["hash"] and len(counts.full_proofs) == 1
        else:
            assert not counts.eof_rows and not counts.full_proofs
        path.write_bytes(old)
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        after_failure = len(counts.parses)
        with partition.open() as restored:
            _session_pin(restored)
            rows, _ = _session_read(case, restored, route, *partition.narrow)
        assert rows == [partition.rows[1]] and len(counts.parses) == after_failure + 1
    assert not case.cache.exists()


def test_partition_session_preserves_unkeyed_output_without_publishing_a_stock_receipt(case, real_partition):
    route = "finmind_price_adj"
    partition = real_partition(route, unkeyed=True)
    with partition.open() as baseline:
        expected = _session_read(case, baseline, route, *partition.wide)
    assert expected[0][-1] == partition.rows[-1]
    case.forbid_writes()
    with (_count_partition_session() as counts, runtime.selected_read_session(),
            partition.open() as first, partition.open() as second):
        for sources in (first, second):
            _session_pin(sources)
            assert _session_read(case, sources, route, *partition.wide) == expected
            assert runtime._selected_session_bucket("sealed_stream_rows") == {}
    assert counts.eof_rows == [len(partition.rows)] * 2
    assert counts.events == ["bind", "decode", "hash"] * 2


@pytest.mark.parametrize("member", ["iter_rows", "verify_selected_partition"])
def test_partition_session_key_refuses_mismatched_route_format_and_engine(
        case, real_partition, monkeypatch, member):
    route = "official_market_daily"
    partition = real_partition(route)
    bridge = sealed.market_daily_reader
    original = getattr(bridge, member)
    with runtime.selected_read_session(), partition.open() as sources:
        item, = sources.projection_artifacts(route)
        args = (case.stocks, *partition.narrow)
        bucket, key, bounds, previous = runtime._selected_stream_request(sources, item, route, *args)
        assert bounds == (None, None) and previous is None
        marker = object()
        bucket[key] = (bounds, marker)
        assert runtime._selected_stream_request(sources, item, "finmind_price_adj", *args) is None
        bad = dict(item, artifact_descriptor=dict(item["artifact_descriptor"], body_format="unknown"))
        assert runtime._selected_stream_request(sources, bad, route, *args) is None
        monkeypatch.setattr(bridge, member, lambda *a, **k: original(*a, **k))
        _, new_key, _, previous = runtime._selected_stream_request(sources, item, route, *args)
        assert key != new_key and previous is None


@pytest.mark.parametrize("global_route", [False, True])
def test_session_reuses_verified_raw_rows_across_readers_and_periods(case, sealed_reader, monkeypatch, global_route):
    route = "global_market_history" if global_route else case.route
    case.rows[0]["nested"] = {"marks": [1]}
    raw = runtime._canonical({"records": case.rows})
    calls, verified, parse, verify = [], [], sealed._JSONStream.rows, sealed._verify_file

    def counted_rows(self, selected, found, metadata, row_callback=None, *, array_scan=None):
        calls.append(selected)
        yield from parse(self, selected, found, metadata, row_callback, array_scan=array_scan)

    def counted_verify(root, ref, **kwargs):
        verified.append(ref.get("path", ref.get("ref")))
        return verify(root, ref, **kwargs)

    monkeypatch.setattr(sealed._JSONStream, "rows", counted_rows)
    monkeypatch.setattr(sealed, "_verify_file", counted_verify)
    monkeypatch.setattr(sealed, "_write_row_cache", lambda *a, **k: pytest.fail("unexpected persistent row cache"))
    case.forbid_writes()
    wide = (case.start, case.end)
    narrow = ("2026-09-01", "2026-09-30")
    first, second = (wide, narrow) if global_route else (narrow, wide)
    spec = sealed.SourceSpec("manifest_json", case.central, "manifest.json", "shared_market_data")

    with sealed_reader(raw, route) as (source, _):
        baseline = [_session_read(case, source, route, *window) for window in (first, second)]
        calls.clear()
        with runtime.selected_read_session():
            _session_pin(source)
            got = _session_read(case, source, route, *first)
            assert got == baseline[0]
            got[0][0]["nested"]["marks"].append(99)
            with sealed.PublishedSources([spec]) as another, runtime.selected_read_session():
                _session_pin(another)
                assert _session_read(case, another, route, *second) == baseline[1]
                assert _session_read(case, another, route, *first,
                    plan=baseline[0][1]["_selected_read_plan"]) == baseline[0]
            assert calls == [None] and verified == [case.source.name, case.source.name]
        with runtime.selected_read_session():
            _session_pin(source)
            assert _session_read(case, source, route, *second) == baseline[1]
        assert calls == [None, None]
    assert not case.cache.exists()


@pytest.mark.parametrize("global_route", [False, True])
def test_session_stream_predicates_keep_aliases_boundaries_and_plan(case, sealed_reader, monkeypatch, global_route):
    route = "global_market_history" if global_route else case.route
    source_rows = [
        {"stock_id": 2330, "date": "unknown", "observation_date": "2026-09-01", "mark": 1},
        {"stock_id": None, "data_id": "2317", "date": "2026-09-30", "mark": 2},
        {"data_id": "2330", "code": "2317", "date": "2026-09-30", "mark": 3},
        {"code": "2330", "report_date": "2026-10-01", "mark": 4},
        {"stock_id": "2317", "data_id": "2330", "date": "2026-09-15", "mark": 5},
        {"mark": 6},
        {"code": "", "date": "2026-09-30", "mark": 7},
        {"stock_id": "2330", "date": "2026-08-31", "observation_date": "2026-09-30", "mark": 8},
    ]
    start, end = "2026-09-01", "2026-09-30"
    if not global_route:
        start, end = {"2330": start}, {"2330": end}
    original_day = runtime._day
    original_read = sealed.PublishedSources.iter_selected_session_artifact_rows
    day_calls, collected, checked = [], [], []

    def counted_day(value):
        day_calls.append(value)
        return original_day(value)

    def traced_read(self, route, selected, *, item, collect, reusable, captured):
        def trace(predicate, log):
            def wrapped(row):
                before = len(day_calls)
                matches = predicate(row)
                log.append((row["mark"], tuple(day_calls[before:])))
                return matches
            return wrapped
        return original_read(self, route, trace(selected, checked), item=item,
            collect=trace(collect, collected), reusable=reusable, captured=captured)

    monkeypatch.setattr(runtime, "_day", counted_day)
    monkeypatch.setattr(sealed.PublishedSources, "iter_selected_session_artifact_rows", traced_read)
    case.forbid_writes()
    with sealed_reader(runtime._canonical({"data": source_rows}), route) as (source, _):
        baseline = _session_read(case, source, route, start, end)
        expected = [1, 2, 3, 5, 6, 7] if global_route else [1, 2, 3, 6]
        assert [row["mark"] for row in baseline[0]] == expected
        with runtime.selected_read_session():
            _session_pin(source)
            actual = _session_read(case, source, route, start, end)
            plan = actual[1]["_selected_read_plan"]
            assert actual == baseline and plan["reader"] == "sealed_stream_fallback"
            assert _session_read(case, source, route, start, end, plan=plan) == baseline

    first_valid_date = (1, ("unknown", "2026-09-01"))
    assert first_valid_date in checked
    if global_route:
        assert first_valid_date in collected
    else:
        assert collected and all(not calls for _, calls in collected)
    assert not case.cache.exists()


@pytest.mark.parametrize("start", [{}, {"2330": None, "2317": "2026-09-01"}, {"2317": "2026-09-01"}])
def test_session_stream_filter_leaves_non_singleton_bounds_to_original_predicate(start):
    fallback = object()
    assert runtime._selected_stream_filter(fallback, "2330", True, start, None) is fallback


def test_session_artifact_same_size_mtime_tamper_is_not_reused(case, sealed_reader):
    with sealed_reader(case.raw, case.route) as (source, _), runtime.selected_read_session():
        _session_pin(source)
        _session_read(case, source, case.route, case.start, case.end)
        stamp = case.source.stat()
        changed = case.raw.replace(b"120", b"900", 1)
        assert len(changed) == len(case.raw) and changed != case.raw
        case.source.write_bytes(changed)
        os.utime(case.source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with pytest.raises(runtime.CandidateRuntimeError, match="ambiguous_or_missing"):
            _session_read(case, source, case.route, case.start, case.end)
        assert "artifact hash mismatch" in source.diagnostics[-1]
        assert runtime._selected_session_bucket("sealed_stream_rows") == {}


def test_session_global_outside_coverage_reparses_and_failed_plan_does_not_publish(case, sealed_reader, monkeypatch):
    parse, calls = sealed._JSONStream.rows, []

    def counted(*args, **kwargs):
        calls.append(1)
        yield from parse(*args, **kwargs)

    route = "global_market_history"
    monkeypatch.setattr(sealed._JSONStream, "rows", counted)
    with sealed_reader(case.raw, route) as (source, _), runtime.selected_read_session():
        _session_pin(source)
        narrow = _session_read(case, source, route, "2026-09-01", case.end)
        wide = _session_read(case, source, route, case.start, case.end)
        assert len(wide[0]) > len(narrow[0]) and len(calls) == 2
        bad_plan = dict(wide[1]["_selected_read_plan"], binding_sha256="0" * 64)
        with pytest.raises(runtime.CandidateRuntimeError, match="read_plan_evidence_mismatch"):
            _session_read(case, source, route, case.start, case.end, plan=bad_plan)
        assert len(calls) == 2 and runtime._selected_session_bucket("sealed_stream_rows") == {}


def test_session_does_not_override_a_new_native_reader_or_reuse_after_parser_change(case, sealed_reader, monkeypatch):
    parse, calls = sealed._JSONStream.rows, []

    def counted(*args, **kwargs):
        calls.append(1)
        yield from parse(*args, **kwargs)

    monkeypatch.setattr(sealed._JSONStream, "rows", counted)
    with sealed_reader(case.raw, case.route) as (source, _), runtime.selected_read_session():
        _session_pin(source)
        expected, original = _session_read(case, source, case.route, case.start, case.end)
        case.seed_native()
        rows, native = _session_read(case, source, case.route, case.start, case.end)
        assert rows == expected and native["reader"] == "sealed_projection" and len(calls) == 1
        predicate = runtime._row_selected
        monkeypatch.setattr(runtime, "_row_selected", lambda *args: predicate(*args))
        repeated = _session_read(case, source, case.route, case.start, case.end, plan=original["_selected_read_plan"])
        assert repeated == (expected, original) and len(calls) == 2


@pytest.fixture
def bound_pin(case, monkeypatch):
    root = case.central.resolve()
    monkeypatch.setattr(sealed, "_CANONICAL_SHARED_MARKET_DATA_ROOT", root)
    entry = dict(case.item["artifact_descriptor"], route_id=case.route)
    raw = runtime._canonical({"schema": sealed.PUBLICATION_SCHEMA_V1, "datasets": [entry]})
    digest = hashlib.sha256(raw).hexdigest()
    path = root / sealed.PUBLICATION_ARCHIVE_DIRNAME / (digest + ".json")
    path.parent.mkdir()
    path.write_bytes(raw)
    calls = []
    original = sealed._stream_pin_document

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(sealed, "_stream_pin_document", counted)

    def binding():
        state = dict(source_id="shared_market_data", kind="manifest_json", snapshot_id=digest, index=0,
            root=root, identity={"manifest_sha256": digest, "manifest_path": str(path)}, errors={},
            entries={case.route: [(copy.deepcopy(entry), copy.deepcopy(entry))]})
        return sealed._ManifestPinBinding(state, {})

    return SimpleNamespace(path=path, raw=raw, root=root, digest=digest, calls=calls, binding=binding)


@pytest.mark.parametrize("change", ["entry", "ref", "errors", "identity", "file"])
def test_bound_pin_session_only_skips_parse_for_same_actual_binding(bound_pin, case, change):
    pin = bound_pin
    with runtime.selected_read_session():
        assert sealed._verify_pin_file(pin.path, pin.digest, pin.binding(), pin.root) == len(pin.raw)
        assert sealed._verify_pin_file(pin.path, pin.digest, pin.binding(), pin.root) == len(pin.raw)
        assert len(pin.calls) == 1
        binding = pin.binding()
        ref, entry = binding.state["entries"][case.route][0]
        if change == "entry":
            entry["status"] = "failed"
        elif change == "ref":
            ref["size"] += 1
        elif change == "errors":
            binding.pinned_errors[case.route] = "fixture changed error"
        elif change == "identity":
            binding.state["identity"]["producer_id"] = "fixture changed authority"
        else:
            stamp = pin.path.stat()
            changed = pin.raw.replace(b"complete", b"tampered", 1)
            assert changed != pin.raw and len(changed) == len(pin.raw)
            pin.path.write_bytes(changed)
            os.utime(pin.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        with pytest.raises(ValueError, match="pin_(?:binding|hash)_mismatch"):
            sealed._verify_pin_file(pin.path, pin.digest, binding, pin.root)
        assert len(pin.calls) == 2 and not runtime._selected_session_bucket("bound_manifest_pins")


def test_bound_pin_session_excludes_mutable_paths_custom_bindings_and_separate_jobs(bound_pin, tmp_path):
    pin = bound_pin
    mutable = tmp_path / "current.json"
    mutable.write_bytes(pin.raw)
    for _ in range(2):
        with runtime.selected_read_session():
            sealed._verify_pin_file(pin.path, pin.digest, pin.binding(), pin.root)
            sealed._verify_pin_file(mutable, pin.digest, pin.binding(), pin.root)
            sealed._verify_pin_file(pin.path, pin.digest, None, pin.root)
    assert len(pin.calls) == 6


def test_json_stream_large_value_batches_growth_and_keeps_chunk_boundaries(monkeypatch):
    monkeypatch.setattr(sealed, "_CHUNK_SIZE", 7)
    raw = ('[{"text":"' + '\u53f0\\u0061' * 1000 + '","number":1.25e-8},-12.50e+2] \r\n').encode("utf-8")
    stream = sealed._JSONStream(io.BytesIO(raw))
    calls, fill = [], stream.fill

    def counted_fill(*args):
        calls.append(args)
        return fill(*args)

    monkeypatch.setattr(stream, "fill", counted_fill)
    assert list(stream.rows("root", set(), {})) == json.loads(raw)
    assert len(calls) < 40 and stream.eof


@pytest.mark.parametrize(("tail", "message"), [(b'"', "invalid or truncated JSON value"),
    (b'\xe8\x87', "unexpected end of data"), (b'","same":0,"same":1}]', "duplicate JSON key")])
def test_json_stream_large_value_keeps_strict_eof_errors(monkeypatch, tail, message):
    monkeypatch.setattr(sealed, "_CHUNK_SIZE", 7)
    raw = b'[{"text":"' + b'x' * 1024 + tail
    with pytest.raises(ValueError, match=message):
        list(sealed._JSONStream(io.BytesIO(raw)).rows("root", set(), {}))


def test_predict_payloads_cleans_once_and_hashes_exact_legacy_canonical_bytes(monkeypatch):
    import pandas as pd

    source_manifest = [{"route": "fixture", "value": {7: (float("nan"), "\u53f0")}}]
    inputs = {"prepared": {}, "records": [{"stock_id": "2330", "market": "TWSE"}],
        "asof_by_market": {"TWSE": "2026-09-30"}, "market_sessions": {"TWSE": ["2026-10-01"]},
        "snapshot": {"published_at": pd.Timestamp("2026-09-30")}, "source_manifest": source_manifest,
        "panel": pd.DataFrame(columns=["stock_id"]), "data_quality_assessments": []}
    candidate = SimpleNamespace(predict_candidate=lambda *args: pd.DataFrame())
    original_import = runtime.importlib.import_module
    monkeypatch.setattr(runtime.importlib, "import_module", lambda name, *args, **kwargs:
        candidate if name == "stock_daily_candidate_model" else original_import(name, *args, **kwargs))
    monkeypatch.setattr(runtime, "_model_binding", lambda *args: {"sha256": "fixture"})
    monkeypatch.setattr(runtime, "_feature_limitations", lambda *args: ([], {}))
    for name in ("_feature_values", "_stock_context", "_horizon_metrics"):
        monkeypatch.setattr(runtime, name, lambda *args: {})
    cleaned, original_clean = [], runtime._clean

    def counted_clean(value):
        if isinstance(value, dict) and value.get("schema") == runtime.REPORT_SCHEMA:
            cleaned.append(value)
        return original_clean(value)

    with monkeypatch.context() as patch:
        patch.setattr(runtime, "_clean", counted_clean)
        payloads = runtime._predict_payloads({}, None, inputs, [1, 5], expected_model_sha256="fixture")
    assert len(cleaned) == len(payloads) == 2
    for payload in payloads:
        unsigned = {key: value for key, value in payload.items() if key != "runtime_payload_sha256"}
        legacy = json.dumps(original_clean(unsigned), ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False).encode("utf-8")
        assert payload["runtime_payload_sha256"] == hashlib.sha256(legacy).hexdigest()
    payloads[0]["source_manifest"][0]["value"]["7"].append("changed")
    assert payloads[1]["source_manifest"][0]["value"]["7"] == [None, "\u53f0"]
    assert isinstance(source_manifest[0]["value"][7], tuple)


def test_legacy_cache_plan_keeps_binding_and_missing_reference_fails_without_rebuild(case):
    case.seed_cache()
    args = (case.cache, runtime._cache_identity(case.item, case.route),
        runtime._query_scope(case.route, case.stocks, case.start, case.end),
        case.route, case.stocks, case.start, case.end)
    _, original = runtime._read_consumer_cache(*args)
    plan = runtime.read_plan_from_manifest(case.manifest(original), case.cache, case.head)
    case.forbid_writes()
    rows, binding = case.read(plan["routes"][case.route], legacy=True,
        legacy_binding=plan["legacy_bindings"][case.route])
    assert rows == case.expected and take_plan(binding) == plan["routes"][case.route] and binding == original
    Path(original["cache_manifest_path"]).unlink()
    with pytest.raises((OSError, ValueError)):
        runtime.read_plan_from_manifest(case.manifest(original), case.cache, case.head)
    assert case.state.native_calls == case.state.streams == 0


def test_default_runtime_read_route_still_saves_cache_and_keeps_old_projection_failure(case, monkeypatch):
    saved = []
    monkeypatch.setattr(runtime, "_read_consumer_cache", lambda *args: None)
    monkeypatch.setattr(runtime, "_save_consumer_cache", lambda *args: saved.append(args) or {"fixture": True})
    with pytest.raises(runtime.CandidateProjectionNotReady):
        runtime._read_route(None, case.item, case.route, case.stocks, case.start, case.end, case.cache)
    case.seed_native()
    rows, binding = runtime._read_route(None, case.item, case.route, case.stocks, case.start, case.end, case.cache)
    assert rows == case.expected and len(saved) == 1 and binding["consumer_cache"] == {"fixture": True}
    assert "read_plan_policy" not in binding and "_selected_read_plan" not in binding


@pytest.mark.parametrize("field", ["integrity_sha256", "head_sha256", "cache_root", "schema", "storage_policy", "routes"])
def test_sealed_plan_rejects_invalid_shape_scope_or_digest(case, field):
    _, binding = case.read()
    plan = runtime._empty_read_plan(case.cache, case.head)
    plan["routes"][case.route] = take_plan(binding)
    plan = runtime._seal_read_plan(plan)
    plan[field] = {} if field == "routes" else "invalid"
    with pytest.raises(ValueError, match="read_plan"):
        runtime._check_read_plan(plan, case.cache, case.head, [case.route])


def test_filtered_rows_frames_availability_and_fixture_prediction_are_equivalent(case):
    streamed, _ = case.read()
    case.seed_native()
    native, _ = case.read()
    case.seed_cache()
    cached, _ = case.read()
    assert streamed == native == cached == case.expected
    frames = [runtime._normalise_frame(rows) for rows in (streamed, native, cached)]
    for frame in frames[1:]:
        assert frame.equals(frames[0])
    # Same raw input/PIT columns and order must reach the frozen feature/predict layers.
    assert "available_time" in frames[0] and frames[0]["revenue"].sum() == frames[1]["revenue"].sum()
    expected = [runtime._availability({"route_id": case.route, "usage": "used", "reason_zh": "fixture"},
        case.item, frame, {}, case.stocks) for frame in frames]
    assert expected[0] == expected[1] == expected[2]


@pytest.fixture
def loader(case, monkeypatch):
    import pandas as pd

    plan = [{"route_id": route, "usage": usage, "name_zh": route, "reason_zh": "fixture"}
        for route, usage in ((case.route, "used"), ("official_calendar", "context-only"),
            ("finmind_stock_info", "context-only"), ("finmind_dividend", "used"),
            ("finmind_gold_price", "not-selected"))]
    context = {"sources": case.Sources(), "current_identity": {"records": [
        {"stock_id": "2330", "stock_name": "Fixture", "market": "TWSE"}], "binding": {"fixture": "identity"}},
        "asof_by_market": {"TWSE": case.end}, "market_sessions": {"TWSE": ["2025-04-23", case.end]},
        "calendar_evidence": {"calendar_verified_by_market": {"TWSE": True}},
        "application_scope": {"binding": {"fixture": "retention"}, "capture_binding": {"fixture": "capture"}}}

    def build(panel, axes, **kwargs):
        frame = kwargs["source_frames"].get(case.route, pd.DataFrame())
        return {"metadata": {"feature_schema": runtime.FEATURE_SCHEMA,
                "source_manifest": copy.deepcopy(kwargs["source_manifest"])},
            "fixture_feature_values": frame.to_json(orient="split", date_format="iso")}

    features = SimpleNamespace(build_candidate_features=build)
    original_import = runtime.importlib.import_module
    monkeypatch.setattr(runtime.importlib, "import_module", lambda name, *args, **kwargs:
        features if name == "stock_daily_feature_catalog" else original_import(name, *args, **kwargs))
    monkeypatch.setattr(runtime, "_source_plan", lambda *args: copy.deepcopy(plan))
    monkeypatch.setattr(runtime, "_price_panel", lambda *args: (pd.DataFrame(), [{"status": "complete"}]))

    def load(**kwargs):
        return runtime.load_candidate_inputs(case.stocks, context=context, cache_dir=case.cache,
            horizons=(63,), **kwargs)

    return SimpleNamespace(load=load, context=context, plan=plan, features=features)


@pytest.mark.parametrize("flags", [{"read_only": True}, {"persist_cache": False}])
def test_loader_read_only_never_prunes_and_reproduces_context_missing_and_unselected_routes(case, loader, flags):
    case.forbid_writes()
    produced = loader.load(**flags)
    case.seed_native()
    checked = loader.load(read_plan=produced["read_plan"], **flags)
    assert checked["read_plan"] == produced["read_plan"]
    assert checked["source_manifest"] == produced["source_manifest"]
    assert checked["prepared"] == produced["prepared"] and checked["snapshot"] == produced["snapshot"]
    assert set(produced["read_plan"]["routes"]) == {entry["route_id"] for entry in loader.plan}
    assert produced["read_plan"]["routes"]["official_calendar"]["reader"] == "verified_context"
    assert produced["read_plan"]["routes"]["finmind_dividend"]["reader"] == "missing"
    assert produced["read_plan"]["routes"]["finmind_gold_price"]["reader"] == "not-selected"
    assert "consumer_cache_cleanup" not in produced["snapshot"] and not case.cache.exists()
    assert case.state.native_calls == 0 and case.state.exhausted == 2


def test_loader_default_still_persists_and_prunes_but_read_only_features_and_window_are_equal(case, loader, monkeypatch):
    pruned = []
    monkeypatch.setattr(runtime, "_prune_after_cache_build", lambda *args: pruned.append(args) or {"fixture": True})
    original = loader.load(allow_full_scan=True)
    assert case.cache.exists() and len(pruned) == 1
    assert original["snapshot"]["consumer_cache_cleanup"] == {"fixture": True}
    before = cache_contents(case.cache)
    case.forbid_writes()
    readonly = loader.load(read_only=True)
    assert readonly["prepared"]["fixture_feature_values"] == original["prepared"]["fixture_feature_values"]
    assert readonly["snapshot"]["window_by_market"] == original["snapshot"]["window_by_market"]
    assert readonly["source_frames"][case.route].equals(original["source_frames"][case.route])
    assert readonly["source_frames"][case.route]["available_time"].equals(
        original["source_frames"][case.route]["available_time"])
    assert cache_contents(case.cache) == before and len(pruned) == 1


def test_legacy_optional_not_ready_is_preserved_when_an_index_appears(case, loader):
    original = loader.load()
    baseline_native_calls = case.state.native_calls
    assert baseline_native_calls == 1
    legacy = runtime.read_plan_from_manifest(original["source_manifest"], case.cache, case.head)
    assert legacy["routes"][case.route]["reader"] == "not_ready"
    case.seed_native()
    before = cache_contents(case.root)
    case.forbid_writes()
    reproduced = loader.load(read_only=True, read_plan=legacy)
    assert reproduced["source_manifest"] == original["source_manifest"]
    assert reproduced["prepared"]["fixture_feature_values"] == original["prepared"]["fixture_feature_values"]
    assert case.state.native_calls == baseline_native_calls and case.state.streams == 0
    assert cache_contents(case.root) == before


@pytest.mark.parametrize("flags", [{"consumer_id": "other", "read_only": True},
    {"read_only": "yes"}, {"persist_cache": None}, {"read_plan": {}}])
def test_read_only_flags_are_single_consumer_and_explicit(case, loader, flags):
    with pytest.raises(ValueError, match="read_only"):
        loader.load(**flags)
    assert not case.cache.exists()


def validator_fixture(case, monkeypatch, *, legacy=False, reader="stream"):
    if reader == "cache":
        case.seed_cache()
    elif reader == "native":
        case.seed_native()
    if legacy:
        _, binding = runtime._read_route(case.Sources(), case.item, case.route, case.stocks,
            case.start, case.end, case.cache, allow_full_scan=True)
        plan = None
    else:
        _, binding = case.read()
        plan = runtime._empty_read_plan(case.cache, case.head)
        plan["routes"][case.route] = take_plan(binding)
        plan = runtime._seal_read_plan(plan)
    deployment = {"schema": selected.DEPLOYMENT_SCHEMA, "cache_dir": str(case.cache), "model_sha256": "d" * 64}
    payload = {"schema": selected.REPORT_SCHEMA, "language": "zh-TW", "research_only": False,
        "promotion": True, "deployment_status": "active", "deployment_binding": deployment,
        "stock": {"stock_id": "2330"}, "horizon_sessions": 63, "inference_horizons": [63],
        "snapshot_binding": {"head_sha256": case.head, "snapshot_fingerprint": "c" * 64},
        "prediction": {"expected_return": 0.015, "prob_up": 0.6}, "feature_values": [120, 100],
        "source_manifest": case.manifest(binding), "limitations": []}
    if not legacy:
        payload.update(storage_policy=selected.READ_ONLY_STORAGE_POLICY, read_plan=plan)
    # The report carries no h63_xs block, so the job pins H63 as an explicit legacy display.
    monkeypatch.setattr(selected, "_OVERLAY_ROOTS", {"63": case.root.resolve() / "h63"})
    job = {"schema": "single-stock-selected-runtime-binding-v1", "deployment_binding": deployment,
        "head_sha256": case.head, "snapshot_fingerprint": "c" * 64,
        selected.OVERLAY_SOURCES_KEY: selected.pin_selected_overlay_sources(h63_source="legacy")}
    if not legacy:
        job["storage_policy"] = selected.READ_ONLY_STORAGE_POLICY
    observed = SimpleNamespace(inferences=0, receipts=0, bindings=0, fail=False, changed=False)

    def validate_binding(value):
        assert value == deployment
        observed.bindings += 1
        return copy.deepcopy(value)

    def receipt(value):
        assert value == deployment
        observed.receipts += 1

    def inference(stock, current, horizons, cache, head, *, read_only, read_plan):
        observed.inferences += 1
        assert read_only is True and read_plan["legacy"] is legacy
        assert stock == "2330" and current == deployment and horizons == (63,) and head == case.head
        runtime._check_read_plan(read_plan, cache, head, [case.route])
        _, actual = case.read(read_plan["routes"][case.route], legacy=legacy,
            legacy_binding=read_plan.get("legacy_bindings", {}).get(case.route))
        actual_plan = take_plan(actual)
        assert actual_plan == read_plan["routes"][case.route]
        if observed.fail:
            raise RuntimeError("fixture inference failure")
        expected = copy.deepcopy(payload)
        expected["source_manifest"] = case.manifest(actual)
        if observed.changed:
            expected["prediction"]["prob_up"] = 0.9
        return [expected]

    monkeypatch.setattr(selected, "_validate_binding", validate_binding)
    monkeypatch.setattr(selected, "_validate_receipt", receipt)
    monkeypatch.setattr(selected, "_inference", inference)
    report = SimpleNamespace(build_report_sections=lambda value: [], _digest=selected._digest,
        _validate_sidecar_payload=lambda *args: None, _inspect_structure=lambda *args: {"fixture_only": True})
    raw = b"%PDF-1.4\nOffline read-only validator fixture.\n%%EOF\n"

    def validate():
        payload["runtime_payload_sha256"] = selected._digest(
            {key: value for key, value in payload.items() if key != "runtime_payload_sha256"})
        bundle = {"payload": copy.deepcopy(payload), "sections": [], "sections_sha256": selected._digest([]),
            "pdf": {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}}
        return selected._validate_selected_report(bundle, raw, stock_id="2330", horizon=63,
            expected_runtime_binding=job, require_active=True, report=report)

    return SimpleNamespace(payload=payload, plan=plan, validate=validate, observed=observed, job=job)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("reader", ["stream", "native", "cache"])
def test_selected_new_and_old_validation_are_read_only_and_independently_reproduce(case, monkeypatch, legacy, reader):
    fixture = validator_fixture(case, monkeypatch, legacy=legacy, reader=reader)
    before = cache_contents(case.root)
    initial = (case.state.streams, case.state.native_calls)
    case.forbid_writes()
    first, second = fixture.validate(), fixture.validate()
    assert first["valid"] is True, first.get("errors")
    assert second == first and fixture.observed.inferences == fixture.observed.receipts == fixture.observed.bindings == 2
    assert cache_contents(case.root) == before
    assert case.state.streams - initial[0] == (2 if reader == "stream" else 0)
    assert case.state.native_calls - initial[1] == (2 if reader == "native" else 0)
    if fixture.plan is not None:
        assert "artifact_descriptor" not in json.dumps(fixture.plan)
        assert "consumer_cache" not in fixture.payload["source_manifest"][0]["query_binding"]


@pytest.mark.parametrize("change", ["unknown", "null", "missing", "full_downgrade", "legacy_plan", "bad_hash"])
def test_selected_policy_or_plan_cannot_be_unknown_or_downgraded(case, monkeypatch, change):
    fixture = validator_fixture(case, monkeypatch)
    payload = fixture.payload
    if change == "unknown":
        payload["storage_policy"] = "other-policy"
    elif change == "null":
        payload["storage_policy"] = None
    elif change in {"missing", "full_downgrade"}:
        payload.pop("storage_policy")
        payload.pop("read_plan")
        if change == "full_downgrade":
            payload["source_manifest"][0]["query_binding"].pop("read_plan_policy")
    elif change == "legacy_plan":
        payload["read_plan"]["legacy"] = True
    else:
        payload["read_plan"]["integrity_sha256"] = "0" * 64
    case.forbid_writes()
    result = fixture.validate()
    assert result["valid"] is False and result["prediction_reproduced"] is False
    assert fixture.observed.inferences == (1 if change == "bad_hash" else 0)


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("change", ["missing_cache", "inference_exception", "prediction"])
def test_selected_old_and_new_evidence_or_prediction_failure_never_builds_cache(case, monkeypatch, legacy, change):
    fixture = validator_fixture(case, monkeypatch, legacy=legacy, reader="cache")
    if change == "missing_cache":
        Path(fixture.payload["source_manifest"][0]["query_binding"]["cache_manifest_path"]).unlink()
    fixture.observed.fail = change == "inference_exception"
    fixture.observed.changed = change == "prediction"
    case.forbid_writes()
    result = fixture.validate()
    assert result["valid"] is False and result["prediction_reproduced"] is False
    assert case.state.streams == case.state.native_calls == 0
    fixture.observed.fail = fixture.observed.changed = False
    if change != "missing_cache":
        assert fixture.validate()["valid"] is True


@pytest.mark.parametrize("read_only", [False, True])
def test_selected_inference_keeps_frozen_model_feature_checks_and_passes_explicit_io_mode(case, monkeypatch, read_only):
    feature_path, model_path = case.root / "features.py", case.root / "model.json"
    feature_raw, model_raw = b"# immutable fixture feature source\n", b'{"fixture":"immutable model weights"}\n'
    feature_path.write_bytes(feature_raw)
    model_path.write_bytes(model_raw)
    plan = runtime._seal_read_plan(runtime._empty_read_plan(case.cache, case.head))
    binding = {"model_sha256": hashlib.sha256(model_raw).hexdigest()}
    model = {"metadata": {"runtime_input_contract": {"horizons": [63],
            "feature_module_sha256": hashlib.sha256(feature_raw).hexdigest(),
            "source_plan_by_horizon": {"63": []}}, "snapshot_binding": {"head_sha256": case.head}},
        "horizons": {"63": {"selected": {}}}}
    report_context = {"schema": selected.REPORT_CONTEXT_SCHEMA, "stock_id": "2330",
        "asof": "2026-10-16", "sources": [], "statuses": {}}
    original_import = selected.importlib.import_module

    def import_fixture(name, *args, **kwargs):
        if name == "stock_daily_feature_catalog":
            return SimpleNamespace(__file__=str(feature_path))
        if name == "stock_report_analysis":
            return SimpleNamespace(build_report_context=lambda *a, **k: report_context)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(selected.importlib, "import_module", import_fixture)
    observed = SimpleNamespace(models=0, features=0, inputs=[], predictions=0, phases=[])

    def load_model(current):
        assert current == binding and selected._file_sha(model_path) == binding["model_sha256"]
        assert observed.phases == (["data_check"] if use_progress else [])
        observed.models += 1
        return copy.deepcopy(model), model_path

    def load_inputs(ids, **kwargs):
        assert observed.phases == (["data_check", "data_prepare"] if use_progress else [])
        observed.inputs.append(copy.deepcopy(kwargs))
        assert ids == ["2330"]
        if read_only:
            assert kwargs["read_only"] is True and kwargs["persist_cache"] is False
            assert kwargs["read_plan"] == plan and kwargs["allow_full_scan"] is True
        else:
            assert not kwargs["allow_full_scan"] and not {"read_only", "persist_cache", "read_plan"} & kwargs.keys()
        return {"prepared": {}, "source_frames": {}, "source_manifest": [],
            "snapshot": {"head_sha256": case.head}, "read_plan": plan}

    def frozen(*args):
        assert observed.phases == (["data_check", "data_prepare"] if use_progress else [])
        observed.features += 1

    def predict(current, path, inputs, horizons, **kwargs):
        assert observed.phases == (["data_check", "data_prepare", "model"] if use_progress else [])
        assert current == model and path == model_path and horizons == (63,)
        assert kwargs["expected_model_sha256"] == binding["model_sha256"]
        observed.predictions += 1
        return [{"horizon_sessions": 63, "stock": {"stock_id": "2330"}, "asof": report_context["asof"],
            "feature_values": [120, 100], "prediction": {"expected_return": 0.015}}]

    monkeypatch.setattr(selected, "_load_model", load_model)
    monkeypatch.setattr(selected, "load_selected_context", lambda head, current:
        {"sources": case.Sources(), "current_identity": {"records": []}})
    monkeypatch.setattr(runtime, "_resolve_stocks", lambda *args: ["2330"])
    monkeypatch.setattr(runtime, "load_candidate_inputs", load_inputs)
    monkeypatch.setattr(runtime, "_apply_frozen_schema", frozen)
    monkeypatch.setattr(runtime, "_predict_payloads", predict)
    for use_progress in (False, True):
        payload = selected._inference("2330", binding, (63,), case.cache, case.head,
            read_only=read_only, read_plan=plan if read_only else None,
            progress_callback=observed.phases.append if use_progress else None)[0]
        assert payload["prediction"] == {"expected_return": 0.015} and payload["feature_values"] == [120, 100]
        assert payload["report_context"] == report_context
        if read_only:
            assert payload["storage_policy"] == "single-stock-read-only-inputs-v1" and payload["read_plan"] == plan
        else:
            assert "storage_policy" not in payload and "read_plan" not in payload
    assert observed.models == observed.features == observed.predictions == case.state.sources_closed == 2
    assert len(observed.inputs) == 2 and feature_path.read_bytes() == feature_raw and model_path.read_bytes() == model_raw


@pytest.mark.parametrize("legacy", [False, True])
def test_legacy_reference_descriptors_and_native_completion_are_not_optional(case, monkeypatch, legacy):
    case.seed_native()
    if legacy:
        _, original = runtime._read_route(case.Sources(), case.item, case.route, case.stocks,
            case.start, case.end, case.cache)
        plan = runtime.read_plan_from_manifest(case.manifest(original), case.cache, case.head)
        original["consumer_cache"]["manifest_size"] += 1
        entry = runtime._read_plan_entry(case.item, case.route,
            runtime._query_scope(case.route, case.stocks, case.start, case.end), original,
            plan["routes"][case.route]["files"])
        case.forbid_writes()
        with pytest.raises(ValueError, match="legacy_cache_reference"):
            case.read(entry, legacy=True, legacy_binding=original)
    else:
        _, binding = case.read()
        entry = take_plan(binding)
        (case.native_root / entry["files"]["complete"]["path"]).unlink()
        case.forbid_writes()
        with pytest.raises((OSError, ValueError)):
            case.read(entry)
    assert case.state.streams == 0

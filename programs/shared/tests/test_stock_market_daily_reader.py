"""Offline tests for the selected partition proof at the market-day bridge."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

SHARED = Path(__file__).resolve().parents[1]
if str(SHARED) not in sys.path:
    sys.path.insert(0, str(SHARED))

import stock_market_daily_reader as bridge


@pytest.fixture
def selected_partition_proof_case(tmp_path, monkeypatch):
    if not bridge._CODEC_FILE.is_file():
        pytest.skip("the approved Central partition codec source is unavailable")
    codec_file = tmp_path / "partition_codec.py"
    codec_file.write_bytes(bridge._CODEC_FILE.read_bytes())
    name = "_selected_partition_proof_test_codec_" + hashlib.sha256(str(codec_file).encode()).hexdigest()
    monkeypatch.setattr(bridge, "_CODEC_FILE", codec_file)
    monkeypatch.setattr(bridge, "_CODEC_NAME", name)
    monkeypatch.setattr(bridge, "_CODEC_ORIGIN", None)

    try:
        codec = bridge._codec()
        root = (tmp_path / "central").resolve()
        (root / "_objects").mkdir(parents=True)
        route = "finmind_price_adj"
        first, second = "2026-09-01", "2026-09-02"

        def store(raw, digest=None, size=None):
            digest = hashlib.sha256(raw).hexdigest() if digest is None else digest
            size = len(raw) if size is None else size
            path = f"_objects/{digest}.json"
            (root / path).write_bytes(raw)
            return dict(path=path, sha256=digest, size=size)

        original = [dict(stock_id=str(1200 + i), date=first, close=100 + i, padding="x" * 220)
                    for i in range(40)]
        lines = [codec.canonical_row(row) for row in original]
        inner = b",".join(lines)
        # The tail is outside the retained logical slice but inside the actual legacy object.
        tail = codec.canonical_row(dict(stock_id="9999", date=second, close=199, marker="SOURCE_TAIL"))
        legacy_ref = store(b"[" + inner + b"," + tail + b"]")
        old_writer = codec.PartitionWriter(route, store)
        old_writer.reference_day(first, legacy_ref, 1, len(inner), hashlib.sha256(inner).hexdigest(),
                                 len(lines), read_day=codec.PartitionReader(root).read_day)
        prior, = codec.parse_descriptor(old_writer.finish()).days
        changed = [*original[:-1], dict(original[-1], close=900)]
        next_row = dict(stock_id="1200", date=second, close=200)
        writer = codec.PartitionWriter(route, store)
        assert writer.try_sparse_day(prior, [codec.canonical_row(row) for row in changed],
                                     reader=codec.PartitionReader(root))
        writer.row(second, codec.canonical_row(next_row))
        document = writer.finish()
        descriptor = codec.parse_descriptor(document)
        first_day, standalone = descriptor.days
        assert first_day.source is not None and first_day.patch.ref is not None
        entry = dict(store(codec.canonical_row(document)), route_id=route, body_format=bridge.BODY_FORMAT,
                     record_count=descriptor.row_count)
        targets = dict(base=legacy_ref["path"], patch=first_day.patch.ref.path, standalone=standalone.ref.path)
        yield SimpleNamespace(bridge=bridge, codec=codec, codec_file=codec_file, root=root, route=route,
                              store=store, document=document, entry=entry, targets=targets,
                              rows=[*changed, next_row])
    finally:
        sys.modules.pop(name, None)


def test_selected_partition_pre_and_full_proofs_match_after_complete_decode(selected_partition_proof_case):
    case = selected_partition_proof_case
    before = case.bridge.verify_selected_partition(case.root, case.entry, route_id=case.route, before_decode=True)
    assert before.bytes_verified is False
    assert list(case.bridge.iter_rows(case.root, case.entry, route_id=case.route)) == case.rows
    full = case.bridge.verify_selected_partition(case.root, case.entry, route_id=case.route)
    assert full.bytes_verified is True and full == before
    assert (full.logical_sha256, full.logical_size, full.row_count) == (
        case.document["logical_sha256"], case.document["logical_size"], len(case.rows))
    assert {record[0] for record in full.physical} == {case.entry["path"], *case.targets.values()}
    assert full == case.bridge.verify_selected_partition(case.root, case.entry, route_id=case.route)


@pytest.mark.parametrize("target", ["base", "patch", "standalone"])
def test_selected_partition_hashes_every_object_on_replay_even_with_same_size_and_mtime(
        selected_partition_proof_case, target):
    case = selected_partition_proof_case
    original = case.bridge.verify_selected_partition(case.root, case.entry, route_id=case.route)
    path = case.root / case.targets[target]
    stamp, raw = path.stat(), path.read_bytes()
    changed = (raw.replace(b"SOURCE_TAIL", b"TAMPER_TAIL", 1) if target == "base"
               else raw.replace(b'"close":', b'"price":', 1))
    assert raw != changed and len(raw) == len(changed)
    path.write_bytes(changed)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    prefix = case.bridge.verify_selected_partition(case.root, case.entry, route_id=case.route, before_decode=True)
    assert prefix.bytes_verified is False
    with pytest.raises(case.codec.PartitionError, match="SHA-256"):
        case.bridge.verify_selected_partition(case.root, case.entry, route_id=case.route)
    assert original.bytes_verified is True


def test_selected_partition_requires_full_logical_decode_not_just_physical_hashes(selected_partition_proof_case):
    case = selected_partition_proof_case
    bad_document = dict(case.document, logical_sha256="0" * 64)
    entry = dict(case.entry, **case.store(case.codec.canonical_row(bad_document)))
    before = case.bridge.verify_selected_partition(case.root, entry, route_id=case.route, before_decode=True)
    after = case.bridge.verify_selected_partition(case.root, entry, route_id=case.route)
    assert before == after and after.bytes_verified
    generator = case.bridge.iter_rows(case.root, entry, route_id=case.route)
    assert next(generator) == case.rows[0]
    with pytest.raises(case.codec.PartitionError, match="logical content SHA-256"):
        list(generator)


@pytest.mark.parametrize("change", ["bridge_rule", "native_rule", "codec_source"])
def test_selected_partition_refuses_changed_parser_or_codec(selected_partition_proof_case, monkeypatch, change):
    case = selected_partition_proof_case
    case.bridge.verify_selected_partition(case.root, case.entry, route_id=case.route, before_decode=True)
    if change == "bridge_rule":
        monkeypatch.setattr(case.bridge, "iter_rows", lambda *a, **k: ())
    elif change == "native_rule":
        monkeypatch.setattr(case.codec.PartitionReader, "verify_reference", lambda *a: None)
    else:
        case.codec_file.write_bytes(case.codec_file.read_bytes() + b"\n# Changed after execution.\n")
    with pytest.raises(ValueError, match="selected_(parser|codec)_changed"):
        case.bridge.verify_selected_partition(case.root, case.entry, route_id=case.route)


def test_selected_partition_refuses_inconsistent_entry_and_route(selected_partition_proof_case):
    case = selected_partition_proof_case
    with pytest.raises(ValueError, match="route_mismatch"):
        case.bridge.verify_selected_partition(case.root, case.entry, route_id="official_market_daily")
    with pytest.raises(ValueError, match="record_count_mismatch"):
        case.bridge.verify_selected_partition(case.root,
            dict(case.entry, record_count=case.entry["record_count"] - 1), route_id=case.route)
    with pytest.raises(ValueError, match="path_mismatch"):
        case.bridge.verify_selected_partition(case.root, dict(case.entry, ref="wrong.json"), route_id=case.route)

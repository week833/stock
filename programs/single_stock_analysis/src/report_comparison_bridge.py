"""Optional report metadata bridge. Never changes predictions or authorizes models."""
from __future__ import annotations

import copy
import hashlib
import html
import importlib
import json
import mmap
import os
import re
import stat
import sys
from datetime import date, timezone
from pathlib import Path
from types import CodeType, FunctionType

import stock_report_analysis as _report_analysis

COLUMNS = ("項目", "資料期間", "本期值", "比較", "解讀", "資料日期")
_SHA = re.compile(r"[0-9a-fA-F]{64}\Z")
CACHE_SCHEMA = "stock-report-comparison-job-cache-v2"
CACHE_CONTEXT = "telegram-single-stock-both"
CACHE_ENV_PREFIX = "DSTOCK_REPORT_COMPARISON_CACHE_"
CACHE_FILE_NAME = "comparison_block.json"
CACHE_TEMP_NAME = CACHE_FILE_NAME + ".tmp"
_NONCE = re.compile(r"[0-9a-f]{32}\Z")
_SELECTED_FORMAL_SCHEMA = "single-stock-selected-formal-report-v1"
_MEMORY_SCHEMA = "stock-report-comparison-memory-v1"
_MEMORY_INDEX_PREFIX = "Local\\DStockReportComparison-v1-"
_MEMORY_CAPACITY = 64 * 1024
_MEMORY_HEADER_BYTES = 4
_RUNTIME_STATE = frozenset({"_RESULT_CACHE", "_CACHE_LOCK", "_LOG", "_ENGINE_SOURCE_BINDINGS"})
_BRIDGE_MODULE_CODE = sys._getframe().f_code
try:
    _BRIDGE_SOURCE_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    _ANALYSIS_SOURCE_SHA256 = hashlib.sha256(Path(_report_analysis.__file__).read_bytes()).hexdigest()
except OSError:
    _BRIDGE_SOURCE_SHA256 = None  # source identity is optional; the original report path remains usable
    _ANALYSIS_SOURCE_SHA256 = None
_ENGINE_SOURCE_BINDINGS = {}


def _engine():
    shared = Path(__file__).resolve().parents[2] / "shared"
    if str(shared) not in sys.path:
        sys.path.insert(0, str(shared))
    return importlib.import_module("stock_report_comparison")


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _signal_date(value):
    text = value.isoformat() if isinstance(value, date) else str(value)
    if re.fullmatch(r"[0-9]{8}", text):
        text = text[:4] + "-" + text[4:6] + "-" + text[6:]
    return date.fromisoformat(text).isoformat()


def _regular(info):
    return stat.S_ISREG(info.st_mode) and not (
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _cache_directory(directory, nonce):
    path = Path(directory)
    if not _NONCE.fullmatch(str(nonce)) or not path.is_absolute() or path.name != ".report_comparison_" + nonce:
        raise ValueError("job comparison cache context differs")
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or path.is_symlink()
            or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
            or path.resolve(strict=True) != path.absolute()):
        raise ValueError("job comparison cache directory is not owned plain storage")
    return path


def _cache_identity(payload, nonce, *, engine=None):
    head = analysis_head(payload)
    stock = str((payload.get("stock") or {}).get("stock_id", ""))
    signal = payload.get("asof") or payload.get("analysis_asof") or payload.get("latest_data_date")
    if not head or not stock or not signal:
        raise ValueError("job comparison cache requires actual report identity")
    cutoff = _report_analysis.report_availability_cutoff(signal)
    engine = _engine() if engine is None else engine
    engine_sha = hashlib.sha256(Path(engine.__file__).read_bytes()).hexdigest()
    loaded = _ENGINE_SOURCE_BINDINGS.setdefault(id(engine), (engine, engine_sha))
    if (loaded is None or loaded[0] is not engine or loaded[1] != engine_sha
            or hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != _BRIDGE_SOURCE_SHA256
            or hashlib.sha256(Path(_report_analysis.__file__).read_bytes()).hexdigest() != _ANALYSIS_SOURCE_SHA256):
        raise ValueError("comparison source changed after import")
    return {"context": CACHE_CONTEXT, "job_nonce": nonce, "cache_schema": CACHE_SCHEMA,
            "central_root": os.path.normcase(os.path.abspath(engine.CENTRAL_ROOT)),
            "head_sha256": head, "stock_id": stock, "asof": cutoff.date().isoformat(),
            "availability_cutoff": cutoff.isoformat(), "comparison_policy": engine.SINGLE_STOCK_POLICY,
            "block_schema": engine.SCHEMA, "engine_sha256": engine_sha,
            "bridge_sha256": _BRIDGE_SOURCE_SHA256, "analysis_sha256": _ANALYSIS_SOURCE_SHA256}


def _identity_digest(identity):
    return hashlib.sha256(_canonical(identity)).hexdigest()


def _block_matches(block, identity):
    return (isinstance(block, dict) and block.get("schema") == identity["block_schema"]
            and block.get("stock_id") == identity["stock_id"]
            and _signal_date(block.get("signal_date")) == identity["asof"]
            and block.get("availability_cutoff") == identity["availability_cutoff"]
            and block.get("comparison_policy") == identity["comparison_policy"]
            and block.get("source_pin_mode") == "analysis_pinned_head"
            and block.get("source_head_sha256") == identity["head_sha256"]
            and isinstance(block.get("metrics"), list) and isinstance(block.get("notes"), list)
            and all(isinstance(note, str) for note in block["notes"]))


def _read_cache(directory, nonce):
    directory = _cache_directory(directory, nonce)
    path = directory / CACHE_FILE_NAME
    before = path.lstat()
    if not _regular(before):
        raise ValueError("job comparison cache is not a regular file")
    raw = path.read_bytes()
    after = path.lstat()
    if not _regular(after) or (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("job comparison cache changed while reading")
    return raw, json.loads(raw.decode("utf-8"))


def _read_matching_cache(directory, nonce, identity, expected_sha=None):
    raw, envelope = _read_cache(directory, nonce)
    if expected_sha is not None and (
            not _SHA.fullmatch(str(expected_sha)) or hashlib.sha256(raw).hexdigest() != expected_sha.lower()):
        raise ValueError("job comparison cache bytes differ from parent handoff")
    if (not isinstance(envelope, dict) or envelope.get("schema") != CACHE_SCHEMA
            or envelope.get("identity_sha256") != _identity_digest(identity)):
        raise ValueError("job comparison cache identity differs")
    block = envelope.get("block")
    if not _block_matches(block, identity) or hashlib.sha256(_canonical(block)).hexdigest() != envelope.get("block_sha256"):
        raise ValueError("job comparison block integrity differs")
    return raw, block


def cache_handoff_digest(directory, nonce, payload):
    """Promote only a block equal to the parent's already validated/delivered report."""
    try:
        identity = _cache_identity(payload, nonce)
        raw, block = _read_matching_cache(directory, nonce, identity)
        if _canonical(block) != _canonical(payload.get("report_comparison")):
            return None
        return hashlib.sha256(raw).hexdigest()
    except Exception:
        return None


def _memory_index(nonce):
    if not isinstance(nonce, str) or not _NONCE.fullmatch(nonce):
        raise ValueError("comparison memory nonce differs")
    return _MEMORY_INDEX_PREFIX + nonce


def _open_mapping(index, access):
    return mmap.mmap(-1, _MEMORY_CAPACITY, tagname=index, access=access)


class _MemoryHandoff:
    def __init__(self, index, view):
        self.index, self._view = index, view

    def close(self):
        self._view.close()


def open_memory_handoff(nonce):
    """Create one zero-initialized anonymous mapping owned by the parent of this job."""
    if os.name != "nt":
        return None
    try:
        index = _memory_index(nonce)
        view = _open_mapping(index, mmap.ACCESS_WRITE)
        if view[:_MEMORY_HEADER_BYTES] == bytes(_MEMORY_HEADER_BYTES):
            return _MemoryHandoff(index, view)
        view.close()
    except (OSError, ValueError):
        return None
    return None


def _selected_formal(payload):
    return (isinstance(payload, dict) and payload.get("schema") == _SELECTED_FORMAL_SCHEMA
            and payload.get("deployment_status") == "active" and payload.get("research_only") is False
            and payload.get("promotion") is True)


def _runtime_value(value):
    """Serialize actual loaded code and immutable policy values, not their on-disk replacement."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if value is Ellipsis:
        return ["ellipsis"]
    if isinstance(value, float):
        return ["float", value.hex()]
    if isinstance(value, bytes):
        return ["bytes", value.hex()]
    if isinstance(value, (list, tuple)):
        return [type(value).__name__, [_runtime_value(item) for item in value]]
    if isinstance(value, (set, frozenset)):
        return [type(value).__name__, sorted((_runtime_value(item) for item in value), key=_canonical)]
    if isinstance(value, dict):
        return ["dict", sorted(([_runtime_value(key), _runtime_value(item)] for key, item in value.items()),
                               key=lambda pair: _canonical(pair[0]))]
    if isinstance(value, Path):
        return ["path", os.path.normcase(str(value))]
    if isinstance(value, timezone):
        return ["zone", value.tzname(None), value.utcoffset(None).total_seconds()]
    if isinstance(value, re.Pattern):
        return ["regex", _runtime_value(value.pattern), value.flags]
    if isinstance(value, FunctionType) and value.__closure__ is None:
        return ["function", value.__qualname__, _runtime_value(value.__code__),
                _runtime_value(value.__defaults__), _runtime_value(value.__kwdefaults__)]
    if isinstance(value, CodeType):
        return ["code", value.co_name, getattr(value, "co_qualname", value.co_name), value.co_code.hex(),
                _runtime_value(value.co_consts), value.co_names, value.co_varnames, value.co_freevars,
                value.co_cellvars, value.co_argcount, value.co_posonlyargcount, value.co_kwonlyargcount,
                value.co_nlocals, value.co_stacksize, value.co_flags, value.co_firstlineno,
                getattr(value, "co_linetable", b"").hex(), getattr(value, "co_exceptiontable", b"").hex()]
    raise ValueError("unsupported loaded comparison policy value")


def _loaded_module_digest(module):
    values = {}
    for name, value in vars(module).items():
        if isinstance(value, FunctionType) or (name.isupper() and name not in _RUNTIME_STATE):
            values[name] = _runtime_value(value)
        elif isinstance(value, type) and value.__module__ == module.__name__:
            members = {}
            for member, method in vars(value).items():
                if isinstance(method, FunctionType):
                    members[member] = _runtime_value(method)
                elif isinstance(method, (classmethod, staticmethod)):
                    members[member] = [type(method).__name__, _runtime_value(method.__func__)]
                elif isinstance(method, property):
                    members[member] = ["property", *(_runtime_value(item) for item in (method.fget, method.fset, method.fdel))]
            values[name] = members
    return hashlib.sha256(_canonical(values)).hexdigest()


def _memory_identity(payload, nonce, *, engine=None):
    _memory_index(nonce)
    if (not _selected_formal(payload) or type(payload.get("horizon_sessions")) is not int
            or payload["horizon_sessions"] not in {1, 63}):
        raise ValueError("not a formal selected comparison horizon")
    cutoff = _report_analysis.report_availability_cutoff(payload["asof"])
    context = payload["report_context"]
    if (not isinstance(context, dict) or context.get("stock_id") != str(payload["stock"]["stock_id"])
            or _report_analysis.report_availability_cutoff(context["asof"]) != cutoff):
        raise ValueError("formal comparison context differs")
    for name in ("analysis_asof", "latest_data_date"):
        if payload.get(name) is not None and _report_analysis.report_availability_cutoff(payload[name]) != cutoff:
            raise ValueError("formal comparison asof aliases differ")
    snapshot = payload["snapshot_binding"]
    head = snapshot.get("head_sha256")
    if not isinstance(head, str) or not _SHA.fullmatch(head):
        raise ValueError("formal comparison requires its original pinned head")
    engine = _engine() if engine is None else engine
    identity = _cache_identity(payload, nonce, engine=engine)
    if identity["head_sha256"] != head.lower():
        raise ValueError("formal comparison head differs")
    # Include runtime fingerprints separately from the source-file identities.
    identity["memory_schema"] = _MEMORY_SCHEMA
    identity["interpreter"] = [sys.implementation.name, list(sys.version_info), sys.flags.optimize]
    identity["loaded_code_sha256"] = {
        "bridge": _loaded_module_digest(sys.modules[__name__]),
        "analysis": _loaded_module_digest(_report_analysis),
        "engine": _loaded_module_digest(engine),
    }
    return identity


def _memory_environment(payload):
    if os.name != "nt" or type(payload.get("horizon_sessions")) is not int:
        return None
    horizon = payload["horizon_sessions"]
    if horizon not in {1, 63}:
        return None
    phase = "write" if horizon == 63 else "read"
    names = {"INDEX", "NONCE", "PHASE"} | ({"READ_SHA256"} if phase == "read" else set())
    prefixed = {key.upper() for key in os.environ if key.upper().startswith(CACHE_ENV_PREFIX)}
    if prefixed != {CACHE_ENV_PREFIX + name for name in names}:
        return None
    available = {name: os.environ.get(CACHE_ENV_PREFIX + name) for name in names}
    if any(value is None for value in available.values()) or available["PHASE"] != phase:
        return None
    nonce = available["NONCE"]
    if not _NONCE.fullmatch(nonce) or available["INDEX"] != _memory_index(nonce):
        return None
    expected = available.get("READ_SHA256")
    if phase == "read" and (not _SHA.fullmatch(expected) or expected != expected.lower()):
        return None
    return available["INDEX"], nonce, phase, expected


def _read_memory_frame(view):
    header = view[:_MEMORY_HEADER_BYTES]
    length = int.from_bytes(header, "little")
    if not 0 < length <= _MEMORY_CAPACITY - _MEMORY_HEADER_BYTES:
        raise ValueError("comparison memory frame size differs")
    raw = view[_MEMORY_HEADER_BYTES:_MEMORY_HEADER_BYTES + length]
    if len(raw) != length or header != view[:_MEMORY_HEADER_BYTES]:
        raise ValueError("comparison memory frame changed")
    return raw


def _memory_envelope(identity, block):
    if not _block_matches(block, identity):
        raise ValueError("comparison memory block identity differs")
    return _canonical({"schema": _MEMORY_SCHEMA, "identity": identity, "block": block,
                       "block_sha256": hashlib.sha256(_canonical(block)).hexdigest()})


def _write_memory_block(payload, block, context, before, engine):
    try:
        index, nonce, phase, _ = context
        if phase != "write" or _memory_identity(payload, nonce, engine=engine) != before:
            return
        raw = _memory_envelope(before, block)
        if len(raw) > _MEMORY_CAPACITY - _MEMORY_HEADER_BYTES:
            return
        with _open_mapping(index, mmap.ACCESS_WRITE) as view:
            if view[:_MEMORY_HEADER_BYTES] != bytes(_MEMORY_HEADER_BYTES):
                return
            view[_MEMORY_HEADER_BYTES:_MEMORY_HEADER_BYTES + len(raw)] = raw
            # The child publishes the length last. The parent reads only after the child exits.
            view[:_MEMORY_HEADER_BYTES] = len(raw).to_bytes(_MEMORY_HEADER_BYTES, "little")
    except Exception:
        pass


def memory_handoff_digest(owner, payload, nonce) -> str | None:
    """Promote only the exact comparison block in the already verified and delivered H63 report."""
    if os.name != "nt":
        return None
    try:
        if payload.get("horizon_sessions") != 63 or owner.index != _memory_index(nonce):
            return None
        identity = _memory_identity(payload, nonce)
        raw = _read_memory_frame(owner._view)
        if raw != _memory_envelope(identity, payload["report_comparison"]):
            return None
        return hashlib.sha256(raw).hexdigest()
    except Exception:
        return None


def _read_memory_block(payload, context):
    try:
        index, nonce, phase, expected = context
        if phase != "read":
            return None
        identity = _memory_identity(payload, nonce)
        with _open_mapping(index, mmap.ACCESS_READ) as view:
            raw = _read_memory_frame(view)
        if hashlib.sha256(raw).hexdigest() != expected:
            return None
        document = json.loads(raw.decode("utf-8"))
        block = document["block"]
        if raw != _memory_envelope(identity, block) or _memory_identity(payload, nonce) != identity:
            return None
        return block
    except Exception:
        return None


def _cache_environment():
    directory = os.environ.get(CACHE_ENV_PREFIX + "DIR")
    nonce = os.environ.get(CACHE_ENV_PREFIX + "NONCE")
    phase = os.environ.get(CACHE_ENV_PREFIX + "PHASE")
    if not directory or not nonce or phase not in {"write", "read"}:
        return None
    try:
        return _cache_directory(directory, nonce), nonce, phase
    except Exception:
        return None


def _cached_block(payload, context):
    if context is None or context[2] != "read":
        return None
    expected = os.environ.get(CACHE_ENV_PREFIX + "READ_SHA256")
    if not expected:
        return None
    try:
        identity = _cache_identity(payload, context[1])
        _, block = _read_matching_cache(context[0], context[1], identity, expected)
        return copy.deepcopy(block)
    except Exception:
        return None


def _write_cache(payload, block, context, identity):
    if context is None or context[2] != "write" or identity is None:
        return
    try:
        if identity != _cache_identity(payload, context[1]) or not _block_matches(block, identity):
            return
        directory = _cache_directory(context[0], context[1])
        envelope = {"schema": CACHE_SCHEMA, "identity_sha256": _identity_digest(identity), "block": block,
                    "block_sha256": hashlib.sha256(_canonical(block)).hexdigest()}
        temporary, target = directory / CACHE_TEMP_NAME, directory / CACHE_FILE_NAME
        if target.exists() or target.is_symlink():
            return  # one write per fresh job; never replace another completed handoff
        with temporary.open("xb") as handle:
            handle.write(_canonical(envelope) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except Exception:
        pass  # optional cache failures must not discard existing report information


def analysis_head(payload):
    for container in (payload.get("snapshot_binding"), payload.get("published_snapshot")):
        if not isinstance(container, dict):
            continue
        value = container.get("head_sha256") or container.get("manifest_sha256")
        if isinstance(value, str) and _SHA.fullmatch(value):
            return value.lower()
        sources = container.get("sources") or []
        values = {item.get("manifest_sha256") for item in sources if isinstance(item, dict)
                  and isinstance(item.get("manifest_sha256"), str) and _SHA.fullmatch(item["manifest_sha256"])}
        if len(values) == 1:
            return next(iter(values)).lower()
    return None


def _comparison_temp_root():
    from stock_daily_candidate_runtime import _consumer_path
    from stock_daily_selected_deployment import SINGLE_ROOT

    return _consumer_path(SINGLE_ROOT / "cache" / "report_comparison")


def _pinned_block(stock, signal, head, cutoff, *, engine=None):
    # Cross-process reuse requires the already verified job handoff, not a process-wide result.
    return (_engine() if engine is None else engine).build_comparisons(
        [stock], signal, head_sha=head, use_verified_projection=True,
        consumer_temp_root=_comparison_temp_root(), single_stock_cutoff=cutoff,
        single_stock_clock=_report_analysis.report_publication_evidence)[stock]


def attach_report_comparison(payload):
    """Attach a fresh result, or the parent-verified result of this dual-horizon job."""
    stock = str((payload.get("stock") or {}).get("stock_id", ""))
    signal = payload.get("asof") or payload.get("analysis_asof") or payload.get("latest_data_date")
    head = analysis_head(payload)
    selected = _selected_formal(payload)
    context = None if selected else _cache_environment()
    memory_context = _memory_environment(payload) if selected else None
    before, producer_engine = None, None
    if memory_context is not None and memory_context[2] == "write":
        try:
            producer_engine = _engine()
            before = _memory_identity(payload, memory_context[1], engine=producer_engine)
        except Exception:
            pass
    identity = None
    if context is not None and context[2] == "write":
        try:
            identity = _cache_identity(payload, context[1])
        except Exception:
            pass
    try:
        if not stock or not signal:
            raise ValueError("缺少本股身分或實際分析日")
        cutoff = _report_analysis.report_availability_cutoff(signal)
        block = (_read_memory_block(payload, memory_context) if memory_context is not None
                 else _cached_block(payload, context))
        if block is None:
            block = _pinned_block(stock, cutoff.date().isoformat(), head, cutoff, engine=producer_engine)
    except Exception as exc:
        block = {"schema": "stock-report-comparison-v1", "stock_id": stock,
                 "signal_date": (str(signal)[:4] + "-" + str(signal)[4:6] + "-" + str(signal)[6:8])
                     if signal and len(str(signal)) == 8 and str(signal).isdigit() else str(signal or "未提供")[:10],
                 "source_head_sha256": None, "requested_head_sha256": head, "metrics": [],
                 "notes": ["歷史比較不可得：" + type(exc).__name__ + "；原有預測與來源資料保留。"]}
    _write_cache(payload, block, context, identity)
    if before is not None:
        _write_memory_block(payload, block, memory_context, before, producer_engine)
    payload["report_comparison"] = block
    if "runtime_payload_sha256" in payload:
        unsigned = {key: value for key, value in payload.items() if key != "runtime_payload_sha256"}
        payload["runtime_payload_sha256"] = hashlib.sha256(json.dumps(
            unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
    return block


def report_comparison_rows(payload):
    block = payload.get("report_comparison") or {}
    try:
        return _engine().comparison_rows(block)
    except Exception:
        return [{key: str(item.get(key, "未提供")) for key in COLUMNS}
                for item in block.get("metrics") or [] if isinstance(item, dict)]


def comparison_preview_html(payload):
    """Pure read-only preview from the block already present in a JSON payload."""
    block = payload.get("report_comparison") or {}
    esc = lambda value: html.escape(str(value), quote=True)
    rows = report_comparison_rows(payload)
    return ('<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><title>單股歷史比較預覽</title>'
            '<h1>單股歷史比較</h1><table border="1"><tr>' +
            ''.join('<th>' + esc(key) + '</th>' for key in COLUMNS) + '</tr>' +
            ''.join('<tr>' + ''.join('<td>' + esc(row[key]) + '</td>' for key in COLUMNS) + '</tr>' for row in rows) +
            '</table><ul>' + ''.join('<li>' + esc(note) + '</li>' for note in block.get("notes", [])) + '</ul></html>')

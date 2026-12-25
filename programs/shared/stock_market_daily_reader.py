"""Consumer bridge for Central's versioned market-day body format."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from threading import Lock
from types import CodeType, FunctionType


BODY_FORMAT = "twstock.market-daily-partitions.v1"
ROUTES = frozenset(("official_market_daily", "finmind_price_adj"))

_STOCK_ROOT = Path(__file__).resolve().parents[2]
_CODEC_FILE = Path("D:/TWStockUpdater/src/twstock_updater/market_daily_partition.py")
if _STOCK_ROOT.name == "stock" and _STOCK_ROOT.parent.name == "stage":
    _CODEC_FILE = (
        _STOCK_ROOT.parent / "producer" / "src" / "twstock_updater" / "market_daily_partition.py"
    )
_CODEC_NAME = "_stock_market_daily_partition_" + sha256(str(_CODEC_FILE).encode("utf-8")).hexdigest()
_TAIPEI = timezone(timedelta(hours=8))
_CODEC_LOCK = Lock()
_CODEC_ORIGIN = None


@dataclass(frozen=True, slots=True)
class SelectedPartitionProof:
    """Physical snapshot of a partition; the logical claims still require full iteration."""

    root: str
    route_id: str
    directories: tuple
    sources: tuple
    physical: tuple
    logical_sha256: str
    logical_size: int
    row_count: int
    bytes_verified: bool = field(compare=False)


def _function_rule(func):
    wrapped = getattr(func, "__wrapped__", None)
    return (func, func.__code__, func.__defaults__, tuple(sorted((func.__kwdefaults__ or {}).items())),
            wrapped, getattr(wrapped, "__code__", None))


def _codec_rules(module):
    # Retain the executed rules, not just the path of a cached module.
    own = module.__name__
    rules = []
    for name, value in sorted(vars(module).items()):
        if getattr(value, "__module__", None) != own:
            continue
        if isinstance(value, FunctionType):
            rules.append((name, _function_rule(value)))
        elif isinstance(value, type):
            methods = []
            for attr, method in sorted(vars(value).items()):
                if isinstance(method, (staticmethod, classmethod)):
                    method = method.__func__
                if isinstance(method, FunctionType):
                    methods.append((attr, _function_rule(method)))
            rules.append((name, value, tuple(methods)))
    decoder = module._DECODER
    return (tuple(rules), module.SCHEMA, module.PATCH_SCHEMA, module.ROUTES,
            module.MAX_DESCRIPTOR_BYTES, module.MAX_DAY_BYTES, module.BLOCK_BYTES,
            decoder, decoder.object_pairs_hook, decoder.parse_constant, decoder.parse_float,
            decoder.parse_int, decoder.strict, decoder.scan_once,
            module.json.loads, module.json.dumps, module.hashlib.sha256)


def _codec():
    global _CODEC_ORIGIN

    with _CODEC_LOCK:
        if _CODEC_NAME in sys.modules:
            return sys.modules[_CODEC_NAME]
        spec = spec_from_file_location(_CODEC_NAME, _CODEC_FILE)
        if spec is None or spec.loader is None:
            raise ValueError("market_daily_partition_codec_unavailable")
        module = module_from_spec(spec)
        sys.modules[_CODEC_NAME] = module
        try:
            raw = _CODEC_FILE.read_bytes()
            code = compile(raw, str(_CODEC_FILE), "exec")
            exec(code, module.__dict__)
            if module.SCHEMA != BODY_FORMAT:
                raise ValueError("market_daily_partition_codec_schema_mismatch")
        except (OSError, ImportError, AttributeError, ValueError, SyntaxError) as exc:
            sys.modules.pop(_CODEC_NAME, None)
            raise ValueError("market_daily_partition_codec_unavailable") from exc
        try:
            _CODEC_ORIGIN = (module, _CODEC_FILE.absolute(), sha256(raw).hexdigest(), _codec_rules(module))
        except (AttributeError, TypeError, ValueError):
            _CODEC_ORIGIN = None  # Do not change ordinary readers for an older codec.
        return module


def is_partitioned(entry, route_id=None):
    """Keep the original reader for entries without a body-format declaration."""
    if "body_format" not in entry:
        return False
    if entry["body_format"] != BODY_FORMAT:
        raise ValueError("market_daily_partition_body_format_unsupported")
    route = route_id or entry.get("route_id")
    if route not in ROUTES or entry.get("route_id", route) != route:
        raise ValueError("market_daily_partition_route_mismatch")
    return True


def _entry(entry, route_id):
    if not is_partitioned(entry, route_id):
        raise ValueError("market_daily_partition_expected")
    ref = dict(entry)
    ref.setdefault("route_id", route_id)
    if "ref" in ref:
        if ref.setdefault("path", ref["ref"]) != ref["ref"]:
            raise ValueError("market_daily_partition_path_mismatch")
    return ref


def _day(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return date.fromisoformat(value).isoformat()


def _clock(value):
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError("market_daily_partition_naive_clock")
    return stamp


def iter_rows(root, entry, *, start_date=None, end_date=None, as_of=None, route_id=None, parse_float=None):
    """Yield authenticated rows from the requested date range of a pinned entry."""
    entry = _entry(entry, route_id)
    start, end = _day(start_date), _day(end_date)
    if start is not None and end is not None and end < start:
        raise ValueError("market_daily_partition_date_bounds_invalid")
    if as_of is not None:
        published = entry.get("published_at")
        if published is None or _clock(published) > _clock(as_of):
            raise ValueError("market_daily_partition_source_clock_unproved")
        cutoff = _day(_clock(as_of).astimezone(_TAIPEI))
        end = min(end, cutoff) if end is not None else cutoff
        if start is not None and end < start:
            raise ValueError("market_daily_partition_date_after_cutoff")
    codec = _codec()
    reader = codec.PartitionReader(root)
    descriptor = _read_descriptor(root, entry, reader=reader)
    yield from codec.iter_rows(root, descriptor, route_id=entry["route_id"], start=start, end=end,
                               reader=reader, parse_float=parse_float)


def _read_descriptor(root, entry, *, reader=None):
    descriptor = _codec().read_descriptor(root, entry, route_id=entry["route_id"], reader=reader)
    count = entry.get("record_count")
    if count is not None and (type(count) is not int or count != descriptor.row_count):
        raise ValueError("market_daily_partition_record_count_mismatch")
    return descriptor


def read_descriptor(root, entry, *, route_id=None):
    """Read the descriptor pinned by a Central route entry."""
    return _read_descriptor(root, _entry(entry, route_id))


def physical_refs(root, entry, *, route_id=None):
    """Return the pinned descriptor and each physical dependency for a consumer lease."""
    entry = _entry(entry, route_id)
    route = entry["route_id"]
    descriptor = _read_descriptor(root, entry)
    refs = [dict(ref=entry["path"], sha256=entry["sha256"], size=entry["size"])]
    refs.extend(dict(ref=child.path, sha256=child.sha256, size=child.size)
                for child in _codec().iter_child_refs(descriptor))
    return [dict(root=str(root), ref=ref, expand=False, route_ids=[route]) for ref in refs]


_SELECTED_PARSER_FUNCTIONS = ("_codec", "is_partitioned", "_entry", "_day", "_clock",
                              "_read_descriptor", "iter_rows")


def _parser_rules():
    return (BODY_FORMAT, ROUTES, _TAIPEI,
            tuple(_function_rule(globals()[name]) for name in _SELECTED_PARSER_FUNCTIONS))


_PARSER_RULES = _parser_rules()


def _read_proof_source(codec, path):
    path = Path(path).absolute()
    if path.resolve(strict=True) != path:
        raise ValueError("market_daily_selected_source_redirected")
    identity = codec._path_identity(path)
    with path.open("rb") as stream:
        if codec._physical_identity(stream) != identity:
            raise ValueError("market_daily_selected_source_changed")
        raw = stream.read(identity[2] + 1)
        if len(raw) != identity[2] or codec._physical_identity(stream) != identity:
            raise ValueError("market_daily_selected_source_changed")
    if codec._path_identity(path) != identity:
        raise ValueError("market_daily_selected_source_changed")
    return raw, (str(path), sha256(raw).hexdigest(), identity)


def _selected_source_proof():
    if _parser_rules() != _PARSER_RULES:
        raise ValueError("market_daily_selected_parser_changed")
    codec = _codec()
    origin = _CODEC_ORIGIN
    if (origin is None or origin[0] is not codec or origin[1] != _CODEC_FILE.absolute()
            or _codec_rules(codec) != origin[3]):
        raise ValueError("market_daily_selected_codec_changed")

    raw, parser = _read_proof_source(codec, __file__)
    try:
        compiled = compile(raw, __file__, "exec", dont_inherit=True)
    except SyntaxError as exc:
        raise ValueError("market_daily_selected_parser_changed") from exc
    functions = {code.co_name: code for code in compiled.co_consts if isinstance(code, CodeType)}
    if any(globals()[name].__code__ != functions.get(name) for name in _SELECTED_PARSER_FUNCTIONS):
        raise ValueError("market_daily_selected_parser_changed")
    _, native = _read_proof_source(codec, _CODEC_FILE)
    if native[1] != origin[2]:
        raise ValueError("market_daily_selected_codec_changed")
    return codec, origin, parser, native


def verify_selected_partition(root, entry, *, route_id, before_decode=False):
    """Snapshot the pinned physical graph; by default hash every byte of every claim.

    The pre-decode snapshot hashes the descriptor but only pins its child identities.
    Publish a reusable result only after exhausting the normal unfiltered iter_rows
    and comparing its pre-decode snapshot with a full byte-verified snapshot. On
    replay, use a new full snapshot. Equality deliberately excludes bytes_verified.
    """
    if route_id not in ROUTES or type(before_decode) is not bool:
        raise ValueError("market_daily_selected_partition_options_invalid")
    entry = _entry(entry, route_id)
    codec, origin, parser, native = _selected_source_proof()
    reader = codec.PartitionReader(root)
    directories = tuple(codec._path_identity(path, directory=True)[:2]
                        for path in (reader.root, reader.objects))
    descriptor_ref = codec.ObjectReference.parse(entry)
    descriptor = _read_descriptor(reader.root, entry, reader=reader)
    descriptor_identity = reader._verified.get(descriptor_ref)
    if descriptor_identity is None:
        raise ValueError("market_daily_selected_descriptor_not_verified")
    children = tuple(codec.iter_child_refs(descriptor))
    physical = [(descriptor_ref.path, descriptor_ref.sha256, descriptor_ref.size, descriptor_identity)]
    for child in children:
        if before_decode:
            with reader._opened(child) as (_, identity):
                pass
        else:
            reader.verify_reference(child)
            identity = reader._verified[child]
        physical.append((child.path, child.sha256, child.size, identity))

    # Each native handle was checked during its read; close the multi-file
    # snapshot by confirming that earlier claims did not drift meanwhile.
    if (any(codec._path_identity(reader.root / path) != identity for path, _, _, identity in physical)
            or tuple(codec._path_identity(path, directory=True)[:2]
                     for path in (reader.root, reader.objects)) != directories):
        raise ValueError("market_daily_selected_partition_changed")
    if (_CODEC_ORIGIN is not origin or sys.modules.get(_CODEC_NAME) is not codec
            or _codec_rules(codec) != origin[3] or _parser_rules() != _PARSER_RULES
            or any(codec._path_identity(Path(source)) != identity
                   for source, _, identity in (parser, native))):
        raise ValueError("market_daily_selected_parser_or_codec_changed")
    return SelectedPartitionProof(str(reader.root), route_id, directories,
        (parser, native, BODY_FORMAT, codec.PATCH_SCHEMA, sys.implementation.cache_tag, sys.flags.optimize),
        tuple(physical), descriptor.logical_sha256, descriptor.logical_size, descriptor.row_count,
        bytes_verified=not before_decode)

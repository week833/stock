"""Optional C0 readiness evidence from the installed native proof reader."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys


_UPDATER = Path(r"D:\TWStockUpdater")
_PYTHON = _UPDATER / "runtime/.venv/Scripts/python.exe"
_PACKAGE = _UPDATER / "src/twstock_updater"
_STORE = Path(r"D:\TWStockData\shared_market_data")
_MODULE = "twstock_updater.c0_native_coverage"
_REQUEST = "twstock.c0-native-coverage-request.v1"
_RESPONSE = "twstock.c0-native-coverage-response.v1"
_ENGINE = "twstock.c0-native-coverage-engine.v1"
_CALENDAR = "official_calendar"
_OFFICIAL = "official_market_daily"
_STOCK_INFO = "finmind_stock_info"
_PRICE = "finmind_price_adj"
_EVENT_ROUTES = ("finmind_dividend", "finmind_dividend_result")
_ROUTES = (_CALENDAR, _OFFICIAL, _STOCK_INFO, _PRICE, *_EVENT_ROUTES)
_MARKETS = ("TWSE", "TPEX")
_EVENT_ANCHORS = ("announcement_time", "effective_date", "adjustment_basis")
_TRADING_WINDOW = {"unit": "trading_sessions", "observations": 252, "predecessor_observations": 1,
                   "minimum_observations": 253}
_EVENT_WINDOW = {**_TRADING_WINDOW, "unit": "trading_session_span", "required_anchors": list(_EVENT_ANCHORS),
                 "observation_semantics": "coverage_of_price_window_not_event_row_count"}
_V1_WINDOWS = {
    _CALENDAR: {**_TRADING_WINDOW, "future_target_sessions": 63,
                "target_axis_policy": "declared_market_calendar_no_synthetic_sessions"},
    _OFFICIAL: _TRADING_WINDOW,
    _STOCK_INFO: {"unit": "current_positive_identity_snapshot", "observations": 0, "predecessor_observations": 0,
                  "minimum_observations": 0, "historical_membership_claim": False,
                  "required_anchors": ["current_official_ordinary_positive_identity", "source_observed_at",
                                       "classification_verified_asof"]},
    _PRICE: _TRADING_WINDOW,
    **dict.fromkeys(_EVENT_ROUTES, _EVENT_WINDOW),
}
_ENGINE_FILES = {"c0_native_coverage.py", "published_coverage.py", "completion_semantics.py",
                 "application_scope.py", "calendar_retention.py", "stock_shared_store.py", "storage.py",
                 "artifact_hash.py", "official_quote_absence.py", "retention_migration.py"}
_LEGACY_APPROVED_GRAMMAR = {
    "__init__.py": ("bca6d351b0fb82b1dcf7666363be14b8000fc2ff8d48f238e4f67359ca241979", 80),
    "acquisition_policy.py": ("775af057b913c278a354570425fd0ba7edff98c8f188abce8df507b0c40b0fde", 23827),
    "application_scope.py": ("4bef063658381d8aa1f0b1f380b008189f6a07b3bb339ab9d2834b30f028aa9f", 229599),
    "artifact_hash.py": ("c2621cbb2a592254ce6811ab49a459b5f700a282f38c11cd7b20d5b8f51ff676", 14608),
    "c0_native_coverage.py": ("eb678ef20381455d4eb65400be3f6be4c5e132f67e52ad780190f656e9d5e478", 50044),
    "calendar.py": ("ee2a18b7a41d2df13bb780dcd3e672fa78997e5cb9da736ad319308acc5c8a9b", 4744),
    "calendar_retention.py": ("24b56e26c0addaa384a362056627983e5cf97f17c6e52a145d5bd1481e01c6a6", 70120),
    "codec.py": ("985a8e4b2899eb159d64e5f6a874db7bab8a4c153adec03cd423ae09e0d694a5", 4177),
    "collection_policy.py": ("684fa9173f44c927de6a1613bf7398e49b45bd5217dc446b6cde4af868d8dc52", 6991),
    "completion_semantics.py": ("127eda98d8172f18c8dc8fe40b46e9ba48d0378ff469e137c01290b2e2e9d87e", 127315),
    "current_demand.py": ("079edd7a79ea2425ff0719d3a5fba454cd781e1555e9df6268e56c0eca8d310e", 35585),
    "current_model_price_view.py": ("d41cec7eba4858b40c1ce69f1709cfb4309f5a3458d588ad0af5b1c6ed73a675", 48296),
    "current_scope_runtime.py": ("e766114ffff55607aa10780e81d0236b3a2b5b454e813acc7db9af688784e4c7", 202278),
    "daily_calendar.py": ("f3ac8cef2bdb1648511000c4df86331695e72a47caa23b8901614a77ece547aa", 34597),
    "daily_identity.py": ("359b6d0d5f5a1d65e9f7274e6412e552331da144ac39393a57dfdf97495dd432", 47044),
    "data_date_contract.py": ("fc61f933b17f5fefb272773744f302d3b93bdf9742a18207244fd2e1cafb169b", 8414),
    "date_normalization.py": ("70bb3a38d6b16b7738cdac81beac1262fe6efc89211b38797bf54866e9f816aa", 4104),
    "finmind_normalization.py": ("1f8372e1bdf4e01a21f0b26f5a9a24f69b964fd1620714526157c20858fe61df", 9345),
    "finmind_requests.py": ("878b8685bd81a13fbd53ab7374c851ca1a5234de16f4363b4d6a91ae35615f31", 30633),
    "future_calendar_source.py": ("07d342d3cc52282d172cca8c7ac4d41b1b03deff07444a9a50ac7b16f06a068c", 25960),
    "migration_prepare_reuse.py": ("9955937c986bf2ea859457bfa3304b7520e46469bfdc27157d6eaf1b2b4be8f5", 17390),
    "official_quote_absence.py": ("aa10c9b045b937236108e38f4d8a9e5f4b8a16501178be56bd3b0c9af6ac2b80", 49156),
    "operation_deadline.py": ("278136b6cf842eb93b29c189ec12f6863b123f95c20a04e8fbf99c19913266a0", 6537),
    "order21_broker_identity.py": ("a73153b173bcf4ee9fd6a0154e08a092faa4b3f9ff0a157a08532e541a770d27", 1890),
    "order21_daily_broker_summary.py": ("22acb5e9853c55095a4031586c8a7a84ac84889b5795e768c0aee1d6179e02cb", 30203),
    "paths.py": ("0ce1952dde17f9695257a88da4a86ce6ae00b9e2528c14ccd0e71b8fd13e892f", 5535),
    "physical_capacity.py": ("637bd907b5ef240e93f57f09538a00507931d80a5f63fc88cb238f30697c4164", 15164),
    "price_merge_ranges.py": ("0c6acc5b40c5c182f96345dacece1500f42be6db3dd979dac5c7230fbe0e73c1", 13469),
    "providers/__init__.py": ("5f01e434a353378135f49ea5a50e1ecc116c48d5df3be85d27a9c23b932fd420", 255),
    "providers/base.py": ("982acb56cb12519b9c4ba36715fd64ed4c2564a8246f4b819b07aee99be60efc", 4757),
    "providers/finmind.py": ("7604a072be3a9d957615639287f16515416a33be2ca4fbc0519b9aa73d057adf", 17769),
    "providers/market_history.py": ("0c4a292514359b4d1f09e08fead884b3bc85a06e238a1826db70e946e6577420", 23120),
    "published_coverage.py": ("bd0cc076a1027034954025c0c34a2023374669e8572a08828dcbe9376ccb5cca", 229641),
    "published_reference.py": ("041ffa6215d7be42ee8f6309a649400ce7b410d331bc3cc9a276eaf64473e4b1", 108902),
    "retention_migration.py": ("62c7635344787b3fa7a37ee97b73a52733947bc0398625033a4efdf23eda47b6", 134445),
    "route_window_policy.py": ("8c2be2a57475988b4d48e140be181c4697c1aeb6cebc41376604769706925963", 29600),
    "stock_shared_store.py": ("f5955cea73670b879f0bc89173b7f6f9baa54b7ca2843f2c8efc74b3d01eaba5", 1150015),
    "storage.py": ("07d850549b3403c8a8bcf0f12fcf48e7418197bfd1a135338d6f7f08f0a660e4", 23229),
    "us_treasury_calendar.py": ("d22a7b451d5f8d05a75f977bb805f18f61c587aafc3cfcdd96a072b1c6c75ab2", 9127),
}
# Filled once from the finalized producer staging sources before release.
_APPROVED_GRAMMAR = {
    "__init__.py": ("bca6d351b0fb82b1dcf7666363be14b8000fc2ff8d48f238e4f67359ca241979", 80),
    "acquisition_policy.py": ("775af057b913c278a354570425fd0ba7edff98c8f188abce8df507b0c40b0fde", 23827),
    "application_scope.py": ("4bef063658381d8aa1f0b1f380b008189f6a07b3bb339ab9d2834b30f028aa9f", 229599),
    "artifact_hash.py": ("c2621cbb2a592254ce6811ab49a459b5f700a282f38c11cd7b20d5b8f51ff676", 14608),
    "c0_native_coverage.py": ("2438ee0804f92a28fcb2693f52bcada8d011f4eee44a1be254c5d4d6a0305191", 51052),
    "calendar.py": ("ee2a18b7a41d2df13bb780dcd3e672fa78997e5cb9da736ad319308acc5c8a9b", 4744),
    "calendar_retention.py": ("24b56e26c0addaa384a362056627983e5cf97f17c6e52a145d5bd1481e01c6a6", 70120),
    "catalog_day_ranges.py": ("41f64183ba6863390208ae068d44b6901efd9395c7ffca252fa852464e2b663a", 25854),
    "codec.py": ("985a8e4b2899eb159d64e5f6a874db7bab8a4c153adec03cd423ae09e0d694a5", 4177),
    "collection_policy.py": ("684fa9173f44c927de6a1613bf7398e49b45bd5217dc446b6cde4af868d8dc52", 6991),
    "completion_semantics.py": ("127eda98d8172f18c8dc8fe40b46e9ba48d0378ff469e137c01290b2e2e9d87e", 127315),
    "current_demand.py": ("47c9e181451b5e12319c1fe8f054d8e480e4d801c73449f65f68df2221ce7a92", 37251),
    "current_model_price_view.py": ("35455d54ca095c084be7384edbd4ff8c2033f8fa29199b7865ca208e72828c33", 49440),
    "current_scope_runtime.py": ("5bd6ee55860fe99911db3438bd5f5b07e03f49a2913f71abaffd452fca4b0474", 202566),
    "daily_calendar.py": ("f3ac8cef2bdb1648511000c4df86331695e72a47caa23b8901614a77ece547aa", 34597),
    "daily_identity.py": ("359b6d0d5f5a1d65e9f7274e6412e552331da144ac39393a57dfdf97495dd432", 47044),
    "data_date_contract.py": ("fc61f933b17f5fefb272773744f302d3b93bdf9742a18207244fd2e1cafb169b", 8414),
    "date_normalization.py": ("70bb3a38d6b16b7738cdac81beac1262fe6efc89211b38797bf54866e9f816aa", 4104),
    "finmind_normalization.py": ("1f8372e1bdf4e01a21f0b26f5a9a24f69b964fd1620714526157c20858fe61df", 9345),
    "finmind_price_partition.py": ("59527ab53eeb3e30145164ed408475610f6b6e5730742fb2c49b6e216f2b808d", 9699),
    "finmind_requests.py": ("878b8685bd81a13fbd53ab7374c851ca1a5234de16f4363b4d6a91ae35615f31", 30633),
    "future_calendar_source.py": ("07d342d3cc52282d172cca8c7ac4d41b1b03deff07444a9a50ac7b16f06a068c", 25960),
    "market_daily_partition.py": ("c84d56ba83f5dd487c2adb9d46a9739b86387343a1e73e0100892cf84aa7e879", 54721),
    "migration_prepare_reuse.py": ("9955937c986bf2ea859457bfa3304b7520e46469bfdc27157d6eaf1b2b4be8f5", 17390),
    "official_quote_absence.py": ("2e2a5cdd0c3af70457e1b301d0d13f4fb0940398e5af4156c3db76acae7a19ab", 50486),
    "operation_deadline.py": ("278136b6cf842eb93b29c189ec12f6863b123f95c20a04e8fbf99c19913266a0", 6537),
    "order21_broker_identity.py": ("a73153b173bcf4ee9fd6a0154e08a092faa4b3f9ff0a157a08532e541a770d27", 1890),
    "order21_daily_broker_summary.py": ("22acb5e9853c55095a4031586c8a7a84ac84889b5795e768c0aee1d6179e02cb", 30203),
    "paths.py": ("0ce1952dde17f9695257a88da4a86ce6ae00b9e2528c14ccd0e71b8fd13e892f", 5535),
    "physical_capacity.py": ("637bd907b5ef240e93f57f09538a00507931d80a5f63fc88cb238f30697c4164", 15164),
    "price_guard_index.py": ("4a7abf501cffcab14932f7e2b0480f63edee023e3db411736f8a253f14f649bf", 36283),
    "price_merge_ranges.py": ("d88769125ecb0747fe736503141b2275c98c533a87ac01c15fd8d2bc54849e62", 13540),
    "providers/__init__.py": ("5f01e434a353378135f49ea5a50e1ecc116c48d5df3be85d27a9c23b932fd420", 255),
    "providers/base.py": ("982acb56cb12519b9c4ba36715fd64ed4c2564a8246f4b819b07aee99be60efc", 4757),
    "providers/finmind.py": ("7604a072be3a9d957615639287f16515416a33be2ca4fbc0519b9aa73d057adf", 17769),
    "providers/market_history.py": ("0c4a292514359b4d1f09e08fead884b3bc85a06e238a1826db70e946e6577420", 23120),
    "published_coverage.py": ("dea056ad85319b1a41f9f64161713bd71fb06ba95920d11384a4a382c6189dd4", 242800),
    "published_reference.py": ("9ab62c0e452c3b9cd8e651f0b9f80c710223c0be4b29ffe2c016cba62a8fdfee", 111968),
    "reference_gc.py": ("5dee5ee75bca0bdbab7c9017bb0ba55d48b8e8296de490b5ed0de8443d1ee257", 232193),
    "retention_migration.py": ("62c7635344787b3fa7a37ee97b73a52733947bc0398625033a4efdf23eda47b6", 134445),
    "route_window_policy.py": ("8c2be2a57475988b4d48e140be181c4697c1aeb6cebc41376604769706925963", 29600),
    "stock_shared_store.py": ("04bddae3bdf64300a047810fc8ed5017ec2ce55d4bac041d5c9b482df12a4d79", 1173185),
    "storage.py": ("07d850549b3403c8a8bcf0f12fcf48e7418197bfd1a135338d6f7f08f0a660e4", 23229),
    "store_housekeeping.py": ("a0b26026011aae3858763f3dd445c8ff1651971d81e2cd920250b1d4143e152d", 133162),
    "us_treasury_calendar.py": ("d22a7b451d5f8d05a75f977bb805f18f61c587aafc3cfcdd96a072b1c6c75ab2", 9127),
}
_HEAD_REFS = ("capture_scope", "retention_scope", "calendar", "ordinary")
_FLAGS = ("completion_verified", "coverage_verified")
_MEMO = "_c0_native_coverage_readback"
_SESSION_BUCKET = "native_coverage"
_INVALID_EVIDENCE = (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError)
_INVALID_PROVIDER_OR_EVIDENCE = _INVALID_EVIDENCE + (subprocess.SubprocessError,)


class _EvidenceError(ValueError):
    """Machine-readable failure in the optional proof transport."""


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _require(condition, reason):
    if not condition:
        raise _EvidenceError(reason)


def _sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def _no_duplicates(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, "duplicate_native_coverage_json_key")
        result[key] = value
    return result


def _claim(value, field):
    _require(isinstance(value, dict) and _sha(value.get("sha256"))
             and type(value.get("size")) is int and value["size"] >= 0, "invalid_native_coverage_ref")
    return value[field], value["sha256"], value["size"]


def _file(root, relative):
    _require(isinstance(relative, str) and "\\" not in relative and ":" not in relative,
             "native_coverage_ref_not_relative")
    rel = PurePosixPath(relative)
    _require(relative == rel.as_posix() and relative != "." and not rel.is_absolute() and ".." not in rel.parts,
             "native_coverage_ref_not_canonical")
    path = root.joinpath(*rel.parts)
    for entry in (*reversed(path.parents), path):
        info = entry.lstat()
        _require(not getattr(info, "st_file_attributes", 0) & 0x400, "native_coverage_reparse_ref")
    _require(path.resolve(strict=True) == path and path.is_file(), "native_coverage_ref_not_plain")
    return path


def _stamp(info):
    return dict(device=info.st_dev, inode=info.st_ino, size=info.st_size, mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns)


def _windows_identity(handle):
    import ctypes
    import msvcrt
    from ctypes import wintypes

    class BasicInfo(ctypes.Structure):
        _fields_ = [(name, ctypes.c_longlong) for name in ("creation_time", "access_time", "last_write_time", "change_time")]
        _fields_.append(("attributes", wintypes.DWORD))

    class FileIdInfo(ctypes.Structure):
        _fields_ = [("volume", ctypes.c_ulonglong), ("file_id", ctypes.c_ubyte * 16)]

    query = ctypes.WinDLL("kernel32", use_last_error=True).GetFileInformationByHandleEx
    query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    query.restype = wintypes.BOOL
    descriptor = msvcrt.get_osfhandle(handle.fileno())
    basic, identity, after = BasicInfo(), FileIdInfo(), BasicInfo()
    for info_class, result in ((0, basic), (18, identity), (0, after)):
        if not query(descriptor, info_class, ctypes.byref(result), ctypes.sizeof(result)):
            raise ctypes.WinError(ctypes.get_last_error())
    fields = ("creation_time", "last_write_time", "change_time", "attributes")
    _require(all(getattr(basic, name) == getattr(after, name) for name in fields)
             and not after.attributes & (0x10 | 0x400) and identity.volume and any(identity.file_id),
             "native_coverage_dependency_identity_unavailable")
    return {"volume": identity.volume, "file_id": bytes(identity.file_id).hex(),
            **{name: getattr(after, name) for name in fields}}


def _identity(path):
    before = path.lstat()
    _require(stat.S_ISREG(before.st_mode) and not getattr(before, "st_file_attributes", 0) & 0x400,
             "native_coverage_dependency_not_regular")
    stamp = _stamp(before)
    with path.open("rb") as handle:
        opened = _stamp(os.fstat(handle.fileno()))
        # Windows can report different ctime values for the same path and descriptor.
        _require(all(opened[key] == value for key, value in stamp.items()
                     if os.name != "nt" or key != "ctime_ns"), "native_coverage_dependency_drift")
        windows = _windows_identity(handle) if os.name == "nt" else None
        _require(_stamp(os.fstat(handle.fileno())) == opened, "native_coverage_dependency_drift")
    _require(_stamp(path.lstat()) == stamp, "native_coverage_dependency_drift")
    return dict(stamp, windows=windows)


def _check_engine_source(relative, digest, size, reason):
    _require(relative.endswith(".py") and size <= 8 * 1024**2, "native_coverage_engine_source_invalid")
    path = _file(_PACKAGE, relative)
    before = _stamp(path.stat())
    with path.open("rb") as handle:
        raw = handle.read(size + 1)
    _require(len(raw) == size and hashlib.sha256(raw).hexdigest() == digest and _stamp(path.stat()) == before,
             reason)


def _approved_grammar():
    # The store is common to every native response and selects one complete approval set.
    # Checking all claimed dependencies later prevents a mixed-version install from qualifying.
    anchor = "stock_shared_store.py"
    candidates = [(grammar[anchor], grammar) for grammar in (_APPROVED_GRAMMAR, _LEGACY_APPROVED_GRAMMAR)]
    path = _file(_PACKAGE, anchor)
    size = path.stat().st_size
    _require(any(size == key[1] for key, _ in candidates), "native_coverage_engine_not_approved")
    with path.open("rb") as handle:
        raw = handle.read(size + 1)
    identity = hashlib.sha256(raw).hexdigest(), len(raw)
    for key, grammar in candidates:
        if identity == key:
            return grammar
    raise _EvidenceError("native_coverage_engine_not_approved")


def _validate_engine(engine):
    _require(engine["schema"] == _ENGINE and engine["fingerprint"] == _digest({"schema": _ENGINE, "files": engine["files"]}),
             "native_coverage_engine_digest_mismatch")
    files = engine["files"]
    _require(isinstance(files, list) and len(files) <= 256, "native_coverage_engine_file_limit")
    names = [item["path"] for item in files]
    _require(names == sorted(set(names)) and _ENGINE_FILES <= set(names), "native_coverage_engine_files_incomplete")
    grammar = _approved_grammar()
    for value in files:
        relative, digest, size = _claim(value, "path")
        _require(relative in grammar, "native_coverage_engine_module_unapproved")
        _require(grammar[relative] == (digest, size),
                 "native_coverage_engine_approval_mismatch")
        _check_engine_source(relative, digest, size, "native_coverage_engine_source_changed")


def _validate_stock_info(value):
    evidence = value["evidence"]
    pairs = evidence.get("ordinary_pair_count")
    _require(value["reason"] == "native_snapshot_and_current_ordinary_identity_verified"
             and evidence.get("ordinary_identity_verified") is True
             and type(pairs) is int and pairs > 0 and type(evidence.get("ordinary_scope_pair_count")) is int
             and pairs == evidence["ordinary_scope_pair_count"], "native_coverage_stock_info_identity_unproved")
    try:
        days = [evidence[key] for key in ("source_asof", "classification_verified_asof")]
        times = [datetime.fromisoformat(evidence[key]) for key in ("source_observed_at", "classification_observed_at")]
        _require(all(date.fromisoformat(day).isoformat() == day for day in days)
                 and all(clock.utcoffset() is not None for clock in times), "native_coverage_stock_info_clock_unproved")
    except (KeyError, TypeError, ValueError) as exc:
        raise _EvidenceError("native_coverage_stock_info_clock_unproved") from exc


def _day(value):
    parsed = date.fromisoformat(value)
    _require(parsed.isoformat() == value, "native_coverage_session_not_canonical")
    return parsed


def _validate_proved_window(request, evidence):
    window = request["sessions_by_market"]
    _require(set(window) == set(_MARKETS) and evidence.get("window_sha256") == _digest(window),
             "native_coverage_exact_window_mismatch")
    for market in _MARKETS:
        days = window[market]
        _require(isinstance(days, list) and len(days) == 253 and days == sorted(set(days))
                 and days[-1] == request["analysis_asof_by_market"][market],
                 "native_coverage_exact_window_mismatch")
        for day in days:
            _day(day)
    return window


def _validate_calendar(request, evidence):
    verified_asof = request["calendar"]["verified_asof"]
    _day(verified_asof)
    expected = {"historical_by_market": dict.fromkeys(_MARKETS, 253),
                "future_by_market": dict.fromkeys(_MARKETS, 63),
                "future_missing_by_market": dict.fromkeys(_MARKETS, 0),
                "future_required": 63, "calendar_verified_asof": verified_asof}
    _require(request["calendar"].get("future_targets_verified") is True
             and all(_canonical(evidence.get(key)) == _canonical(value) for key, value in expected.items()),
             "native_coverage_calendar_axes_unproved")


def _validate_price(evidence, scope):
    _require(isinstance(scope, dict) and bool(scope.get("allowed_stock_market_pairs")),
             "native_coverage_price_scope_unproved")
    pairs = len(scope["allowed_stock_market_pairs"])
    expected = {"required_pairs": pairs, "assessed_pairs": pairs, "required_pair_sessions": pairs * 253,
                "missing_price_keys": 0, "pairs_with_missing_price_keys": 0}
    _require(all(type(evidence.get(key)) is int and evidence[key] == count for key, count in expected.items())
             and evidence.get("sealed_assessment_basis") == "finite_positive_adjusted_close_only"
             and evidence.get("current_price_window_verified") is True and evidence.get("price_body_rehashed") is True
             and evidence.get("body_conflicts_by_reason") == {}, "native_coverage_price_window_unproved")


def _validate_event_window(evidence, window):
    start = min(days[0] for days in window.values())
    end = max(days[-1] for days in window.values())
    days = (_day(end) - _day(start)).days + 1
    _require(evidence.get("event_span") == [start, end]
             and _day(evidence["confirm_through"]) >= _day(end) and evidence.get("pending_tail") == []
             and all(type(evidence.get(key)) is int and evidence[key] == days
                     for key in ("required_event_days", "proved_event_days")),
             "native_coverage_event_window_unproved")


def _validate_event_anchors(route, evidence, request, proved):
    anchors = evidence.get("anchors")
    _require(isinstance(anchors, dict) and set(anchors) == set(_EVENT_ANCHORS),
             "native_coverage_event_anchors_unproved")
    for anchor in _EVENT_ANCHORS:
        counts = anchors[anchor]
        _require(isinstance(counts, dict) and type(counts.get("required")) is int and counts["required"] >= 0
                 and type(counts.get("proved")) is int and counts["proved"] == counts["required"]
                 and counts.get("unproved_by_reason") == {}, "native_coverage_event_anchors_unproved")
    counterpart = next(value for value in _EVENT_ROUTES if value != route)
    unmatched = evidence.get("unmatched_counterpart_keys")
    _require(evidence.get("cross_route_dependencies") == [counterpart] and type(unmatched) is int and unmatched == 0,
             "native_coverage_event_dependency_mismatch")
    _require(_route_claims(request["routes"][counterpart], require_coverage=True) <= proved,
             "native_coverage_event_dependencies_missing")


def _validate_official_window(request, evidence):
    window = request["sessions_by_market"]
    _require(all(len(days) == 253 for days in window.values()) and evidence == {
        "required_units": 506, "proved_units": 506, "proved_by_market": {"TWSE": 253, "TPEX": 253},
        "missing_by_reason": {}, "window_sha256": _digest(window)}, "native_coverage_official_window_mismatch")


def _route_claims(requested, *, require_coverage=False):
    claims = {_claim(requested["artifact"], "path")}
    coverage = requested["coverage_ref"]
    _require(not require_coverage or coverage is not None, "native_coverage_route_completion_unproved")
    if coverage is not None:
        claims.add(_claim(coverage, "ref" if "ref" in coverage else "path"))
    return claims


def _validate_response(response, request, request_sha, *, scope=None):
    _require(response["schema"] == _RESPONSE and response["head"] == request["head"]
             and response["request_sha256"] == request_sha and response["response_sha256"] == _digest(
                 {key: value for key, value in response.items() if key != "response_sha256"}),
             "native_coverage_response_binding_mismatch")
    _validate_engine(response["engine"])
    dependencies = response["physical_dependencies"]
    _require(isinstance(dependencies, list) and len(dependencies) <= 2048, "native_coverage_dependency_limit")
    names = [item["ref"] for item in dependencies]
    _require(names == sorted(set(names)), "native_coverage_dependency_duplicates")
    proved = set()
    for dependency in dependencies:
        relative, digest, size = _claim(dependency, "ref")
        identity = _identity(_file(_STORE, relative))
        _require(identity == dependency["identity"] and identity["size"] == size, "native_coverage_dependency_drift")
        proved.add((relative, digest, size))
    head = request["head"]
    expected = {(f'_manifests/{head["sha256"]}.json', head["sha256"], head["size"])}
    expected.update(_claim(request[key], "ref") for key in _HEAD_REFS)
    _require(expected <= proved and set(response["routes"]) == set(_ROUTES), "native_coverage_response_authority_incomplete")
    for route, value in response["routes"].items():
        requested = request["routes"][route]
        _require(value["artifact"] == requested["artifact"] and value["coverage_ref"] == requested["coverage_ref"]
                 and value["status"] in {"VERIFIED", "PARTIAL", "UNKNOWN"} and isinstance(value["reason"], str)
                 and isinstance(value["evidence"], dict) and all(value[key] is None or type(value[key]) is bool for key in _FLAGS),
                 "native_coverage_route_binding_mismatch")
        positive = any(value[key] is True for key in _FLAGS)
        if route not in {_OFFICIAL, _STOCK_INFO} and (positive or value["status"] == "VERIFIED"):
            _require(_route_claims(requested, require_coverage=True) <= proved,
                     "native_coverage_route_dependencies_missing")
            evidence = value["evidence"]
            window = _validate_proved_window(request, evidence)
            verified = value["status"] == "VERIFIED"
            _require(value["coverage_verified"] is True and (value["completion_verified"] is True) == verified,
                     "native_coverage_route_completion_unproved")
            if route == _CALENDAR:
                _validate_calendar(request, evidence)
            elif route == _PRICE:
                _require(verified, "native_coverage_price_window_unproved")
                _validate_price(evidence, scope)
            else:
                _validate_event_window(evidence, window)
                if verified:
                    _validate_event_anchors(route, evidence, request, proved)
        elif value["status"] == "VERIFIED" and positive:
            _require(_route_claims(requested) <= proved, "native_coverage_route_dependencies_missing")
            if route == _OFFICIAL:
                _validate_official_window(request, value["evidence"])
            elif route == _STOCK_INFO:
                _validate_stock_info(value)


def _provider_env():
    return {key: value for key, value in os.environ.items() if key.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}


def _content_sha256(path, size):
    with path.open("rb") as handle:
        before = _stamp(os.fstat(handle.fileno()))
        _require(before["size"] == size, "native_coverage_content_size_changed")
        digest = hashlib.sha256()
        remaining = size
        while remaining:
            block = handle.read(min(remaining, 1024**2))
            _require(bool(block), "native_coverage_content_size_changed")
            digest.update(block)
            remaining -= len(block)
        _require(not handle.read(1) and _stamp(os.fstat(handle.fileno())) == before,
                 "native_coverage_content_changed")
    return digest.hexdigest()


def _runtime_file_sha(root, relative, *, optional=False):
    try:
        path = _file(root, relative)
        before = _stamp(path.stat())
        digest = _content_sha256(path, before["size"])
        _require(_stamp(path.stat()) == before, "native_coverage_runtime_file_changed")
        return digest
    except FileNotFoundError:
        if optional:
            return None
        raise


def _interpreter_binding(executable, grammar):
    # The venv redirector is not the base interpreter. Bind only its startup
    # configuration and files named by the approved producer grammar.
    venv = executable.parent.parent
    config = _file(venv, "pyvenv.cfg")
    with config.open("rb") as handle:
        raw = handle.read(4097)
    pairs = [tuple(part.strip() for part in line.split("=", 1))
             for line in raw.decode("utf-8").splitlines() if line.strip()]
    settings = dict(pairs)
    version = re.fullmatch(r"(\d+)\.(\d+)\.\d+", settings["version"])
    _require(len(raw) <= 4096 and len(settings) == len(pairs)
             and settings["include-system-site-packages"].lower() == "false"
             and version is not None, "native_coverage_runtime_layout_unsupported")
    base = Path(settings["home"])
    _require(base.is_absolute() and not str(base).startswith(("\\\\", "//"))
             and Path(settings["executable"]) == base / "python.exe",
             "native_coverage_runtime_layout_unsupported")
    tag = "".join(version.groups())
    for root in (base, executable.parent):
        for name in ("python._pth", f"python{tag}._pth"):
            _require(not os.path.lexists(root / name), "native_coverage_runtime_import_path_unsupported")
    site = venv / "Lib/site-packages"
    for directory in (site.parent, site):
        info = directory.lstat()
        _require(stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400,
                 "native_coverage_runtime_import_path_unsupported")
    startup = sorted(site.glob("*.pth"))
    _require(len(startup) == 1, "native_coverage_runtime_import_path_unsupported")
    editable = _file(site, startup[0].name)
    with editable.open("rb") as handle:
        pth = handle.read(4097)
    _require(len(pth) <= 4096 and pth.decode("utf-8").splitlines() == [str(_PACKAGE.parent)],
             "native_coverage_runtime_import_path_unsupported")
    bytecode = {}
    for relative in grammar:
        source = PurePosixPath(relative)
        cache_path = source.parent / "__pycache__" / f"{source.stem}.cpython-{tag}.pyc"
        bytecode[relative] = _runtime_file_sha(_PACKAGE, cache_path.as_posix(), optional=True)
    return {"config": hashlib.sha256(raw).hexdigest(), "import_path": [editable.name, hashlib.sha256(pth).hexdigest()],
            "base_path": str(base), "python": _runtime_file_sha(base, "python.exe"),
            "python_dll": _runtime_file_sha(base, f"python{tag}.dll"), "producer_bytecode": bytecode}


def _session_engine(executable):
    try:
        grammar = _approved_grammar()
        # Only this producer grammar is reviewed for complete immutable dependencies.
        if grammar != _APPROVED_GRAMMAR:
            return None
        for relative, (digest, size) in grammar.items():
            _check_engine_source(relative, digest, size, "native_coverage_engine_not_approved")
        return _digest({"executable": str(executable),
                        "executable_sha256": _runtime_file_sha(_UPDATER, executable.relative_to(_UPDATER).as_posix()),
                        "runtime": _interpreter_binding(executable, grammar), "grammar": grammar,
                        "module": _MODULE, "cwd": str(_UPDATER), "env": _provider_env()})
    except _INVALID_EVIDENCE:
        return None


def _selected_session_bucket():
    # The selected callers already load runtime. Do not import it for other consumers.
    runtime = sys.modules.get("stock_daily_candidate_runtime")
    bucket = getattr(runtime, "_selected_session_bucket", None)
    return bucket(_SESSION_BUCKET) if bucket is not None else None


def _complete_response(response, request):
    # PARTIAL due only to archived publication status can still have complete
    # physical proofs. Never admit a partial calculation or a provider error.
    try:
        if set(response["routes"]) != set(_ROUTES):
            return False
        proved = {_claim(item, "ref") for item in response["physical_dependencies"]}
        for route in _ROUTES:
            value = response["routes"][route]
            if not _route_claims(request["routes"][route], require_coverage=True) <= proved:
                return False
            if value["status"] == "VERIFIED" and all(value[flag] is True for flag in _FLAGS):
                continue
            if (value["status"] != "PARTIAL" or value["coverage_verified"] is not True
                    or value["completion_verified"] is not False):
                return False
            if route == _OFFICIAL and value["reason"] == "published_official_market_status_partial":
                _validate_official_window(request, value["evidence"])
            elif route in _EVENT_ROUTES and value["reason"] == "published_event_status_partial":
                _validate_event_anchors(route, value["evidence"], request, proved)
            elif route != _CALENDAR or value["reason"] != "published_calendar_status_partial":
                return False
        return True
    except _INVALID_EVIDENCE:
        return False


def _recheck_dependency_bytes(response):
    for dependency in response["physical_dependencies"]:
        relative, digest, size = _claim(dependency, "ref")
        path = _file(_STORE, relative)
        _require(path.stem == digest and _identity(path) == dependency["identity"]
                 and _content_sha256(path, size) == digest, "native_coverage_dependency_content_changed")


def _session_response(bucket, executable, executable_stamp, wire, request, request_sha, scope, calendar, policy):
    entry = bucket.pop("last", None)
    try:
        key = (wire, str(_STORE), _digest((scope, calendar, policy)))
    except _INVALID_EVIDENCE:
        key = None
    if key is not None and entry is not None and entry[0] == key:
        try:
            response = json.loads(entry[2].decode("utf-8"), object_pairs_hook=_no_duplicates)
            _require(_complete_response(response, request), "native_coverage_session_response_incomplete")
            _recheck_dependency_bytes(response)
            _require(_session_engine(executable) == entry[1], "native_coverage_provider_changed")
            _validate_response(response, request, request_sha, scope=scope)
            _require(_stamp(executable.stat()) == executable_stamp, "native_coverage_provider_changed")
        except _INVALID_EVIDENCE:
            pass  # The fresh provider decides whether the original contract still holds.
        else:
            return response, entry
    engine = _session_engine(executable) if key is not None else None
    response = _invoke(wire)
    _validate_response(response, request, request_sha, scope=scope)
    _require(_stamp(executable.stat()) == executable_stamp, "native_coverage_provider_changed")
    if engine is not None and _complete_response(response, request) and _session_engine(executable) == engine:
        frozen = json.dumps(response, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
        entry = (key, engine, frozen)
    else:
        entry = None
    return response, entry


def _invoke(request_bytes):
    executable = _file(_UPDATER, _PYTHON.relative_to(_UPDATER).as_posix())
    for relative, (digest, size) in _approved_grammar().items():
        _check_engine_source(relative, digest, size, "native_coverage_engine_not_approved")
    result = subprocess.run([str(executable), "-I", "-B", "-X", "utf8", "-m", _MODULE], input=request_bytes,
        capture_output=True, timeout=180, check=False, cwd=str(_UPDATER), env=_provider_env(),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        code = None
        if 0 < len(result.stderr) <= 512:
            try:
                document = json.loads(result.stderr.decode("utf-8"), object_pairs_hook=_no_duplicates)
                if isinstance(document, dict) and set(document) == {"code"}:
                    code = document["code"]
            except ValueError:
                pass
        if not isinstance(code, str) or not re.fullmatch(r"c0_native_coverage_[a-z0-9_]{1,80}", code):
            code = "native_coverage_provider_nonzero_exit"
        raise _EvidenceError(code)
    _require(0 < len(result.stdout) <= 2 * 1024**2, "native_coverage_response_size_invalid")
    return json.loads(result.stdout.decode("utf-8"), object_pairs_hook=_no_duplicates)


def _request(published_refs, catalog, scope, analysis_by_market, axes, calendar):
    request = {"schema": _REQUEST, **published_refs, "analysis_asof_by_market": {}, "sessions_by_market": {}, "routes": {}}
    verified = calendar.get("calendar_verified_by_market") or {}
    for market, scope_market in (("TWSE", "TWSE"), ("TPEX", "TPEx")):
        actual = analysis_by_market[market]
        days = list(scope["markets"][scope_market]["historical_sessions"][-253:])
        if days and days[-1] > actual:
            days = [day for day in axes.get(market, ()) if day <= actual][-253:]
        if (verified.get(market) is not True or len(days) != 253 or days[-1] != actual
                or days != sorted(set(days))):
            days = []
        request["analysis_asof_by_market"][market] = actual
        request["sessions_by_market"][market] = days
    for route in _ROUTES:
        items = catalog.get(route, ())
        if not items:
            request["routes"][route] = {"artifact": None, "coverage_ref": None}
            continue
        item, = items
        _require(item.get("parent_identity") == request["head"]["sha256"] and Path(item["root"]) == _STORE,
                 "native_coverage_catalog_head_mismatch")
        artifact = item["artifact_descriptor"]
        request["routes"][route] = {"artifact": {key: artifact[key] for key in ("path", "sha256", "size")},
                                     "coverage_ref": item["metadata"].get("coverage_ref")}
    return request


def enrich_native_coverage(sources, published_refs, catalog, scope, analysis_by_market, axes, calendar, policy,
                           route_evidence, *, selected_single_build=False):
    """Add proof to missing diagnostic flags. Existing data and policy still decide eligibility."""
    if published_refs is None:
        return {"status": "unavailable", "reason": "native_coverage_immutable_head_unavailable"}
    try:
        windows = policy.get("route_windows") or {}
        applicable = {route for route, expected in _V1_WINDOWS.items()
                      if _canonical(windows.get(route)) == _canonical(expected)}
        if not applicable:
            return {"status": "unsupported", "reason": "native_coverage_policy_window_unsupported"}
        request = _request(published_refs, catalog, scope, analysis_by_market, axes, calendar)
        wire = _canonical(request)
        _require(len(wire) <= 262144, "native_coverage_request_size_invalid")
        request_sha = hashlib.sha256(wire).hexdigest()
        executable = _file(_UPDATER, _PYTHON.relative_to(_UPDATER).as_posix())
        executable_stamp = _stamp(executable.stat())
        bucket = _selected_session_bucket() if selected_single_build else None
        if bucket is not None:
            response, entry = _session_response(bucket, executable, executable_stamp, wire,
                request, request_sha, scope, calendar, policy)
        else:
            cached = getattr(sources, _MEMO, None)
            if isinstance(cached, tuple) and len(cached) == 3 and cached[:2] == (request_sha, executable_stamp):
                response = cached[2]
            else:
                response = _invoke(wire)
            _validate_response(response, request, request_sha, scope=scope)
            _require(_stamp(executable.stat()) == executable_stamp, "native_coverage_provider_changed")
    except subprocess.TimeoutExpired:
        return {"status": "unavailable", "reason": "native_coverage_provider_timeout"}
    except _EvidenceError as exc:
        return {"status": "unavailable", "reason": str(exc)}
    except _INVALID_PROVIDER_OR_EVIDENCE as exc:
        return {"status": "unavailable", "reason": "native_coverage_provider_or_evidence_invalid", "failure_type": type(exc).__name__}
    if bucket is None:
        try:
            setattr(sources, _MEMO, (request_sha, executable_stamp, response))
        except (AttributeError, TypeError):
            pass  # Some legacy read-only handles do not provide a memo slot.
    diagnostic = {}
    for route, value in response["routes"].items():
        promoted = []
        if (route in applicable and value["status"] == "VERIFIED" and route in route_evidence
                and str(route_evidence[route]["status"]).upper() == "SUCCESS"):
            native = catalog[route][0]["metadata"].get("metadata") or {}
            for key in _FLAGS:
                if key not in native and value[key] is True:
                    route_evidence[route][key] = True
                    promoted.append(key)
        diagnostic[route] = {key: value[key] for key in ("status", "reason", *_FLAGS, "evidence")}
        diagnostic[route]["policy_window_supported"] = route in applicable
        diagnostic[route]["promoted_flags"] = promoted
    if bucket is not None and entry is not None:
        bucket["last"] = entry
    return {"status": "verified_response", "request_sha256": request_sha,
            "engine_fingerprint": response["engine"]["fingerprint"], "routes": diagnostic}

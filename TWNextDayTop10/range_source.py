r"""Optional next-session high / low estimates for the pre-open H1 rows (read-only adapter).

The range head is hosted by MIX: code ``D:\MIX All\src\mixstock\range_head.py`` and the model pointer
``D:\TWStockData\program_data\mix\range_head\current.json``.  Top10 loads that module by path and feeds it the
published C0 panel it already holds, so Top10 and MIX show the same two prices for the same stock and day.

Everything here is optional.  A missing module or model, an unusable panel or any other error leaves the two price
columns empty; the reason is recorded in the report context (``range_head``) and the report is produced as usual.
Nothing is trained, fetched or written here.
"""
from __future__ import annotations

import importlib.util
import os
import warnings
from pathlib import Path

DEFAULT_MODULE = Path(r"D:\MIX All\src\mixstock\range_head.py")
MODULE_ENV = "TOP10_RANGE_HEAD_MODULE"   # isolated QA / tests: another copy of the module
ROOT_ENV = "TOP10_RANGE_HEAD_ROOT"       # isolated QA / tests: another model folder (holds current.json)
MODULE_NAME = "top10_mix_range_head"
SCHEMA = "top10-range-source-v1"
SOURCE_PREOPEN = "preopen"
PRICE_NOTE = "預估最高價、最低價是區間模型的中位估計，實際最高、最低各約有一半機會超出，不是保證區間；歷史不足的股票不提供。"
_MODULES = {}


def module_path():
    value = os.environ.get(MODULE_ENV)
    return Path(value) if value else DEFAULT_MODULE


def load_module(path=None):
    """The range head module, executed once per file version; raises when the file is unusable."""
    path = Path(path if path is not None else module_path()).resolve()
    stat = path.stat()
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    module = _MODULES.get(key)
    if module is None:
        spec = importlib.util.spec_from_file_location(MODULE_NAME, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _MODULES.clear()
        _MODULES[key] = module
    return module


def band_function():
    """The module's ``price_band(close, expected_return, up, down)``, or None when it cannot be loaded."""
    try:
        return load_module().price_band
    except Exception:  # optional feature: rows then show no high / low
        return None


def _reason(exc):
    return (type(exc).__name__ + ": " + str(exc))[:300]


def _empty_info(reason=None):
    return {"schema": SCHEMA, "status": "unavailable", "reason": reason, "rows": 0, "attached_rows": 0,
            "module": None, "module_sha256": None, "model_sha256": None, "asof": None}


def estimate(panel, asof=None):
    """(values, info): values maps (stock_id, MARKET, 'YYYY-MM-DD') to (up, down).  Never raises.

    ``asof`` is the snapshot's signal day: sessions after it are ignored, so an older snapshot that is reused
    today still gets the estimates of its own day (the same rule as MIX).
    """
    info = _empty_info()
    try:
        path = module_path().resolve()
        info["module"] = str(path)
        module = load_module(path)
        info["module_sha256"] = module.sha256_file(path)
        root = os.environ.get(ROOT_ENV)
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            values, head = module.estimate(panel, root=Path(root) if root else None, asof=asof)
        for key in ("status", "reason", "model_sha256", "trained_through", "holdout", "rows", "asof"):
            info[key] = head.get(key)
        info["head_schema"] = head.get("schema")
        # Kept, not hidden: for example a model saved by another scikit-learn patch version.
        notes = sorted({type(item.message).__name__ + ": " + str(item.message)[:160] for item in caught})
        if notes:
            info["warnings"] = notes[:5]
        return (values if info["status"] == "ok" and isinstance(values, dict) else {}), info
    except Exception as exc:  # optional feature: record the reason, never block the report
        info.update(status="unavailable", reason=_reason(exc), rows=0)
        return {}, info


def attach(predictions, panel):
    """(frame, info): pre-open rows gain ``range_up`` / ``range_down`` when their own signal day has an estimate.

    The input frame is not modified.  Rows of any other source, and stocks without an estimate for exactly that
    day, keep empty values, so the report shows the two prices as not provided for them.
    """
    try:
        days = predictions["snapshot_signal_date"] if "snapshot_signal_date" in predictions else predictions["date"]
        keys = [(str(stock), str(market).upper(), str(day)[:10]) if source == SOURCE_PREOPEN else None
                for stock, market, day, source in zip(predictions["stock_id"], predictions["market"], days,
                                                      predictions["model_source"])]
        signal = max((key[2] for key in keys if key is not None), default=None)
    except Exception as exc:  # optional feature: record the reason, never block the report
        return predictions, _empty_info(_reason(exc))
    if signal is None:
        return predictions, _empty_info("no pre-open rows to estimate")
    values, info = estimate(panel, asof=signal)
    if not values:
        return predictions, info
    try:
        pairs = [values.get(key) if key is not None else None for key in keys]
        frame = predictions.copy()
        frame["range_up"] = [pair[0] if pair is not None else float("nan") for pair in pairs]
        frame["range_down"] = [pair[1] if pair is not None else float("nan") for pair in pairs]
        info["attached_rows"] = sum(pair is not None for pair in pairs)
        return frame, info
    except Exception as exc:  # optional feature: record the reason, never block the report
        info.update(status="unavailable", reason=_reason(exc), attached_rows=0)
        return predictions, info

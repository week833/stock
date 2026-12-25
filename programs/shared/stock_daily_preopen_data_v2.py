"""Partition-aware I/O for the pinned preopen formulas."""
from __future__ import annotations

from contextvars import ContextVar
from hashlib import sha256
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

import pandas as pd

import stock_cache_lifecycle as cache_lifecycle
import stock_market_daily_reader as market_daily_reader


# MIX A and existing replay scripts still import the original source by this SHA.
_FORMULA = Path(__file__).with_name("stock_daily_preopen_data.py")
_FORMULA_SHA256 = "bec6c7aa56fd696b79d64569350820f8fe5531d2c576df56c99fea144f727a5f"
_original_bytes = _FORMULA.read_bytes()
if sha256(_original_bytes).hexdigest() != _FORMULA_SHA256:
    raise ImportError("preopen_formula_sha256_mismatch")
_formula = {"__file__": str(_FORMULA), "__name__": __name__}
exec(compile(_original_bytes, str(_FORMULA), "exec"), _formula)
del _original_bytes

_load_legacy = _formula["load_object"]
_central = ContextVar("preopen_data_central", default=None)

CENTRAL = _formula["CENTRAL"]
HISTORIC_HEAD = _formula["HISTORIC_HEAD"]


def __getattr__(name):
    try:
        return _formula[name]
    except KeyError:
        raise AttributeError(name) from None


def load_object(entry, cols, cache_dir, central=None):
    """Use the unchanged legacy loader unless the pinned entry declares partitions."""
    central = central if central is not None else (_central.get() or CENTRAL)
    if not market_daily_reader.is_partitioned(entry):
        return _load_legacy(entry, cols, cache_dir, central)
    central, cache_dir = Path(central), Path(cache_dir)
    digest = entry["sha256"]
    sig = sha256(_formula["json"].dumps(cols).encode()).hexdigest()[:10]
    cache = cache_dir / "objects" / f"{digest}_{sig}.parquet"
    registry = cache_lifecycle.source_registry(central)
    with cache_lifecycle.catalog_lock(registry):
        lease = cache_lifecycle.CacheLease(
            registry, "source-" + digest, already_locked=True,
            physical_refs=market_daily_reader.physical_refs(central, entry),
        )
    with lease, cache_lifecycle.CacheLease(cache_dir, cache.name):
        with cache_lifecycle.file_lock(cache_dir / "locks" / (cache.name + ".build.lock")):
            if cache.exists():
                frame = pd.read_parquet(cache)
                # The legacy loader stores an empty table under this name when it meets a partition descriptor.
                if entry.get("record_count") in (None, len(frame)):
                    return frame
            try:
                records = iter(market_daily_reader.iter_rows(central, entry))
                batches = [
                    pd.DataFrame.from_records(batch, columns=cols)
                    for batch in iter(lambda: list(islice(records, 65536)), [])
                ]
            except (OSError, ValueError, TypeError) as exc:
                raise _formula["PreopenDataError"](f"partitioned object invalid: {digest}") from exc
            frame = pd.concat(batches, ignore_index=True) if batches else pd.DataFrame(columns=cols)
            cache.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(prefix=cache.name + ".", suffix=".tmp", dir=cache.parent,
                                    delete=False) as handle:
                tmp = Path(handle.name)
            try:
                frame.to_parquet(tmp, index=False)
                with cache_lifecycle.catalog_lock(cache_dir):
                    tmp.replace(cache)
            finally:
                tmp.unlink(missing_ok=True)
            return frame


def load_inputs(cache_dir, head_sha=None, historic_sha=HISTORIC_HEAD, central=CENTRAL):
    token = _central.set(Path(central))
    try:
        return _formula["load_inputs"](cache_dir, head_sha, historic_sha, central)
    finally:
        _central.reset(token)


def build_prices(cur_routes, hist_routes, cache_dir, cur_sha, hist_sha, *, central=None):
    token = _central.set(Path(central) if central is not None else _central.get())
    try:
        return _formula["build_prices"](cur_routes, hist_routes, cache_dir, cur_sha, hist_sha)
    finally:
        _central.reset(token)


# All original formula functions share this private namespace; only the I/O seam changes.
_formula["load_object"] = load_object

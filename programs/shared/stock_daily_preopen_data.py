"""Read-only loaders for the pre-open model: central content-addressed objects -> DataFrames.

* Reads published D:\\TWStockData\\shared_market_data without changing its data/head; reader leases
  use the shared query lifecycle registry. The current head is pinned once
  per run (sha256 of _metadata\\stock_data_current.json); immutable objects are sha-verified.
* Prices: the 5-year price objects of the preserved head HISTORIC_HEAD are stitched with the
  current head (same rule as the validated research builder build_data.py, incl. the fix that
  keeps delisted stocks), because the current head only retains ~18 months of prices.
* Stitch repair: a daily return the stitch got wrong (it differs from the official unadjusted close
  return, corrected on ex-dates by finmind_dividend_result, while the own return of the historic or the
  current object over the same two dates agrees with that raw return) is set to the confirmed own
  return by rescaling the stock's earlier rows; later rows keep their level. The factors must be finite and
  positive and keep every finite positive price finite and positive, else the repair is skipped. Summary in
  LAST_STITCH_REPAIR_REPORT / provenance["stitch_repair"]; a missing route only skips the repair.
* Parsed objects are cached as parquet under <root>\\cache\\objects keyed by object sha.
* US session helpers decide whether last night's US close is present ('ok'), there was no US
  session ('holiday'), or the central data is missing it ('missing').
"""
from __future__ import annotations

import contextlib
import datetime as dt
import gc
import hashlib
import json
import os
import re
import tempfile
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

import stock_cache_lifecycle as cache_lifecycle

CENTRAL = Path(r"D:\TWStockData\shared_market_data")
HISTORIC_HEAD = cache_lifecycle.PREOPEN_HISTORIC_HEAD
PRICE_COLS = ["date", "stock_id", "open", "high", "low", "close", "Trading_Volume", "Trading_money"]
OFFICIAL_COLS = ["date", "stock_id", "market", "open", "high", "low", "close", "volume", "amount", "transactions", "name"]
US_GATE_INSTRUMENTS = ("us_sp500", "us_semiconductor", "us_nasdaq")
GLOBAL_VINTAGE_ATTR = "preopen_global_vintages.v1"
GLOBAL_COLS = ["date", "instrument", "adj_close", "close"]
_CLOCKED_GLOBAL = {"wti": "CL=F", "gold": "GC=F"}
_YAHOO_TIME_SCHEMA = "twstock-updater.yahoo-bar-time.v2"
_TAIPEI = dt.timezone(dt.timedelta(hours=8))
DIVIDEND_ROUTE = "finmind_dividend_result"
DIVIDEND_COLS = ["date", "stock_id", "before_price", "after_price"]
STITCH_REPAIR_TOL = float(np.log1p(0.01))  # |log return gap| > 1% against the confirmed raw return is a stitch error
STITCH_REPAIR_DETAIL = 50  # repaired returns listed in the report (the full list is hashed)

# NYSE full-day closures (source: NYSE holiday calendar as published for 2025-2027; Jan 9 2025 was the
# national day of mourning). Used only to tell a US holiday from missing central data.
NYSE_HOLIDAYS = {
    dt.date(2025, 1, 1), dt.date(2025, 1, 9), dt.date(2025, 1, 20), dt.date(2025, 2, 17), dt.date(2025, 4, 18),
    dt.date(2025, 5, 26), dt.date(2025, 6, 19), dt.date(2025, 7, 4), dt.date(2025, 9, 1), dt.date(2025, 11, 27),
    dt.date(2025, 12, 25),
    dt.date(2026, 1, 1), dt.date(2026, 1, 19), dt.date(2026, 2, 16), dt.date(2026, 4, 3), dt.date(2026, 5, 25),
    dt.date(2026, 6, 19), dt.date(2026, 7, 3), dt.date(2026, 9, 7), dt.date(2026, 11, 26), dt.date(2026, 12, 25),
    dt.date(2027, 1, 1), dt.date(2027, 1, 18), dt.date(2027, 2, 15), dt.date(2027, 3, 26), dt.date(2027, 5, 31),
    dt.date(2027, 6, 18), dt.date(2027, 7, 5), dt.date(2027, 9, 6), dt.date(2027, 11, 25), dt.date(2027, 12, 24),
}


class PreopenDataError(RuntimeError):
    pass


def _sha256_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


class _LeasedRoutes(dict):
    """A dict-compatible pinned head whose source files stay live while in use."""
    def __init__(self, values, lease, *, global_read=None):
        super().__init__(values)
        self._reader_lease = lease
        self._global_read = global_read

    def close(self):
        if self._reader_lease is not None:
            self._reader_lease.close()
            self._reader_lease = None

    def __del__(self):
        with contextlib.suppress(OSError, AttributeError):
            self.close()


def read_head(sha=None, central=CENTRAL):
    """Pin the selected head and its payloads before the GC can retire them."""
    root = Path(central)
    registry = cache_lifecycle.source_registry(root)
    with cache_lifecycle.catalog_lock(registry):
        if sha is None:
            raw = (root / "_metadata" / "stock_data_current.json").read_bytes()
            sha = _sha256_bytes(raw)
        else:
            raw = (root / "_manifests" / f"{sha}.json").read_bytes()
            if _sha256_bytes(raw) != sha:
                raise PreopenDataError(f"manifest sha mismatch for head {sha}")
        manifest = json.loads(raw)
        routes = {d.get("route_id"): d for d in manifest.get("datasets", [])}
        wanted = {"finmind_price_adj", "official_market_daily"} if sha == HISTORIC_HEAD else set(routes)
        refs = [dict(root=str(root), ref={"ref": entry["path"], "sha256": entry["sha256"],
                    "size": entry["size"]}, expand=False, route_ids=[route])
                for route, entry in routes.items() if route in wanted]
        archive = root / "_manifests" / (sha + ".json")
        if archive.is_file():
            refs.append(dict(root=str(root), ref={"ref": archive.relative_to(root).as_posix(),
                "sha256": sha, "size": len(raw)}, expand=False))
        lease = cache_lifecycle.CacheLease(registry, "source-" + sha,
            physical_refs=refs, already_locked=True)
        read_at = dt.datetime.now(dt.timezone.utc).isoformat()
        return sha, _LeasedRoutes(routes, lease, global_read={
            "central": str(root), "head_sha256": sha, "read_at": read_at}), manifest


def live_shared_data_references(shared_root=CENTRAL):
    return cache_lifecycle.live_shared_data_references(shared_root)


def prune_preopen_cache(cache_dir, *, central=CENTRAL, retained_objects=(), retained_cache_refs=(), apply=False):
    """Retire only superseded, rebuildable parquet files; dry-run is read-only."""
    root, objects = Path(cache_dir), Path(cache_dir) / "objects"
    report = dict(apply=bool(apply), removed=[], candidates=[], retained=[], unknown=[], stale_leases=[])
    with contextlib.ExitStack() as locks:
        if apply:
            locks.enter_context(cache_lifecycle.catalog_lock(cache_lifecycle.source_registry(central)))
            locks.enter_context(cache_lifecycle.catalog_lock(root))
        try:
            keep = set(retained_objects) | cache_lifecycle.publication_objects(central)
            historic, _ = cache_lifecycle.publication_metadata(central, HISTORIC_HEAD)
            keep.update(entry["sha256"] for entry in historic["datasets"]
                if entry.get("route_id") in {"finmind_price_adj", "official_market_daily"})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            report["unknown"].append(dict(path=str(central), reason=str(exc)))
            return report
        active, unknown, stale = cache_lifecycle.active_leases(root, apply=apply)
        records, source_unknown, source_stale = cache_lifecycle.active_lease_records(
            cache_lifecycle.source_registry(central), apply=apply)
        for record in records:
            for reference in record.get("physical_refs", ()):
                claim = reference.get("ref") if isinstance(reference, dict) else None
                if (isinstance(claim, dict) and isinstance(claim.get("sha256"), str)
                        and os.path.normcase(str(Path(reference.get("root", "")).resolve()))
                            == os.path.normcase(str(Path(central).resolve()))):
                    keep.add(claim["sha256"])
        report["unknown"].extend(unknown + source_unknown)
        report["stale_leases"] = stale + source_stale
        retained_names = set()
        for reference in retained_cache_refs:
            raw = reference.get("path", reference.get("ref")) if isinstance(reference, dict) else reference
            if isinstance(raw, dict):
                raw = raw.get("path", raw.get("ref"))
            if isinstance(raw, str):
                retained_names.add(Path(raw).name)
        if not objects.exists():
            return report
        for path in objects.iterdir():
            match = re.fullmatch(r"([0-9a-f]{64})_[0-9a-f]{10}\.parquet", path.name)
            if not match or not path.is_file():
                report["unknown"].append(dict(path=str(path), reason="cache_item_not_owned"))
                continue
            if match[1] in keep or path.name in active or path.name in retained_names:
                report["retained"].append(str(path))
                continue
            report["candidates"].append(str(path))
            if apply:
                try:
                    cache_lifecycle.unlink_cache_file(root, path)
                    report["removed"].append(str(path))
                except OSError as exc:
                    report["unknown"].append(dict(path=str(path), reason=str(exc)))
    return report


LAST_CACHE_PRUNE_REPORT = None


def load_object(entry, cols, cache_dir, central=CENTRAL):
    """Reuse one object/column cache and retire obsolete versions after atomic commit."""
    global LAST_CACHE_PRUNE_REPORT
    sha = entry["sha256"]
    sig = hashlib.sha256(json.dumps(cols).encode()).hexdigest()[:10]
    cache_dir = Path(cache_dir)
    cache = cache_dir / "objects" / f"{sha}_{sig}.parquet"
    source_ref = dict(root=str(central), ref={"ref": entry["path"], "sha256": sha, "size": entry["size"]},
                      expand=False, route_ids=[entry.get("route_id")])
    with cache_lifecycle.CacheLease(cache_lifecycle.source_registry(central), "source-" + sha,
            physical_refs=[source_ref]), cache_lifecycle.CacheLease(cache_dir, cache.name):
        if cache.exists():
            return pd.read_parquet(cache)
        with cache_lifecycle.file_lock(cache_dir / "locks" / (cache.name + ".build.lock")):
            if cache.exists():
                return pd.read_parquet(cache)
            path = central / entry["path"]
            if not path.suffix:
                path = path.with_suffix(".json")
            if not path.exists():
                path = central / "_objects" / f"{sha}.json"
            raw = path.read_bytes()
            if _sha256_bytes(raw) != sha:
                raise PreopenDataError(f"object sha mismatch: {path}")
            data = json.loads(raw)
            del raw
            df = pd.DataFrame.from_records(data, columns=cols)
            del data
            gc.collect()
            cache.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=cache.name + ".", suffix=".tmp", dir=cache.parent)
            os.close(fd)
            try:
                df.to_parquet(temporary, index=False)
                with cache_lifecycle.catalog_lock(cache_dir):
                    os.replace(temporary, cache)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        try:
            LAST_CACHE_PRUNE_REPORT = prune_preopen_cache(cache_dir, central=central, apply=True)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            LAST_CACHE_PRUNE_REPORT = dict(apply=True, removed=[], candidates=[], retained=[],
                unknown=[dict(path=str(cache_dir), reason=str(exc))], stale_leases=[])
        return df


def _ordinary(ids):
    return ids.astype(str).str.fullmatch(r"[1-9]\d{3}")


def _to_date(s):
    return pd.to_datetime(s.astype(str), format="%Y%m%d")


def _route(routes, route_id, head):
    if route_id not in routes:
        raise PreopenDataError(f"route {route_id} missing in head {head[:12]}")
    return routes[route_id]


LAST_STITCH_REPAIR_REPORT = None


def _ex_log_factors(div):
    """Sum of log(after_price / before_price) per (stock_id, ex-date) of finmind_dividend_result."""
    d = div.copy()
    d["stock_id"] = d["stock_id"].astype(str)
    d = d[_ordinary(d["stock_id"])].copy()
    d["date"] = pd.to_datetime(d["date"].astype(str), format="%Y%m%d", errors="coerce")
    with np.errstate(divide="ignore", invalid="ignore"):
        d["lf"] = np.log(pd.to_numeric(d["after_price"], errors="coerce") / pd.to_numeric(d["before_price"], errors="coerce"))
    d = d[d["date"].notna() & np.isfinite(d["lf"])]
    return d.groupby(["stock_id", "date"])["lf"].sum()


def repair_stitch_returns(panel, old, new, ex_lf, tol=STITCH_REPAIR_TOL):
    """Set the false daily returns of the stitched ``panel`` (sorted by stock_id, date) to the confirmed own return.

    Returns are taken on the feature grid (previous row within 5 forward-filled sessions, as the feature builder
    does). A return is false when it differs by more than ``tol`` (log) from the official raw return, corrected on
    ex-dates by ``ex_lf``, while the own return of ``old`` (historic object) or ``new`` (current object) over the same
    two dates agrees with that raw return. Every earlier row of the stock is rescaled (open/high/low/close together)
    so the return equals the confirmed own return; later rows, hence the latest level, are untouched."""
    report = {"status": "applied", "tolerance_log": tol, "returns_checked": 0, "repaired": 0}
    if panel.empty:
        return panel, report
    dates = pd.DatetimeIndex(np.sort(panel["date"].unique()))
    stocks = np.sort(panel["stock_id"].unique())
    rows, cols = pd.Series(np.arange(len(dates)), index=dates), pd.Series(np.arange(len(stocks)), index=stocks)
    shape = (len(dates), len(stocks))

    def grid(df, value):
        out = np.full(shape, np.nan)
        df = df[df["date"].isin(dates) & df["stock_id"].isin(stocks)]
        out[rows.reindex(df["date"]).to_numpy(), cols.reindex(df["stock_id"]).to_numpy()] = df[value].to_numpy("float64")
        return out

    pr, pc = rows.reindex(panel["date"]).to_numpy(), cols.reindex(panel["stock_id"]).to_numpy()
    P, R = grid(panel, "adj_close"), grid(panel, "raw_close")
    O, N = grid(old[old["close"] > 0], "close"), grid(new[new["close"] > 0], "close")
    LF = np.zeros(shape)
    ex = ex_lf[ex_lf.index.get_level_values("stock_id").isin(stocks)]
    if len(ex):
        w = ex.rename("lf").reset_index().pivot_table(index="date", columns="stock_id", values="lf", aggfunc="sum")
        LF = w.reindex(index=w.index.union(dates), columns=stocks).fillna(0.0).cumsum().reindex(dates).to_numpy("float64")
    prev = np.where(np.isfinite(P), np.arange(shape[0], dtype="float64")[:, None], np.nan)
    prev = pd.DataFrame(prev).ffill(limit=5).shift(1).to_numpy()
    ii, jj = np.nonzero(np.isfinite(P) & np.isfinite(prev))
    pi = prev[ii, jj].astype(np.int64)
    with np.errstate(divide="ignore", invalid="ignore"):
        l_st = np.log(P[ii, jj] / P[pi, jj])
        l_old = np.log(O[ii, jj] / O[pi, jj])
        l_cur = np.log(N[ii, jj] / N[pi, jj])
        l_raw = np.log(R[ii, jj] / R[pi, jj]) - (LF[ii, jj] - LF[pi, jj])
    ok_old = np.isfinite(l_old) & (np.abs(l_old - l_raw) <= tol)
    ok_cur = np.isfinite(l_cur) & (np.abs(l_cur - l_raw) <= tol)
    bad = (np.abs(l_st - l_raw) > tol) & (ok_old | ok_cur)
    l_ref = np.where(ok_old, l_old, l_cur)
    C = np.zeros(shape)
    np.add.at(C, (ii[bad], jj[bad]), (l_st - l_ref)[bad])
    M = np.zeros(shape)
    M[:-1] = C[::-1].cumsum(axis=0)[::-1][1:]  # log factor of a row = sum over the corrected returns after it
    out = panel.copy()
    mult = np.exp(M[pr, pc])
    if not (np.isfinite(mult).all() and (mult > 0).all()):
        raise PreopenDataError("stitch repair factors are not all finite and positive")
    for c in ("adj_open", "adj_high", "adj_low", "adj_close"):
        base = out[c].to_numpy("float64")
        scaled = base * mult
        with np.errstate(invalid="ignore"):
            kept = np.array_equal(np.isfinite(base) & (base > 0), np.isfinite(scaled) & (scaled > 0))
        if not kept:
            raise PreopenDataError(f"stitch repair changed which {c} values are finite and positive")
        out[c] = scaled
    residual = int(((np.abs(l_st + M[ii, jj] - M[pi, jj] - l_raw) > tol) & (ok_old | ok_cur)).sum())
    k = np.flatnonzero(bad)
    now, before = np.isfinite(N[ii[k], jj[k]]), np.isfinite(N[pi[k], jj[k]])  # panel row from the current object?
    cat = np.where(now != before, "seam", np.where(now, "current_internal", "historic_internal"))
    detail = [{"stock_id": str(stocks[jj[x]]), "date": dates[ii[x]].strftime("%Y%m%d"),
               "prev_date": dates[pi[x]].strftime("%Y%m%d"), "category": str(c),
               "confirmed_by": "historic" if ok_old[x] else "current",
               "stitched_return": round(float(np.expm1(l_st[x])), 6), "repaired_return": round(float(np.expm1(l_ref[x])), 6)}
              for x, c in zip(k, cat)]
    moved = mult != 1.0
    report.update({
        "returns_checked": int(len(ii)), "repaired": int(len(k)),
        "repaired_stocks": int(len({d["stock_id"] for d in detail})),
        "by_category": {str(a): int(b) for a, b in zip(*np.unique(cat, return_counts=True))},
        "by_month": {str(a): int(b) for a, b in zip(*np.unique([d["date"][:6] for d in detail], return_counts=True))},
        "rescaled_rows": int(moved.sum()),
        "last_rescaled_date": panel.loc[moved, "date"].max().strftime("%Y%m%d") if moved.any() else None,
        "residual_false": residual, "finite_positive_checked": True, "detail": detail[:STITCH_REPAIR_DETAIL],
        "detail_sha256": hashlib.sha256(json.dumps(detail, sort_keys=True).encode()).hexdigest(),
    })
    return out, report


def build_prices(cur_routes, hist_routes, cache_dir, cur_sha, hist_sha):
    global LAST_STITCH_REPAIR_REPORT
    old = load_object(_route(hist_routes, "finmind_price_adj", hist_sha), PRICE_COLS, cache_dir)
    new = load_object(_route(cur_routes, "finmind_price_adj", cur_sha), PRICE_COLS, cache_dir)
    old, new = old.copy(), new.copy()
    for df in (old, new):
        df["stock_id"] = df["stock_id"].astype(str)
    old = old[_ordinary(old["stock_id"])].copy()
    new = new[_ordinary(new["stock_id"])].copy()
    old["date"] = _to_date(old["date"])
    new["date"] = _to_date(new["date"])
    for df in (old, new):
        for c in ["open", "high", "low", "close", "Trading_Volume", "Trading_money"]:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        df.drop_duplicates(["stock_id", "date"], keep="last", inplace=True)
    ov = old.merge(new[["stock_id", "date", "close"]], on=["stock_id", "date"], suffixes=("", "_new"))
    ov = ov[(ov["close"] > 0) & (ov["close_new"] > 0)].sort_values(["stock_id", "date"])
    ov["ratio"] = ov["close_new"] / ov["close"]
    first = ov.groupby("stock_id").head(5).groupby("stock_id")["ratio"].median().rename("scale")
    old = old.merge(first, on="stock_id", how="left")
    old["scale"] = old["scale"].fillna(1.0)
    # Presence wins per key, including a current value rejected by the final guard.
    current_keys = pd.MultiIndex.from_frame(new[["stock_id", "date"]])
    pre = old[~pd.MultiIndex.from_frame(old[["stock_id", "date"]]).isin(current_keys)].copy()
    for c in ["open", "high", "low", "close"]:
        pre[c] = pre[c] * pre["scale"]
    pre.drop(columns=["scale"], inplace=True)
    adj = pd.concat([pre, new], ignore_index=True)
    adj = adj.drop_duplicates(["stock_id", "date"], keep="last").sort_values(["stock_id", "date"])
    adj = adj.rename(columns={"open": "adj_open", "high": "adj_high", "low": "adj_low", "close": "adj_close",
                              "Trading_Volume": "fm_volume", "Trading_money": "fm_amount"})
    o_old = load_object(_route(hist_routes, "official_market_daily", hist_sha), OFFICIAL_COLS, cache_dir).copy()
    o_new = load_object(_route(cur_routes, "official_market_daily", cur_sha), OFFICIAL_COLS, cache_dir).copy()
    o_old["stock_id"] = o_old["stock_id"].astype(str)
    o_new["stock_id"] = o_new["stock_id"].astype(str)
    # Select before value/market filtering so invalid current keys cannot revive old rows.
    old_keys = pd.MultiIndex.from_frame(o_old[["stock_id", "date"]].astype(str))
    new_keys = pd.MultiIndex.from_frame(o_new[["stock_id", "date"]].astype(str))
    off = pd.concat([o_old[~old_keys.isin(new_keys)], o_new], ignore_index=True)
    off = off[_ordinary(off["stock_id"]) & off["market"].isin(["TWSE", "TPEx"])].copy()
    off["date"] = _to_date(off["date"])
    for c in ["open", "high", "low", "close", "volume", "amount", "transactions"]:
        off[c] = pd.to_numeric(off[c], errors="coerce")
    off = off.drop_duplicates(["stock_id", "date"], keep="last")
    off = off.rename(columns={"open": "raw_open", "high": "raw_high", "low": "raw_low", "close": "raw_close"})
    panel = adj.merge(off, on=["stock_id", "date"], how="inner")
    panel = panel[(panel["adj_close"] > 0) & (panel["raw_close"] > 0)]
    panel = panel.sort_values(["stock_id", "date"]).reset_index(drop=True)
    # Stitch repair never blocks: without the dividend route (or on any error) the panel stays as stitched.
    entry = cur_routes.get(DIVIDEND_ROUTE)
    try:
        if entry is None:
            raise PreopenDataError(f"route {DIVIDEND_ROUTE} missing in head {cur_sha[:12]}")
        ex_lf = _ex_log_factors(load_object(entry, DIVIDEND_COLS, cache_dir))
        panel, report = repair_stitch_returns(panel, old, new, ex_lf)
        report["dividend_object_sha256"] = entry["sha256"]
    except Exception as exc:  # the repair is a data-quality add-on, never a gate
        report = {"status": "skipped", "reason": f"{type(exc).__name__}: {exc}"}
    if report.get("status") != "applied" or report.get("residual_false"):
        warnings.warn(f"price stitch repair: {json.dumps({k: report.get(k) for k in ('status', 'reason', 'residual_false')})}")
    LAST_STITCH_REPAIR_REPORT = report
    return panel


def build_chips(routes, cache_dir, sha):
    def part(route_id, cols, agg=None):
        df = load_object(_route(routes, route_id, sha), cols, cache_dir).copy()
        df["stock_id"] = df["stock_id"].astype(str)
        df = df[_ordinary(df["stock_id"])]
        df["date"] = _to_date(df["date"])
        if agg == "sum":
            return df.groupby(["stock_id", "date"], as_index=False).sum(numeric_only=True)
        return df.drop_duplicates(["stock_id", "date"], keep="last")

    inst = part("finmind_institutional", ["date", "stock_id", "foreign_investors_net", "investment_trust_net", "dealer_net", "total_net"], "sum")
    mar = part("finmind_margin", ["date", "stock_id", "margin_purchase_balance", "short_sale_balance",
                                  "margin_purchase_change", "short_sale_change", "MarginPurchaseLimit"])
    dtr = part("finmind_day_trading", ["date", "stock_id", "day_trade_volume", "BuyAmount"])
    per = part("finmind_per", ["date", "stock_id", "per", "pbr", "dividend_yield"])
    sh = part("finmind_shareholding", ["date", "stock_id", "holding_percentage", "NumberOfSharesIssued"])
    chips = inst.merge(mar, on=["stock_id", "date"], how="outer")
    for other in (dtr, per, sh):
        chips = chips.merge(other, on=["stock_id", "date"], how="outer")
    for c in chips.columns:
        if c not in ("stock_id", "date"):
            chips[c] = pd.to_numeric(chips[c], errors="coerce").astype("float32")
    return chips


def _clock(value):
    try:
        value = dt.datetime.fromisoformat(value)
        return value.astimezone(dt.timezone.utc) if value.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _business_day(value):
    try:
        return dt.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


def _global_json(root, claim, prefix):
    digest, size = claim["sha256"], claim["size"]
    relative = claim.get("path", claim.get("ref"))
    if (not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or type(size) is not int or size <= 0 or relative not in {
                f"{prefix}/{digest}.json", f"{prefix}/{digest}"}):
        raise PreopenDataError("Global object reference does not match its digest")
    path = root / relative
    if not path.exists():
        path = root / f"{prefix}/{digest}.json"
    raw = path.read_bytes()
    if len(raw) != size or _sha256_bytes(raw) != digest:
        raise PreopenDataError("Global object bytes do not match the published reference")
    return json.loads(raw)


def _global_observations(root, entry):
    """Index original observations attached to the exact adopted Global body."""
    reference = entry["coverage_ref"]
    body = _global_json(root, reference, "_metadata/coverage/global_market_history")
    if (body["schema"] != "twstock-updater.published-coverage.v1"
            or body["route_id"] != "global_market_history"
            or body["object"] != {key: entry[key] for key in ("path", "sha256", "size")}):
        raise PreopenDataError("Global coverage does not bind the published body")
    clocks = {}
    for item in body["units"]:
        unit, adoption, source = (item[key] for key in ("unit", "adoption", "source_evidence"))
        selector = unit.get("selector") or {}
        instrument = selector.get("instrument")
        if (instrument not in _CLOCKED_GLOBAL or selector.get("symbol") != _CLOCKED_GLOBAL[instrument]
                or selector.get("interval") != "1d" or unit.get("source") != "yahoo"
                or unit.get("dataset") != "chart" or unit.get("route_id") != "global_market_history"
                or unit.get("kind") != "range" or unit.get("key") != instrument
                or (unit.get("scope") or {}).get("kind") != "single_instrument"
                or source.get("provider") != "yahoo" or source.get("native_unit") != unit
                or source.get("http_status") != 200 or source.get("status") != "SUCCESS"
                or source.get("request_complete") is not True or source.get("source_scope_complete") is not True
                or source.get("invalid_row_count") != 0 or not source.get("row_count")
                or item.get("state") != "complete" or adoption.get("adopted") is not True
                or adoption.get("object_sha256") != entry["sha256"]):
            continue
        clock = _clock(source.get("observed_at"))
        digest, size = source.get("sha256"), source.get("size")
        if (clock is None or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
                or type(size) is not int or size <= 0 or not any(
                    row.get("sha256") == digest and row.get("size") == size and row.get("http_status") == 200
                    and _clock(row.get("observed_at")) == clock for row in source.get("response_receipts", ()))):
            continue
        bounds = adoption.get("row_bounds") or {}
        starts = [_business_day(value) for value in (
            bounds.get("min_date"), unit.get("from_date"), source.get("reusable_from"))]
        ends = [_business_day(value) for value in (
            bounds.get("max_date"), unit.get("to_date"), source.get("reusable_to"))]
        if all(starts + ends) and (start := max(starts)) <= (end := min(ends)):
            clocks.setdefault((instrument, clock), []).append((start, end, {
                "kind": "adopted_native_observation", "coverage_ref": reference.get("path", reference.get("ref")),
                "coverage_sha256": reference["sha256"], "coverage_size": reference["size"],
                "raw_sha256": digest, "raw_size": size}))
    return clocks


def _add_global_versions(tape, records, entry, known_by, witness, clocks=None):
    clocks = clocks or {}
    for row in records:
        instrument = row.get("instrument")
        if instrument not in _CLOCKED_GLOBAL or row.get("symbol") != _CLOCKED_GLOBAL[instrument]:
            continue
        day = _business_day(row.get("date"))
        if day is None:
            continue
        field = "adj_close"
        price = pd.to_numeric(row.get(field), errors="coerce")
        if pd.isna(price):
            field = "close"
            price = pd.to_numeric(row.get(field), errors="coerce")
        if pd.isna(price) or not np.isfinite(price):
            continue
        origin = _clock(row.get("_shared_collected_at"))
        if origin is not None and origin > known_by:
            continue
        if row.get("source_time_schema") == _YAHOO_TIME_SCHEMA and row.get("source_close_at") is not None:
            close, bucket = _clock(row["source_close_at"]), _clock(row.get("source_bar_at"))
            if close is None or bucket is None or close <= bucket or close > (origin or known_by):
                continue
        evidence, seen = witness, known_by
        for start, end, claim in clocks.get((instrument, origin), ()):
            if start <= day <= end:
                evidence, seen = claim, origin
                break
        tape["versions"][instrument].append({"date": day, "symbol": row["symbol"], "field": field, "value": float(price),
            "known_by": seen.isoformat(), "version_at": (origin or seen).isoformat(),
            "proof": {**evidence, "body_ref": entry["path"], "body_sha256": entry["sha256"], "body_size": entry["size"]}})


def _snapshot_global_witness(root, cache_dir, signal, read_at, active_head, active_entry, active_records):
    """Look only in the requested signal's retained official snapshots."""
    if signal is None:
        return None
    base = Path(cache_dir).parent
    candidates = []
    for path in (base / "predictions" / signal).glob("*.json"):
        if re.fullmatch(r"[0-9]{8}T[0-9]{6}Z_[a-f0-9]{8}", path.stem) is None:
            continue
        try:
            raw = path.read_bytes()
            meta = json.loads(raw)
            head, created = meta["central_head_sha256"], _clock(meta["created_at"])
            target = _business_day(meta["target_date"])
            if (meta.get("schema") != "tw-stock-preopen-latest-v1"
                    or meta.get("snapshot_schema") != "tw-stock-preopen-snapshot-v1" or meta.get("run_id") != path.stem
                    or meta.get("signal_date") != signal or target is None or target <= signal
                    or not isinstance(head, str) or re.fullmatch(r"[0-9a-f]{64}", head) is None
                    or created is None or created > read_at
                    or (meta.get("ledger") or {}).get("status") == "skipped"):
                continue
            cutoff = dt.datetime.combine(dt.date.fromisoformat(target), dt.time(8, 30), _TAIPEI)
            if created > cutoff or read_at <= cutoff:
                continue
            provenance = meta["data_provenance"]
            relative = f"predictions/{signal}/{path.stem}.parquet"
            if provenance["central_head_sha256"] != head or meta.get("snapshot") != relative:
                continue
            candidates.append((head == active_head, created, path.stem, head, relative,
                meta["snapshot_sha256"], provenance["objects"]["global_market_history"]["sha256"], _sha256_bytes(raw)))
        except (OSError, KeyError, TypeError, ValueError, AttributeError):
            continue
    for _, created, _run, head, relative, snap_digest, object_digest, meta_digest in sorted(candidates, reverse=True):
        try:
            if _sha256_bytes((base / relative).read_bytes()) != snap_digest:
                continue
            proof = {"kind": "retained_preopen_snapshot", "head_sha256": head,
                "snapshot_ref": relative, "snapshot_sha256": snap_digest,
                "snapshot_manifest_ref": str(Path(relative).with_suffix(".json").as_posix()),
                "snapshot_manifest_sha256": meta_digest}
            if head == active_head:
                if object_digest == active_entry["sha256"]:
                    return active_entry, active_records, created, proof
                continue
            registry = cache_lifecycle.source_registry(root)
            with cache_lifecycle.catalog_lock(registry):
                archived, archive_ref = cache_lifecycle.publication_metadata(root, head)
                [entry] = [dict(item, route_id="global_market_history") for item in archived["datasets"]
                           if item["route_id"] == "global_market_history" and item["sha256"] == object_digest]
                physical = [{"root": str(root), "ref": archive_ref, "expand": False},
                    {"root": str(root), "ref": {"ref": entry["path"], "sha256": object_digest, "size": entry["size"]},
                     "expand": False, "route_ids": ["global_market_history"]}]
                lease = cache_lifecycle.CacheLease(registry, "source-" + head, physical_refs=physical, already_locked=True)
            with lease:
                rows = _global_json(root, entry, "_objects")
            return entry, rows, created, proof
        except (OSError, KeyError, TypeError, ValueError, PreopenDataError):
            continue
    return None


def _load_global_misc(routes, cache_dir, sha):
    entry = _route(routes, "global_market_history", sha)
    read = getattr(routes, "_global_read", None)
    tape = None
    if read is None:
        g = load_object(entry, GLOBAL_COLS, cache_dir).copy()
    else:
        root, observed = Path(read["central"]), _clock(read["read_at"])
        tape = {"schema": GLOBAL_VINTAGE_ATTR, "scope": list(_CLOCKED_GLOBAL), "read_at": read["read_at"],
                "versions": {key: [] for key in _CLOCKED_GLOBAL}, "diagnostic": {
                    "scope": list(_CLOCKED_GLOBAL), "reader_observed_at": read["read_at"], "head_sha256": sha}}
        try:
            records = _global_json(root, entry, "_objects")
            g = pd.DataFrame.from_records(records, columns=GLOBAL_COLS)
        except (OSError, KeyError, ValueError, TypeError, PreopenDataError):
            # Retain the existing projection fallback; never treat it as a time witness.
            g = load_object(entry, GLOBAL_COLS, cache_dir, central=root).copy()
            tape["diagnostic"]["current_body"] = "proof_unavailable"
        else:
            if observed is not None:
                try:
                    clocks = _global_observations(root, entry)
                except (OSError, KeyError, TypeError, ValueError, AttributeError, PreopenDataError):
                    clocks = {}
                    tape["diagnostic"]["native_observations"] = "proof_unavailable"
                _add_global_versions(tape, records, entry, observed, {"kind": "pinned_head", "head_sha256": sha}, clocks)
                witness = _snapshot_global_witness(root, cache_dir, getattr(routes, "_global_signal_date", None),
                    observed, sha, entry, records)
                if witness is not None:
                    old_entry, old_rows, old_read_at, proof = witness
                    _add_global_versions(tape, old_rows, old_entry, old_read_at, proof)
                    tape["diagnostic"]["retained_snapshot"] = proof
                else:
                    tape["diagnostic"]["retained_snapshot"] = "no_qualified_witness_for_signal"
        tape["diagnostic"]["candidate_counts"] = {key: len(rows) for key, rows in tape["versions"].items()}
    g["date"] = _to_date(g["date"])
    g["px"] = pd.to_numeric(g["adj_close"], errors="coerce").fillna(pd.to_numeric(g["close"], errors="coerce"))
    g = g.dropna(subset=["px"]).drop_duplicates(["instrument", "date"], keep="last")
    wide = g.pivot(index="date", columns="instrument", values="px").sort_index()
    if tape is not None:
        wide.attrs[GLOBAL_VINTAGE_ATTR] = tape
    return wide


def build_misc(routes, cache_dir, sha):
    rev = load_object(_route(routes, "finmind_month_revenue", sha), ["stock_id", "revenue", "revenue_year", "revenue_month"], cache_dir).copy()
    rev["stock_id"] = rev["stock_id"].astype(str)
    rev = rev[_ordinary(rev["stock_id"])]
    for c in ["revenue", "revenue_year", "revenue_month"]:
        rev[c] = pd.to_numeric(rev[c], errors="coerce")
    rev = rev.dropna().drop_duplicates(["stock_id", "revenue_year", "revenue_month"], keep="last")
    info = load_object(_route(routes, "finmind_stock_info", sha), ["stock_id", "industry_category", "market", "date"], cache_dir).copy()
    info["stock_id"] = info["stock_id"].astype(str)
    info = info[_ordinary(info["stock_id"])].sort_values("date")
    info["date"] = _to_date(info["date"])
    return rev, info[["stock_id", "date", "industry_category", "market"]], _load_global_misc(routes, cache_dir, sha)


def _coverage_counts(entry):
    """``metadata.coverage`` 的 success／total 計數（只取整數，不帶逐檔明細；單位依中央擷取範圍而異）；缺少時 None。"""
    cov = (entry.get("metadata") or {}).get("coverage")
    if not isinstance(cov, dict):
        return None
    out = {}
    for key in ("success", "total"):
        value = cov.get(key)
        out[key] = int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    return out if any(v is not None for v in out.values()) else None


def load_inputs(cache_dir, head_sha=None, historic_sha=HISTORIC_HEAD, central=CENTRAL):
    cur_sha, cur_routes, cur_manifest = read_head(head_sha, central)
    hist_sha, hist_routes, _ = read_head(historic_sha, central)
    px = build_prices(cur_routes, hist_routes, cache_dir, cur_sha, hist_sha)
    ch = build_chips(cur_routes, cache_dir, cur_sha)
    if isinstance(cur_routes, _LeasedRoutes) and not px.empty:
        cur_routes._global_signal_date = px["date"].max().date().isoformat()
    rv, info, g = build_misc(cur_routes, cache_dir, cur_sha)
    used = ["finmind_price_adj", "official_market_daily", "finmind_institutional", "finmind_margin", "finmind_day_trading",
            "finmind_per", "finmind_shareholding", "finmind_month_revenue", "finmind_stock_info", "global_market_history"]
    if DIVIDEND_ROUTE in cur_routes:  # read only by the stitch repair; without it the repair is skipped, not failed
        used.append(DIVIDEND_ROUTE)
    provenance = {
        "central_head_sha256": cur_sha, "central_published_at": cur_manifest.get("published_at"),
        "central_run_id": cur_manifest.get("run_id"), "historic_head_sha256": hist_sha,
        "objects": {r: {"sha256": cur_routes[r]["sha256"], "status": cur_routes[r].get("status"),
                        "actual_max_date": cur_routes[r].get("actual_max_date"),
                        "coverage": _coverage_counts(cur_routes[r])} for r in used},
        "historic_objects": {r: hist_routes[r]["sha256"] for r in ("finmind_price_adj", "official_market_daily")},
        "stitch_repair": LAST_STITCH_REPAIR_REPORT,
    }
    tape = getattr(g, "attrs", {}).get(GLOBAL_VINTAGE_ATTR)
    if tape is not None:
        provenance["global_clock"] = tape["diagnostic"]
    return {"px": px, "ch": ch, "rv": rv, "info": info, "g": g, "provenance": provenance}


# ---------------------------------------------------------------- calendars
def is_us_session(day):
    return day.weekday() < 5 and day not in NYSE_HOLIDAYS


def expected_us_session(cutoff):
    """Last NYSE session dated <= cutoff (a date)."""
    day = cutoff
    for _ in range(15):
        if is_us_session(day):
            return day
        day -= dt.timedelta(days=1)
    raise PreopenDataError(f"no US session found before {cutoff}")


def next_weekday(day):
    nxt = day + dt.timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += dt.timedelta(days=1)
    return nxt


def us_overnight_status(g, signal_date, target_date):
    """Classify the US information between the TW close on signal_date and the open on target_date."""
    prev_cut = signal_date - dt.timedelta(days=1)
    cut = target_date - dt.timedelta(days=1)
    exp_prev = expected_us_session(prev_cut)
    exp_now = expected_us_session(cut)
    latest = {}
    for inst in US_GATE_INSTRUMENTS:
        s = g[inst].dropna() if inst in g.columns else pd.Series(dtype=float)
        s = s[s.index <= pd.Timestamp(cut)]
        latest[inst] = s.index.max().date() if len(s) else None
    have = [d for d in latest.values() if d is not None]
    latest_us = min(have) if len(have) == len(US_GATE_INSTRUMENTS) else None
    if exp_now <= exp_prev:
        status = "holiday"
    elif latest_us is not None and latest_us >= exp_now:
        status = "ok"
    else:
        status = "missing"
    return {"status": status, "expected_us_session": exp_now.isoformat(), "previous_us_session": exp_prev.isoformat(),
            "latest_us_session": latest_us.isoformat() if latest_us else None,
            "latest_by_instrument": {k: (v.isoformat() if v else None) for k, v in latest.items()}}

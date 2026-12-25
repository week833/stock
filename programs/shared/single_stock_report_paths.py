"""Canonical physical storage for D-stock reports and Telegram single-stock jobs."""
from pathlib import Path

_LOCAL_REPORTS = Path(r"D:\TWStockData\report")
LOCAL_REPORT_ROOT = _LOCAL_REPORTS / "個股分析"
TELEGRAM_JOB_ROOT = _LOCAL_REPORTS / "Telegram個股"
TELEGRAM_ARCHIVE_ROOT = TELEGRAM_JOB_ROOT / "早期"
REPORT_OUTPUT_ROOTS = (LOCAL_REPORT_ROOT, TELEGRAM_JOB_ROOT)


def resolve_report_output_path(value: Path) -> Path:
    requested = Path(value).absolute()
    resolved = requested.resolve()
    for root in REPORT_OUTPUT_ROOTS:
        if requested.is_relative_to(root) and not resolved.is_relative_to(root):
            raise ValueError("single_report_output_outside_approved_root")
    if requested.is_relative_to(TELEGRAM_ARCHIVE_ROOT) or resolved.is_relative_to(TELEGRAM_ARCHIVE_ROOT):
        raise ValueError("single_report_output_in_read_only_archive")
    return resolved

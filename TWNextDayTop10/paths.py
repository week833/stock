"""Top10-owned current inference output paths; resolution never creates folders."""
from dataclasses import dataclass
from pathlib import Path

ENGINE_ID = "tw_nextday_top10"
DEFAULT_ROOT = Path(r"D:\TWStockData\program_data\tw_nextday_top10")
DEFAULT_REPORT_ROOT = Path(r"D:\TWStockData\report\次日Top10")


@dataclass(frozen=True)
class RuntimePaths:
    root: Path
    reports: Path
    visible_reports: Path


def runtime_paths(project_dir=None, namespace_root=None):
    if namespace_root is None:
        return RuntimePaths(DEFAULT_ROOT, DEFAULT_REPORT_ROOT / "完整報告", DEFAULT_REPORT_ROOT)
    root = Path(namespace_root)
    project = Path(project_dir) if project_dir is not None else Path(__file__).parent
    return RuntimePaths(root, root / "reports", project / "data" / "reports")

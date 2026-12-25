"""Resolve MIX report references without moving the identity of a sealed run."""
from pathlib import Path


MIX_REPORTS_ROOT = Path(r"D:\TWStockData\report\MIX")
LEGACY_MIX_REPORTS_ROOT = Path(r"D:\TWStockData\program_data\mix\reports")


def report_reference(
    declared: Path, run_root: Path, name: str,
) -> tuple[Path, str]:
    """Return the physical report path and the stable receipt identity path."""
    expected = run_root / name
    legacy_run_root = LEGACY_MIX_REPORTS_ROOT / "c0" / run_root.name
    legacy_reference = (
        run_root.parent == MIX_REPORTS_ROOT / "c0"
        and declared == legacy_run_root / name
    )
    if not declared.is_absolute() or (declared != expected and not legacy_reference):
        raise ValueError("MIX report path is not the exact same-run artifact")
    physical = expected.resolve(strict=False)
    if physical != expected:
        raise ValueError("MIX report path redirects through a link")
    # The old producer stored resolved absolute paths. Use the sealed spelling
    # for historical fingerprints even though reads now go to the new root.
    return physical, str(declared) if legacy_reference else str(physical)

from pathlib import Path

# Inspect generated analysis without changing the experiment.
def analyze(root: Path) -> bool:
    report = root / "reports"
    return report.exists()

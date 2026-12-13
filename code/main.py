"""CLI entry point delegating to code/run.py (with usage_report generation)."""

from __future__ import annotations

import sys
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from run import main as run_main  # noqa: E402
from usage_report import generate_usage_report  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    rc = run_main(argv)
    generate_usage_report()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())

"""Compatibility entry point delegating to evaluation/run_eval.py."""

from __future__ import annotations

import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

from run_eval import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

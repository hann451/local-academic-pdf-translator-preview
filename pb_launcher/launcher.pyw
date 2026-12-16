"""Windows GUI entry point for PaperBridge Local (pythonw direct execution)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

# Ensure Python never tries writing __pycache__ into read-only Program Files.
sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ["PAPERBRIDGE_PACKAGED"] = "1"

from pb_launcher.launcher_core import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

"""Make shared/ (the models), cron-server/ (job_agent.py) and web-server/nats/
(check_starts.py) importable in tests."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for folder in ("shared", "cron-server", "web-server/nats"):
    path = str(ROOT / folder)
    if path not in sys.path:
        sys.path.insert(0, path)

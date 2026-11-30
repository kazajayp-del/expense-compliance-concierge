import os
import sys
from pathlib import Path

# Make `main` and `expense_concierge` importable when running pytest from the repo root.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("GOOGLE_API_KEY", "test-key-not-real")

"""Offline tests: import this custom integration without a running HA server."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

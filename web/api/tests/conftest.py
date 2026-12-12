"""Puts web/api on the path so ``starbour_web`` imports as it does in the Lambda bundle."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

"""Ensures the repo root is importable when running pytest, and keeps all
tests off the real data/ directory (they use the tmp_path fixture)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

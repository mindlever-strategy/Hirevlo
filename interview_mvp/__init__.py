"""Compatibility package for running the application from the project root."""
from pathlib import Path

__path__ = [str(Path(__file__).resolve().parents[1] / "backend" / "interview_mvp")]

"""Record an unexpected error so it can be traced, without what it says.

An exception's message can quote the data that caused it: a validation error repeats resume text, a database error repeats
an email address. The log therefore gets the error's type and the code lines it passed through, never its message.
"""

from pathlib import Path
import traceback

FRAMES = 6            # the innermost calls: enough to find the fault, short enough for one log line


def describe(error: BaseException) -> str:
    """For example ``KeyError at worker.py:134 run_once < screening.py:58 run_screening; caused by TimeoutError at ...``"""
    parts, seen = [], set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        frames = traceback.extract_tb(error.__traceback__)[-FRAMES:]
        path = " < ".join(f"{Path(frame.filename).name}:{frame.lineno} {frame.name}" for frame in frames)
        parts.append(type(error).__name__ + (f" at {path}" if path else ""))
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return "; caused by ".join(parts)

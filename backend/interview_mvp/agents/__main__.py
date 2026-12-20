"""Operator commands for the screening agent.

    python -m interview_mvp.agents [--db PATH] report [--opening ID] shadow vs recommended, per criterion, plus cost
    python -m interview_mvp.agents [--db PATH] answer TASK_ID USERNAME proceed|reinvestigate [--note TEXT]
"""

import argparse
import json
from pathlib import Path

from ..database import Database, WorkflowError, one
from .run import agreement_report, answer_clarification


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=Path(__file__).resolve().parents[3] / ".local" / "recruiting.db")
    commands = parser.add_subparsers(dest="command", required=True)
    report = commands.add_parser("report", help="Agreement between shadow runs and the recommended screening")
    report.add_argument("--opening")
    answer = commands.add_parser("answer", help="Answer a screening agent question as a recruiter on the opening")
    answer.add_argument("task_id")
    answer.add_argument("username")
    answer.add_argument("action", choices=("proceed", "reinvestigate"))
    answer.add_argument("--note", default="")
    args = parser.parse_args()
    database = Database(args.db)
    if args.command == "report":
        print(json.dumps(agreement_report(database, args.opening), indent=2))
        return
    with database.connect() as connection:
        try:
            staff = one(connection, "SELECT id FROM staff WHERE username = ?", (args.username,))
        except WorkflowError:
            parser.error("unknown staff username")
    try:
        answer_clarification(database, args.task_id, staff["id"], args.action, args.note)
    except WorkflowError as error:
        parser.error(str(error))
    print("Answered. The run is queued and will resume from its checkpoint.")


if __name__ == "__main__":
    main()

import json
import os
from pathlib import Path
import secrets
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from interview_mvp.database import Database
from interview_mvp.operations import set_dispatch_pause
from interview_mvp.security import StaffAuth
from interview_mvp.workflow import Workflow


def restrict_local_data(local_root):
    """Limit the local data folder to this user, SYSTEM and Administrators (D:\\ grants all users access by default)."""
    if os.name != "nt":
        os.chmod(local_root, 0o700)
        return
    identity = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True)
    sid = identity.stdout.strip().split(",")[-1].strip('"')
    subprocess.run(["icacls", str(local_root), "/inheritance:r", "/grant:r", f"*{sid}:(OI)(CI)F",
                    "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F", "/Q"], capture_output=True, check=True)


def main():
    stage = PROJECT_ROOT / ".local" / "staging"
    stage.mkdir(parents=True, exist_ok=True)
    restrict_local_data(stage.parent)
    settings_path = stage / "settings.json"
    if not settings_path.exists():
        settings = json.loads((PROJECT_ROOT / "staging" / "settings.example.json").read_text(encoding="utf-8"))
        settings["python"] = sys.executable
        settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    db_path = stage / "recruiting.db"
    new_database = not db_path.exists()
    database = Database(db_path)
    database.migrate()
    accounts_path = stage / "local-accounts.json"
    usernames = ("staging-recruiter", "staging-manager")

    if not accounts_path.exists():
        with database.connect() as connection:
            if connection.execute("SELECT 1 FROM staff WHERE username IN (?, ?)", usernames).fetchone():
                raise RuntimeError("Existing staging accounts detected. Preserve their current credentials.")
        accounts = {name: secrets.token_urlsafe(24) for name in usernames}
        # This is a local synthetic staging credential file, inside the ignored .local directory.
        handle = os.open(accounts_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as output:
            json.dump(accounts, output, indent=2)
    else:
        accounts = json.loads(accounts_path.read_text(encoding="utf-8"))

    staff_ids = {}
    for name in usernames:
        with database.connect() as connection:
            existing = connection.execute("SELECT id FROM staff WHERE username = ?", (name,)).fetchone()
        staff_ids[name] = existing["id"] if existing else StaffAuth(database).create_account(name, accounts[name])

    with database.connect() as connection:
        opening = connection.execute(
            "SELECT id FROM openings WHERE title = 'Phase 1 staging validation'"
        ).fetchone()
    workflow = Workflow(database)
    opening_id = opening["id"] if opening else workflow.create_opening(
        staff_ids["staging-recruiter"], "Phase 1 staging validation", "Synthetic staging workspace",
    )["id"]
    workflow.grant_role(opening_id, "staging-manager", "hiring_manager", "Assigned staging reviewer")
    if new_database:
        set_dispatch_pause(database, True, "operator:staging", "Hold outbound mail until the sender and inbox are approved")
    print("Local staging database and staff accounts ready.")
    print("Settings:", settings_path)
    print("Local login credentials:", accounts_path)


if __name__ == "__main__":
    main()

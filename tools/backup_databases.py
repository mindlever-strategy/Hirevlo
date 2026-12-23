"""Copy the local databases before a schema update, and prove each copy is good.

    python tools/backup_databases.py

The sources are opened read-only. Copies go to .local/backups, on this disk: keep another copy elsewhere.
"""
import datetime, hashlib, json, pathlib, sqlite3, sys

LOCAL = pathlib.Path(__file__).resolve().parents[1] / ".local"
SOURCES = [name for name in ("e2e-run/recruiting.db", "e2e-run/agent-checkpoints.sqlite", "staging/recruiting.db") if (LOCAL / name).is_file()]
if not SOURCES:
    sys.exit(f"No local databases found in {LOCAL}")


def facts(con):
    tables = [r[0] for r in con.execute("select name from sqlite_master where type='table' and name not like 'sqlite_%' order by 1")]
    counts = {t: con.execute(f'select count(*) from "{t}"').fetchone()[0] for t in tables}
    version = con.execute("pragma user_version").fetchone()[0]
    return {"check": con.execute("pragma integrity_check").fetchone()[0], "schema": version, "rows": counts}


out = LOCAL / "backups" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
out.mkdir(parents=True)
report, ok = {}, True
for name in SOURCES:
    source = LOCAL / name
    target = out / name.replace("/", "--")
    src = sqlite3.connect(f"{source.as_uri()}?mode=ro", uri=True)
    dst = sqlite3.connect(target)
    src.backup(dst)
    a, b = facts(src), facts(dst)
    src.close(); dst.close()
    good = a == b and b["check"] == "ok"
    ok &= good
    report[name] = {"copy": target.name, "same": good, "sha256": hashlib.sha256(target.read_bytes()).hexdigest(), **b}
    print(name, "OK" if good else "MISMATCH", "schema", b["schema"], "tables", len(b["rows"]), "rows", sum(b["rows"].values()))
(out / "report.json").write_text(json.dumps(report, indent=2))
print(out)
sys.exit(not ok)

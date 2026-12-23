"""Run the test suite in parallel groups, the screenshot tests alone afterwards.

    python tools/run_tests.py [sqlite|postgres|both] [groups] [test file ...]

PostgreSQL runs need the test database: docker compose up -d --wait postgres (or set INTERVIEW_TEST_POSTGRES_URL).
Timings are kept in .local/test-runs to balance the next run. The exit code is 1 when anything failed, or when a run tested nothing.
"""
import collections, json, os, pathlib, re, shutil, subprocess, sys, time, uuid
root = pathlib.Path(__file__).resolve().parents[1]
here = root / ".local" / "test-runs"; here.mkdir(parents=True, exist_ok=True)
times_file = here / "test-times.json"
which = sys.argv[1] if len(sys.argv) > 1 else "sqlite"
n = int(sys.argv[2]) if len(sys.argv) > 2 else 5
only = sys.argv[3:]
times = json.loads(times_file.read_text()) if times_file.exists() else {}
SOLO = {"test_components_visual.py"}
files = [p for p in sorted(root.glob("tests/test_*.py")) if not only or p.name in only]
base = here / ("pt-" + uuid.uuid4().hex[:6]); base.mkdir()
# Test a snapshot, so the project can be edited while the run is going.
snap = base / "src"; shutil.copytree(root, snap, ignore=shutil.ignore_patterns(".git", ".local", ".venv", ".superdesign", "__pycache__", "node_modules"))
files = [snap / f.relative_to(root) for f in files]; root = snap
os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
start, bad, total, seen = time.time(), 0, collections.Counter(), collections.defaultdict(float)
def launch(backend, name, fs):
    log = base / f"{backend}-{name}.log"
    return backend, name, log, time.time(), subprocess.Popen([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--durations=0", "--durations-min=0.02",
        f"--basetemp={base / f'{backend}-{name}'}", *[str(f.relative_to(root)) for f in fs]], cwd=root,
        env=os.environ | {"INTERVIEW_TEST_BACKEND": backend}, stdout=log.open("w", encoding="utf-8"), stderr=subprocess.STDOUT)
def finish(job):
    global bad
    backend, name, log, began, p = job
    code = p.wait(); text = log.read_text(encoding="utf-8", errors="replace"); bad |= code
    last = (text.strip().splitlines() or ["no output"])[-1]
    if not re.search(r"\d+ passed", last): bad |= 1          # a run that tested nothing is not a pass
    for k, w in re.findall(r"(\d+) (passed|failed|skipped|error)", last): total[f"{backend} {w}"] += int(k)
    for s, f in re.findall(r"([\d.]+)s (?:call|setup|teardown)\s+.*?(test_\w+\.py)", text): seen[(backend, f)] += float(s)
    print(backend, name, last)
    if code: print(re.sub(r"=+ slowest durations =+.*?(?==+ short test summary)", "", text, flags=re.S)[-7000:])
backends = ["sqlite", "postgres"] if which == "both" else [which]
jobs = []
for backend in backends:
    w = lambda p: times.get(f"{backend}/{p.name}", times.get(f"sqlite/{p.name}", p.stat().st_size / 3000))
    fs = sorted((f for f in files if f.name not in SOLO), key=lambda p: -w(p))
    groups = [[0, []] for _ in range(min(n, len(fs)))]
    for f in fs:
        g = min(groups, key=lambda g: g[0]); g[0] += w(f) + .3; g[1].append(f)
    jobs += [launch(backend, str(i), g[1]) for i, g in enumerate(groups) if g[1]]
for j in jobs: finish(j)
solo = [f for f in files if f.name in SOLO]
if solo: finish(launch("sqlite", "visual", solo))     # needs a quiet machine; it does not touch a database
times.update({f"{b}/{f}": round(s, 1) for (b, f), s in seen.items()}); times_file.write_text(json.dumps(times, indent=0))
print("TOTAL", dict(total), f"{time.time()-start:.0f}s")
shutil.rmtree(base, ignore_errors=True)
sys.exit(1 if bad else 0)

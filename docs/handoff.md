# System design docs — handoff

**Date** — 2026-12-19  
**Scope** — Documentation only: draw.io diagrams and a written system design for the Interview Management System. No application code, tests, settings or data were changed.  
**Project state** — Unchanged. For the product and M6 release status, read the root [`../handoff.md`](../handoff.md) first. It is the source of truth for staging, AWS SES and open release gates. This file covers only the design-docs work.

## What exists now

All of these are in `docs/`:

| File | What it is |
| --- | --- |
| `system-design.drawio` | Three-page diagram. **1 · Hiring workflow**: swimlanes (hiring manager & CEO, recruiter, candidate, platform, AI & AWS) across six phases, with the human approval gates in orange. **2 · Technical architecture**: clients, FastAPI app and middleware, domain services, background workers, SQLite table groups, provider adapters, AWS resources, and optional or not-yet-built pieces. **3 · State machines**: opening, application stage, worker task, email outcome, and assessment-answer phases. |
| `System Design.md` | The written companion, whose sections follow the three pages. Covers the workflow, architecture, data model, state machines, reliability, security & privacy, models & cost, configuration, testing & status, and design limits before a wider pilot. |
| `gen_system_design_drawio.py` | The Python script that generates `system-design.drawio`. Verified: its output is byte-identical to the current file. |
| `handoff.md` | This file. |

## How the content was sourced

- Read `handoff.md`, `README.md`, `Phase 1 MVP Implementation Plan.md`, all ten migrations (`001`–`010`), `api.py`, `__main__.py`, `database.py`, `worker.py`, `workflow.py`, `assessment_analysis.py`, `security.py`, `ses_email.py`, `screening_rules.py`, `email_records.py` and `privacy.py`, plus constants grepped from every backend module, `frontend/index.html`, `candidate.html` and the two CloudFormation stacks.
- Limits, thresholds and timings in the doc were checked against the code: upload limits, 120 s and 180 s worker leases, 3 attempts, 0.80 transcript confidence, 7-day assessment link, score 75 and coverage 80 defaults, and the scoring formula.
- Facts taken from `handoff.md` and **not re-verified** this session: the 50-test regression result, the live AWS run results, and the model prices and cost figures.
- Page 1 also includes the Phase-2 audio assessment and finalist flow, and marks CEO calendar integration as not built.

## How to view the diagram

- **draw.io desktop or app.diagrams.net:** File → Open → `docs/system-design.drawio`. Use this to edit.
- **Inside the Claude desktop app** (read-only): the Files pane cannot render `.drawio`, and this folder is outside the session's working directory (`D:\passion_project`). Last session showed it in the built-in Browser pane with the diagrams.net viewer, passing the diagram in the URL hash. The hash stays in the browser and is not sent to the server. To rebuild that URL:

  ```python
  import zlib, base64, urllib.parse
  xml = open(r"D:\Mindlever\passion_project\Interview Management System\docs\system-design.drawio", encoding="utf-8").read()
  c = zlib.compressobj(9, zlib.DEFLATED, -15)
  data = c.compress(urllib.parse.quote(xml, safe="~()*!.'").encode()) + c.flush()
  print("https://viewer.diagrams.net/?lightbox=1&nav=1#R" + base64.b64encode(data).decode())
  ```

  Navigate the Browser pane to the printed URL, which is about 16 KB. Use the toolbar's ◀ ▶ to change pages and **Fit** / **+** / **−** to zoom. The toolbar appears on hover; from a script, click the elements titled `Next Page`, `Fit` and `Zoom In`.

## How to change the diagram

There are two workflows. Pick one, because they overwrite each other:

1. **Edit by hand in draw.io.** Simplest for small tweaks. After that, don't run the generator again, or it will overwrite the hand edits.
2. **Edit `gen_system_design_drawio.py`, then regenerate.** This keeps the layout consistent; boxes and edges are placed on a grid in code.

   ```powershell
   python "docs\gen_system_design_drawio.py" "docs\system-design.drawio"
   ```

   Run it from the project folder. The script validates nothing by itself. Afterwards, check that the XML parses and look at the result in the viewer: overlapping labels and edges crossing boxes were the main issues fixed last session.

When the diagram changes, update the matching section of `System Design.md` (and the reverse).

## Known gaps and small caveats

- No PNG, SVG or PDF exports exist. The user asked to view the `.drawio` directly, not a converted copy.
- Page 1 is wide, about 2,600 px. It reads best zoomed into one phase at a time.
- Page 2 shows group-level arrows in the main column (clients → API → services → workers / SQLite) rather than one arrow per route, which keeps it readable.
- `System Design.md` §12 ("Design limits") is an assessment written for this doc, not a decision by the owner.
- The project folder is untracked in the parent Git repo (`D:/Mindlever/passion_project`). Nothing was committed, as before.

## Next steps

The user called the diagrams "the first part" and has not yet said what comes next. Ask before starting. Candidates, not yet decided:

- Sequence diagrams for the trickiest flows: email send with timeout → reconcile, and assessment transcribe → cleanup → evaluate.
- A pilot deployment diagram (HTTPS hosting, object storage for resumes and audio, staff identity) to go with §12.
- Architecture decision records for choices already made: SQLite with BLOBs, in-process workers, Bedrock Nova models, SES over Resend, AWS Transcribe over Whisper.
- Keep the docs in step with M6 progress: the controlled-inbox SES test, CEO calendar integration.

## Environment notes for the next session

- Working directory for these sessions has been `D:\passion_project`; this project lives outside it, at `D:\Mindlever\passion_project\Interview Management System`. Use absolute, quoted paths, since they contain spaces. Bash `cd` does not persist outside the working directory.
- The `recallos` MCP server failed to start in the last session. It isn't needed for this work.

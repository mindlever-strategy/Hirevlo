"""Generate the Interview Management System system-design draw.io file (3 pages)."""
import sys
from xml.sax.saxutils import escape, quoteattr

OUT = sys.argv[1]

# ---------------------------------------------------------------- styles
BASE = "rounded=1;whiteSpace=wrap;html=1;arcSize=12;fontSize=11;verticalAlign=middle;"
ST = {
    "hm":        BASE + "fillColor=#fff2cc;strokeColor=#d6b656;",
    "rec":       BASE + "fillColor=#dae8fc;strokeColor=#6c8ebf;",
    "cand":      BASE + "fillColor=#d5e8d4;strokeColor=#82b366;",
    "plat":      BASE + "fillColor=#f5f5f5;strokeColor=#666666;",
    "ai":        BASE + "fillColor=#e1d5e7;strokeColor=#9673a6;",
    "gate":      BASE + "fillColor=#ffe6cc;strokeColor=#d79b00;strokeWidth=2.5;",
    "pending":   BASE + "fillColor=#ffffff;strokeColor=#999999;dashed=1;fontColor=#777777;",
    "aws":       BASE + "fillColor=#fff5e6;strokeColor=#ff9900;",
    "db":        "shape=cylinder3;whiteSpace=wrap;html=1;boundedLbl=1;size=10;fontSize=10;fillColor=#eef3fb;strokeColor=#6c8ebf;",
    "note":      "rounded=0;whiteSpace=wrap;html=1;fontSize=11;fillColor=#fafafa;strokeColor=#bbbbbb;align=left;spacingLeft=10;",
    "title":     "text;html=1;fontSize=22;fontStyle=1;align=left;verticalAlign=middle;",
    "subtitle":  "text;html=1;fontSize=12;fontColor=#666666;align=left;verticalAlign=middle;",
    "phase":     "rounded=0;whiteSpace=wrap;html=1;fontSize=12;fontStyle=1;fillColor=#333333;fontColor=#ffffff;strokeColor=none;",
    "state":     "rounded=1;whiteSpace=wrap;html=1;arcSize=40;fontSize=11;fillColor=#dae8fc;strokeColor=#6c8ebf;",
    "state_end": "rounded=1;whiteSpace=wrap;html=1;arcSize=40;fontSize=11;fillColor=#f8cecc;strokeColor=#b85450;",
    "state_ok":  "rounded=1;whiteSpace=wrap;html=1;arcSize=40;fontSize=11;fillColor=#d5e8d4;strokeColor=#82b366;",
    "state_warn":"rounded=1;whiteSpace=wrap;html=1;arcSize=40;fontSize=11;fillColor=#ffe6cc;strokeColor=#d79b00;",
    "start":     "ellipse;html=1;fillColor=#333333;strokeColor=none;",
}


def lane_style(fill, stroke):
    return (f"swimlane;horizontal=0;startSize=34;html=1;fontSize=13;fontStyle=1;"
            f"fillColor={fill};strokeColor={stroke};swimlaneFillColor={fill};opacity=60;")


def group_style(fill, stroke, dashed=False):
    return (f"rounded=1;arcSize=3;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};"
            f"verticalAlign=top;align=left;spacingLeft=10;spacingTop=4;fontSize=13;fontStyle=1;"
            + ("dashed=1;" if dashed else ""))


EDGE = ("edgeStyle=orthogonalEdgeStyle;rounded=1;orthogonalLoop=1;jettySize=auto;html=1;"
        "fontSize=10;endArrow=block;endFill=1;strokeColor=#555555;labelBackgroundColor=#ffffff;")
EDGE_DASH = EDGE + "dashed=1;strokeColor=#999999;"
EDGE_STRAIGHT = ("rounded=0;html=1;fontSize=10;endArrow=block;endFill=1;strokeColor=#555555;"
                 "labelBackgroundColor=#ffffff;")


def label(title, detail=None):
    if detail is None:
        return f"<b>{title}</b>"
    return f"<b>{title}</b><br><span style=\"font-size:10px\">{detail}</span>"


class Page:
    def __init__(self, name, pid):
        self.name, self.pid = name, pid
        self.cells = []
        self.n = 0

    def _id(self, hint):
        self.n += 1
        return f"{self.pid}-{hint}-{self.n}"

    def v(self, value, x, y, w, h, style, hint="v"):
        cid = self._id(hint)
        self.cells.append(
            f'<mxCell id="{cid}" value={quoteattr(value)} style={quoteattr(style)} vertex="1" parent="1">'
            f'<mxGeometry x="{x}" y="{y}" width="{w}" height="{h}" as="geometry"/></mxCell>')
        return cid

    def e(self, src, dst, value="", style=EDGE, points=None, exit_=None, entry=None):
        cid = self._id("e")
        s = style
        if exit_:
            s += f"exitX={exit_[0]};exitY={exit_[1]};exitDx=0;exitDy=0;"
        if entry:
            s += f"entryX={entry[0]};entryY={entry[1]};entryDx=0;entryDy=0;"
        pts = ""
        if points:
            pts = "<Array as=\"points\">" + "".join(f'<mxPoint x="{x}" y="{y}"/>' for x, y in points) + "</Array>"
        self.cells.append(
            f'<mxCell id="{cid}" value={quoteattr(value)} style={quoteattr(s)} edge="1" parent="1" '
            f'source="{src}" target="{dst}"><mxGeometry relative="1" as="geometry">{pts}</mxGeometry></mxCell>')
        return cid

    def xml(self, w, h):
        return (f'<diagram id="{self.pid}" name={quoteattr(self.name)}>'
                f'<mxGraphModel dx="1600" dy="900" grid="1" gridSize="10" guides="1" tooltips="1" connect="1" '
                f'arrows="1" fold="1" page="1" pageScale="1" pageWidth="{w}" pageHeight="{h}" math="0" shadow="0">'
                f'<root><mxCell id="0"/><mxCell id="1" parent="0"/>' + "".join(self.cells) +
                '</root></mxGraphModel></diagram>')


# ======================================================================
# Page 1 — End-to-end hiring workflow (swimlanes x phases)
# ======================================================================
p1 = Page("1 · Hiring workflow", "wf")
LANES = [
    ("Hiring manager · CEO", "#fff9e6", "#d6b656"),
    ("Recruiter", "#eef4fc", "#6c8ebf"),
    ("Candidate", "#eef7ec", "#82b366"),
    ("Platform<br>(API · workers · DB)", "#f7f7f7", "#999999"),
    ("AI &amp; AWS services", "#f5effa", "#9673a6"),
]
LANE_H, BOX_W, BOX_H, SUB_W, LEFT = 150, 182, 70, 206, 40
TOP = 130
PHASES = [
    ("1 · Job intake &amp; approval (M2)", 3),
    ("2 · Resume intake &amp; verification (M3)", 2),
    ("3 · Evidence-backed screening (M4)", 2),
    ("4 · Candidate email &amp; replies (M5)", 3),
    ("5 · Audio assessment (shortlisted only)", 3),
    ("6 · Finalists &amp; CEO interview", 2),
]
col_x, x = [], LEFT + 34
for _, subs in PHASES:
    col_x.append(x)
    x += subs * SUB_W + 24
TOTAL_W = x - LEFT + 10

p1.v("Interview Management System — end-to-end hiring workflow", LEFT, 20, 1400, 40, ST["title"])
p1.v("Every arrow into an orange box is a human approval gate: the AI proposes, a named person decides, "
     "and the approval is bound to the exact version it saw. Source: handoff.md, README, Phase 1 plan, backend/interview_mvp.",
     LEFT, 58, 1700, 24, ST["subtitle"])

for i, (name, fill, stroke) in enumerate(LANES):
    p1.v(name, LEFT, TOP + i * LANE_H, TOTAL_W, LANE_H, lane_style(fill, stroke), "lane")
for (title, subs), cx in zip(PHASES, col_x):
    p1.v(title, cx, TOP - 34, subs * SUB_W + 4, 28, ST["phase"], "phase")
    # light column separators
    p1.v("", cx + subs * SUB_W + 11, TOP, 1, LANE_H * len(LANES),
         "rounded=0;html=1;strokeColor=#cccccc;dashed=1;fillColor=none;", "sep")

HM, REC, CAND, PLAT, AI = range(5)


def box(phase, sub, lane, title, detail=None, kind=None):
    kind = kind or ["hm", "rec", "cand", "plat", "ai"][lane]
    xx = col_x[phase] + sub * SUB_W + (SUB_W - BOX_W) // 2
    yy = TOP + lane * LANE_H + (LANE_H - BOX_H) // 2
    return p1.v(label(title, detail), xx, yy, BOX_W, BOX_H, ST[kind])


# Phase 1 — job intake
a1 = box(0, 0, REC, "Create opening", "assign hiring manager via grant-role")
a2 = box(0, 1, REC, "Enter role notes", "→ Create draft profile")
a3 = box(0, 1, PLAT, "DraftWorker", "structured profile + open questions; manual draft if model fails")
a4 = box(0, 1, AI, "Bedrock · Nova Lite", "job description generation (or local parser)")
a5 = box(0, 2, REC, "Edit draft", "answer questions, competency weights = 100")
a6 = box(0, 2, HM, "✓ Approve profile + screening policy", "opening becomes <i>active</i>", "gate")
p1.e(a1, a2); p1.e(a2, a3); p1.e(a3, a4, "Converse"); p1.e(a3, a5, "draft ready")
p1.e(a5, a6, "submit")

# Phase 2 — resume intake
b1 = box(1, 0, REC, "Upload resume batch", "PDF · DOCX · PNG · JPG; 20 files, 10 MiB each")
b2 = box(1, 0, PLAT, "parse_resume task", "validate, hash, extract; flag exact / likely duplicates")
b3 = box(1, 0, AI, "Bedrock · Nova Lite", "native PDF / image reading (local DOCX &amp; PDF text fallback)")
b4 = box(1, 1, PLAT, "Profile revision + evidence", "page / paragraph citations, date &amp; overlap flags")
b5 = box(1, 1, REC, "✓ Verify profile", "inspect source, correct fields, resolve duplicates", "gate")
p1.e(a6, b1, "opening active", exit_=(1, 0.5), entry=(0.5, 0))
p1.e(b1, b2); p1.e(b2, b3); p1.e(b3, b4, "extraction"); p1.e(b4, b5, "parse_review")

# Phase 3 — screening
c1 = box(2, 0, REC, "Queue screening", "pins approved criteria + verified revision")
c2 = box(2, 0, PLAT, "screen_candidate task", "contact fields &amp; identifiers stripped")
c3 = box(2, 0, AI, "Bedrock · Nova 2 Lite", "per-criterion findings with cited excerpts")
c4 = box(2, 1, PLAT, "Deterministic scoring", "score · coverage → shortlist / manual review / reject")
c5 = box(2, 1, REC, "✓ Approve · clarify · override", "with reason; recommendation kept separately", "gate")
p1.e(b5, c1)
p1.e(c1, c2); p1.e(c2, c3); p1.e(c3, c4, "references validated"); p1.e(c4, c5, "screening_review")

# Phase 4 — email
d1 = box(3, 0, REC, "Prepare email", "shortlist / rejection / clarification template")
d2 = box(3, 1, REC, "✓ Approve &amp; queue", "bound to recipient + message version", "gate")
d3 = box(3, 1, PLAT, "candidate_email task", "recheck pause, recipient, decision; one send key")
d4 = box(3, 1, AI, "Amazon SES (send)", "events via SNS → SQS: delivered · bounced")
d5 = box(3, 2, CAND, "Receives email", "may reply to per-message address")
d6 = box(3, 2, AI, "SES inbound", "raw MIME → S3, notice → SQS")
d7 = box(3, 2, PLAT, "Match reply", "thread token + sender, else unmatched queue")
d8 = box(3, 2, REC, "Handle reply", "route unmatched, draft acknowledgment")
p1.e(c5, d1)
p1.e(d1, d2); p1.e(d2, d3); p1.e(d3, d4, "send")
p1.e(d4, d5, "", exit_=(1, 0.3), entry=(0, 0.5), points=[(col_x[3] + 406, TOP + 4 * LANE_H + 55), (col_x[3] + 406, TOP + 2 * LANE_H + 75)])
p1.e(d5, d6, "reply", exit_=(1, 0.5), entry=(1, 0.5), points=[(col_x[3] + 624, TOP + 2 * LANE_H + 75), (col_x[3] + 624, TOP + 4 * LANE_H + 75)])
p1.e(d6, d7, "poll SQS"); p1.e(d7, d8, "", exit_=(1, 0.3), entry=(1, 0.5), points=[(col_x[3] + 613, TOP + 3 * LANE_H + 61), (col_x[3] + 613, TOP + LANE_H + 75)])

# Phase 5 — audio assessment
e1 = box(4, 0, REC, "Draft 2–4 questions", "with evaluation rubrics")
e2 = box(4, 0, HM, "✓ Approve &amp; publish", "versioned question set", "gate")
e3 = box(4, 1, REC, "Create private link", "7-day token for the candidate")
e4 = box(4, 1, CAND, "Record answers", "mic check, consent, ≤3 min each, resume anytime, submit")
e5 = box(4, 1, PLAT, "Save audio + queue", "one analysis job per answer")
e6 = box(4, 2, PLAT, "AssessmentWorker", "transcribe → cleanup → evaluate; low confidence flagged")
e7 = box(4, 2, AI, "Transcribe + Nova 2 Lite", "speech-to-text, then rubric score with quotes")
e8 = box(4, 2, REC, "Review evidence", "listen, read transcript, set score where flagged")
p1.e(c5, e1, "shortlisted → assessment", exit_=(0.75, 0), entry=(0, 0.5), points=[(col_x[2] + SUB_W + 12 + 136, TOP + LANE_H - 16), (col_x[4] - 12, TOP + LANE_H - 16), (col_x[4] - 12, TOP + LANE_H + 75)])
p1.e(e1, e2); p1.e(e2, e3, "published", exit_=(1, 0.5), entry=(0.5, 0))
p1.e(e3, e4, "link"); p1.e(e4, e5, "submit")
p1.e(e5, e6); p1.e(e6, e7, "", exit_=(0.35, 1), entry=(0.35, 0)); p1.e(e7, e6, "", exit_=(0.65, 0), entry=(0.65, 1))
p1.e(e6, e8, "scores", exit_=(0.5, 0), entry=(0.5, 1), points=[])

# Phase 6 — finalists
f1 = box(5, 0, PLAT, "Rank candidates", "equal-weight average; recommend top 3 (tie check)")
f2 = box(5, 0, HM, "✓ Approve interview shortlist", "with reason, tied to score snapshot", "gate")
f3 = box(5, 1, HM, "CEO interview tab", "shows approved finalists")
f4 = box(5, 1, PLAT, "CEO calendar &amp; invites", "not built yet", "pending")
p1.e(e8, f1, "", exit_=(1, 0.5), entry=(0, 0.3))
p1.e(f1, f2, "recommendation", exit_=(0.5, 0), entry=(0.5, 1))
p1.e(f2, f3); p1.e(f3, f4, "next", EDGE_DASH)

# cross-cutting footer + legend
fy = TOP + len(LANES) * LANE_H + 24
p1.v("<b>Always on, across every phase</b><br>"
     "• Opening pause / resume / terminate (paused openings stop new work and unsent email)"
     "&nbsp;&nbsp;• Approvals bound to a version; a new criteria version flags old recommendations for re-screening<br>"
     "• Append-only audit log for every human and worker change&nbsp;&nbsp;• Global email dispatch pause (operator CLI)"
     "&nbsp;&nbsp;• Timed-out sends go to reconciliation, never auto-resent<br>"
     "• Operator-approved candidate erasure (files, profiles, email, audio, S3 objects)"
     "&nbsp;&nbsp;• Model cost &amp; latency telemetry with candidate content kept out",
     LEFT, fy, TOTAL_W - 560, 96, ST["note"])
lx = LEFT + TOTAL_W - 540
p1.v("<b>Legend</b>", lx, fy, 530, 96, group_style("#ffffff", "#bbbbbb"))
for i, (k, t) in enumerate([("gate", "Human approval gate"), ("rec", "Recruiter step"), ("hm", "Hiring manager step"),
                            ("cand", "Candidate step"), ("plat", "Platform / worker"), ("ai", "AI or AWS service"),
                            ("pending", "Not built yet")]):
    p1.v(t, lx + 12 + (i % 4) * 128, fy + 28 + (i // 4) * 32, 118, 26, ST[k].replace("fontSize=11", "fontSize=10"))
P1_W, P1_H = LEFT + TOTAL_W + 40, fy + 140

# ======================================================================
# Page 2 — Technical architecture
# ======================================================================
p2 = Page("2 · Technical architecture", "arch")
p2.v("Interview Management System — technical architecture", 40, 20, 1400, 40, ST["title"])
p2.v("One Python process: Uvicorn serves the FastAPI API and the static frontend on the same origin, and runs the "
     "background workers as asyncio tasks. SQLite is the single source of truth. AWS (us-east-1) provides models, speech and email.",
     40, 58, 1900, 24, ST["subtitle"])

MX, MW = 40, 1200            # main column
DX, DW = 1270, 300           # adapters column
AX, AW = 1600, 620           # AWS column
IW = (MW - 40 - 4 * 12) // 5  # inner box width for 5-across rows

# Clients
clients = p2.v("Clients", MX, 100, MW, 130, group_style("#f5f9ff", "#6c8ebf"))
cw = (MW - 40 - 2 * 12) // 3
p2.v(label("Staff hiring workspace", "frontend/index.html + dashboard.js, resumes.js, screening.js, email.js, "
           "operations.js, interview-journey.js · vanilla JS, hash routing, cookie session"),
     MX + 20, 135, cw, 80, ST["rec"])
p2.v(label("Candidate assessment portal", "frontend/candidate.html + candidate.js · /assessment/{token}, "
           "browser MediaRecorder, no login, 7-day private link"), MX + 20 + cw + 12, 135, cw, 80, ST["cand"])
p2.v(label("Operator CLI (python -m interview_mvp)", "serve · create-user · grant-role · reconcile-email · erase-candidate · "
           "pause-email · resume-email · list-unmatched-email — opens the database directly"),
     MX + 20 + 2 * (cw + 12), 135, cw, 80, ST["plat"])

# FastAPI app
api = p2.v("Uvicorn · FastAPI app (backend/interview_mvp/api.py) — 127.0.0.1:8031 dev / :8032 staging · static /assets → frontend/",
           MX, 270, MW, 250, group_style("#ffffff", "#333333"))
p2.v(label("Middleware &amp; security",
           "TrustedHost · CSRF header X-Workflow-Request on every write · CSP, nosniff, no-referrer, no-store · "
           "scrypt passwords, 8 h session cookie stored as SHA-256 · opening-scoped roles (recruiter / hiring_manager) · "
           "OpenAPI docs disabled"), MX + 20, 302, MW - 40, 52, ST["note"])
routes = [
    ("Session", "/api/session login · logout"), ("Openings &amp; actions", "pause · resume · terminate"),
    ("Job criteria", "draft · edit · approve"), ("Resume intake", "batches · documents · profiles · duplicates"),
    ("Screening", "queue · review queue · decision · reopen"),
    ("Candidate email", "messages · approve · replies · unmatched"), ("Provider webhook", "signed; Resend only"),
    ("Assessment (staff)", "drafts · publish · link · evaluation · finalists"),
    ("Assessment (candidate)", "token: consent · answers · audio · submit"),
    ("Operations &amp; audit", "metrics · audit log · task retry"),
]
for i, (t, d) in enumerate(routes):
    p2.v(label(t, d), MX + 20 + (i % 5) * (IW + 12), 366 + (i // 5) * 74, IW, 62,
         ST["rec"].replace("#dae8fc", "#ffffff"))

# Domain services
svc = p2.v("Domain services (plain Python classes; one SQLite write transaction per command, with version checks + audit)",
           MX, 560, MW, 200, group_style("#fafafa", "#666666"))
svcs = [
    ("Workflow", "workflow.py · opening state, stage transitions, roles, enqueue_task, audit"),
    ("JobIntake", "job_intake.py + profile_schema.py · versioned criteria, stale-work flags"),
    ("ResumeIntake", "resume_intake / documents / profile / duplicates · cited evidence"),
    ("ScreeningReview", "screening.py + screening_rules.py · deterministic score &amp; coverage"),
    ("CandidateEmail", "candidate_email.py + email_records.py · versioned drafts, reply threads"),
    ("AudioAssessments", "assessment.py · questions, private links, consent, audio storage"),
    ("AssessmentAnalysis", "assessment_analysis.py · reviews, ranking, finalist snapshot"),
    ("Operations", "operations.py · task &amp; delivery metrics, global email pause"),
    ("Privacy", "privacy.py · erase_candidate, provider object deletion, replay suppression"),
    ("Model telemetry", "model_telemetry.py · latency, tokens, cost per model call"),
]
for i, (t, d) in enumerate(svcs):
    p2.v(label(t, d), MX + 20 + (i % 5) * (IW + 12), 592 + (i // 5) * 80, IW, 68, ST["plat"])

# Workers
wkg = p2.v("Background workers — asyncio tasks started in the app lifespan, run in a thread pool",
           MX, 800, MW, 150, group_style("#fffaf0", "#d79b00"))
WW = (MW - 40 - 3 * 12) // 4
wk = [
    ("DraftWorker", "job_intake.py · builds job-profile drafts"),
    ("Worker (task queue)", "worker.py · parse_resume · screen_candidate · candidate_email · 120 s lease, 3 attempts, "
     "crash after send → reconcile"),
    ("AssessmentWorker", "assessment_analysis.py · per answer: transcribe → cleanup → evaluate, backoff"),
    ("SES event poller", "ses_email.py · polls SQS for delivery events and inbound replies"),
]
for i, (t, d) in enumerate(wk):
    p2.v(label(t, d), MX + 20 + i * (WW + 12), 835, WW, 95, ST["gate"].replace("strokeWidth=2.5;", ""))

# SQLite
db = p2.v("SQLite · .local/recruiting.db (staging: .local/staging/recruiting.db) · migrations 001–010 tracked by PRAGMA user_version · "
          "foreign keys on · resumes and audio stored as BLOBs", MX, 990, MW, 200, group_style("#eef3fb", "#6c8ebf"))
tables = [
    ("Identity &amp; access", "staff · staff_sessions · opening_staff"),
    ("Openings &amp; criteria", "openings · criteria_versions"),
    ("Applications &amp; resumes", "applications · documents · resume_batches · batch_files · profile_versions · duplicates"),
    ("Screening &amp; decisions", "screening_results · decisions"),
    ("Email", "communications · email_messages · versions · sends · provider_events · replies · erased_identifiers"),
    ("Workflow &amp; ops", "tasks · audit_events · release_controls · release_control_events · model_calls"),
    ("Assessments", "versions · sessions · answers (audio) · analysis · answer_reviews · finalist_approvals · finalists"),
]
TW = (MW - 40 - 6 * 12) // 7
for i, (t, d) in enumerate(tables):
    p2.v(label(t, d), MX + 20 + i * (TW + 12), 1040, TW, 135, ST["db"])

# group-level flow in the main column
p2.e(clients, api, "JSON over HTTP (same origin) · cookie session or candidate token", exit_=(0.5, 1), entry=(0.5, 0))
p2.e(api, svc, "calls", exit_=(0.5, 1), entry=(0.5, 0))
p2.e(svc, db, "read / write", exit_=(0, 0.5), entry=(0, 0.3), points=[(MX - 20, 660), (MX - 20, 1050)])
p2.e(svc, wkg, "queued work is stored as task rows", EDGE_DASH, exit_=(0.5, 1), entry=(0.5, 0))
p2.e(wkg, db, "claim · lease · finish", exit_=(0.5, 1), entry=(0.5, 0))

# Adapters column (aligned with the AWS services they call)
adg = p2.v("Provider adapters<br><span style=\"font-weight:normal;font-size:10px\">env-configured, swappable</span>",
           DX, 250, DW, 950, group_style("#faf5ff", "#9673a6"))
p2.e(wkg, adg, "handlers", exit_=(1, 0.5), entry=(0, (875 - 250) / 950))
AD_X, AD_W = DX + 15, DW - 30
ad_pg = p2.v(label("profile_generator.py", "INTERVIEW_BEDROCK_MODEL_ID · local parser fallback"), AD_X, 300, AD_W, 90, ST["ai"])
ad_rm = p2.v(label("resume_model.py", "INTERVIEW_RESUME_MODEL_ID · native PDF / image input"), AD_X, 410, AD_W, 90, ST["ai"])
ad_sm = p2.v(label("screening_model.py", "INTERVIEW_SCREENING_MODEL_ID · local matcher fallback"), AD_X, 520, AD_W, 90, ST["ai"])
ad_aa = p2.v(label("assessment_ai.py", "AwsTranscriber · LocalWhisper · HostedWhisper · BedrockAnswerEvaluator"), AD_X, 640, AD_W, 90, ST["ai"])
ad_se = p2.v(label("ses_email.py", "SESEmail: send, poll SQS, read and delete inbound MIME"), AD_X, 770, AD_W, 208, ST["ai"])
ad_rs = p2.v(label("email_provider.py", "ResendEmail + signed webhook (fallback provider)"), AD_X, 1105, AD_W, 80, ST["ai"])

# AWS column
p2.v("AWS · us-east-1 (existing credential chain; no keys in settings)", AX, 250, AW, 800, group_style("#fffaf2", "#ff9900"))
BX, BW2 = AX + 20, (AW - 60) // 2
BX2 = BX + BW2 + 20
bed = p2.v(label("Amazon Bedrock runtime · Converse API",
                 "Nova Lite (us.amazon.nova-lite-v1:0) → job intake, resume reading<br>"
                 "Nova 2 Lite (us.amazon.nova-2-lite-v1:0) → screening, answer evaluation<br>"
                 "outputs are schema-validated; citations checked against the source"), BX, 300, AW - 40, 310, ST["aws"])
trn = p2.v(label("Amazon Transcribe", "en-US speech-to-text; job deleted after use"), BX, 640, BW2, 90, ST["aws"])
tb = p2.v(label("S3 temp audio bucket", "private, encrypted · assessment-transcribe-stack.yaml"), BX2, 640, BW2, 90, ST["aws"])
R1, R2, R3, RH = 770, 846, 922, 56
sesout = p2.v(label("SES v2 · send", "hiring@reply.example.com · sandbox 200/day"), BX, R1, BW2, RH, ST["aws"])
snso = p2.v(label("SNS outbound topic", "delivery · bounce · complaint"), BX2, R1, BW2, RH, ST["aws"])
sqs = p2.v(label("SQS event queue + DLQ", "encrypted; polled by the app"), BX, R2, BW2, RH, ST["aws"])
snsi = p2.v(label("SNS inbound topic", "new reply notice"), BX2, R2, BW2, RH, ST["aws"])
s3in = p2.v(label("S3 inbound bucket", "raw MIME under inbound/"), BX, R3, BW2, RH, ST["aws"])
sesin = p2.v(label("SES inbound receipt rule", "reply domain reply.example.com"), BX2, R3, BW2, RH, ST["aws"])
p2.v("DNS at GoDaddy: DKIM CNAMEs + MX → inbound-smtp.us-east-1. SES stack: ses-stack.yaml (CloudFormation).",
     BX, 990, AW - 40, 40, ST["note"].replace("fontSize=11", "fontSize=10"))

# Optional / not active
p2.v("Optional or not active yet", AX, 1080, AW, 190, group_style("#ffffff", "#999999", dashed=True))
rs = p2.v(label("Resend API", "earlier provider; posts signed webhook to /api/email/provider-webhook"), BX, 1115, BW2, 60, ST["pending"])
lw = p2.v(label("Local Whisper service", "backend/whisper_service.py · faster-whisper :8036"), BX2, 1115, BW2, 60, ST["pending"])
hw = p2.v(label("OpenAI whisper-1", "hosted; tested keys returned 401"), BX, 1190, BW2, 60, ST["pending"])
cal = p2.v(label("CEO calendar &amp; invites", "next step after shortlist approval"), BX2, 1190, BW2, 60, ST["pending"])

# adapter → AWS edges (horizontal, aligned)
p2.e(ad_pg, bed, "Converse", exit_=(1, 0.5), entry=(0, (345 - 300) / 310))
p2.e(ad_rm, bed, "Converse", exit_=(1, 0.5), entry=(0, (455 - 300) / 310))
p2.e(ad_sm, bed, "Converse", exit_=(1, 0.5), entry=(0, (565 - 300) / 310))
p2.e(ad_aa, trn, "start / poll job", exit_=(1, 0.65), entry=(0, (698.5 - 640) / 90))
p2.e(ad_aa, bed, "evaluate", exit_=(1, 0.2), entry=(0, 0.96), points=[(AX - 15, 658), (AX - 15, 598)])
p2.e(trn, tb, "audio in", exit_=(1, 0.5), entry=(0, 0.5))
p2.e(ad_se, sesout, "SendEmail", exit_=(1, (R1 + RH / 2 - 770) / 208), entry=(0, 0.5))
p2.e(sqs, ad_se, "poll", exit_=(0, 0.5), entry=(1, (R2 + RH / 2 - 770) / 208))
p2.e(ad_se, s3in, "get / delete MIME", exit_=(1, (R3 + RH / 2 - 770) / 208), entry=(0, 0.5))
p2.e(sesout, snso, "events", exit_=(1, 0.5), entry=(0, 0.5))
p2.e(snso, sqs, "", exit_=(0.15, 1), entry=(0.85, 0), points=[(BX2 + BW2 * 0.15, R1 + RH + 10), (BX + BW2 * 0.85, R1 + RH + 10)])
p2.e(sesin, s3in, "store", exit_=(0, 0.5), entry=(1, 0.5))
p2.e(sesin, snsi, "notify", exit_=(0.5, 0), entry=(0.5, 1))
p2.e(snsi, sqs, "", exit_=(0, 0.5), entry=(1, 0.5))
p2.e(ad_rs, rs, "optional", EDGE_DASH, exit_=(1, 0.5), entry=(0, 0.5))
P2_W, P2_H = AX + AW + 40, 1310

# ======================================================================
# Page 3 — State machines
# ======================================================================
p3 = Page("3 · State machines", "sm")
p3.v("State machines enforced by the backend", 40, 20, 1200, 40, ST["title"])
p3.v("Every transition runs in one SQLite write transaction with a version check, and writes an audit event. "
     "Workers only claim tasks whose prerequisites are still current.", 40, 58, 1500, 24, ST["subtitle"])

SW, SH = 150, 46

# Opening lifecycle
p3.v("Opening lifecycle · openings.state", 40, 100, 900, 220, group_style("#ffffff", "#bbbbbb"))
o0 = p3.v("", 70, 196, 20, 20, ST["start"])
o1 = p3.v("draft", 140, 183, SW, SH, ST["state"])
o2 = p3.v("active", 400, 183, SW, SH, ST["state_ok"])
o3 = p3.v("paused", 660, 140, SW, SH, ST["state_warn"])
o4 = p3.v("terminated", 660, 250, SW, SH, ST["state_end"])
p3.e(o0, o1); p3.e(o1, o2, "hiring manager<br>approves criteria")
p3.e(o2, o3, "pause", exit_=(1, 0.25), entry=(0, 0.5))
p3.e(o3, o2, "resume", exit_=(0.5, 0), entry=(0.5, 0), points=[(735, 125), (475, 125)])
p3.e(o2, o4, "terminate", exit_=(1, 0.75), entry=(0, 0.5))
p3.e(o3, o4, "terminate", exit_=(0.5, 1), entry=(0.5, 0))
p3.e(o1, o4, "terminate", exit_=(0.5, 1), entry=(0, 0.75), points=[(215, 285)])

# Application stage
p3.v("Candidate application stage · applications.stage (STAGE_TRANSITIONS in workflow.py)", 40, 350, 1640, 260,
     group_style("#ffffff", "#bbbbbb"))
st_names = ["intake", "parse_pending", "parse_review", "ready_to_screen", "screening_review", "decision_recorded",
            "communication_complete"]
st_ids = []
for i, n in enumerate(st_names):
    sty = ST["state_ok"] if n == "communication_complete" else ST["state_warn"] if n in ("parse_review", "screening_review") else ST["state"]
    st_ids.append(p3.v(n, 70 + i * 230, 470, 170, SH, sty))
s0 = p3.v("", 20, 483, 20, 20, ST["start"])
p3.e(s0, st_ids[0])
p3.e(st_ids[0], st_ids[1], "resume attached")
p3.e(st_ids[1], st_ids[2], "parsed")
p3.e(st_ids[2], st_ids[3], "recruiter verifies")
p3.e(st_ids[3], st_ids[4], "screening done")
p3.e(st_ids[4], st_ids[5], "recruiter decides")
p3.e(st_ids[5], st_ids[6], "email sent")
p3.e(st_ids[1], st_ids[3], "clean parse", exit_=(0.5, 0), entry=(0.5, 0), points=[(70 + 230 + 85, 430), (70 + 3 * 230 + 85, 430)])
for k in (3, 4, 5):
    p3.e(st_ids[k], st_ids[2], "reopen / clarify / new evidence" if k == 5 else "", EDGE_DASH,
         exit_=(0.5, 1), entry=(0.5, 1), points=[(70 + k * 230 + 85, 560 + (k - 3) * 12), (70 + 2 * 230 + 85, 560 + (k - 3) * 12)])

# Task lifecycle
p3.v("Worker task · tasks.status (parse_resume · screen_candidate · candidate_email)", 40, 640, 900, 300,
     group_style("#ffffff", "#bbbbbb"))
t0 = p3.v("", 70, 776, 20, 20, ST["start"])
t1 = p3.v("queued", 130, 763, SW, SH, ST["state"])
t2 = p3.v("running<br><span style=\"font-size:10px\">120 s lease</span>", 360, 763, SW, SH, ST["state"])
t3 = p3.v("succeeded", 640, 680, SW, SH, ST["state_ok"])
t4 = p3.v("failed", 640, 745, SW, SH, ST["state_end"])
t5 = p3.v("cancelled", 640, 810, SW, SH, ST["state_end"])
t6 = p3.v("reconcile<br><span style=\"font-size:10px\">email outcome unknown</span>", 640, 875, SW, 52, ST["state_warn"])
p3.e(t0, t1); p3.e(t1, t2, "claim<br>(opening active,<br>prereqs current)")
p3.e(t2, t3, "", exit_=(1, 0.2), entry=(0, 0.5))
p3.e(t2, t4, "3 attempts used", exit_=(1, 0.5), entry=(0, 0.5))
p3.e(t2, t5, "terminated / stale", exit_=(1, 0.7), entry=(0, 0.5))
p3.e(t2, t6, "crash after dispatch", exit_=(0.8, 1), entry=(0, 0.5))
p3.e(t2, t1, "lease expired / retryable", EDGE_DASH, exit_=(0.5, 1), entry=(0.5, 1), points=[(435, 850), (205, 850)])
p3.e(t4, t1, "staff retry", EDGE_DASH, exit_=(0.5, 0), entry=(0.5, 0), points=[(715, 735), (840, 735), (840, 672), (205, 672)])
p3.e(t6, t3, "operator reconcile-email", EDGE_DASH, exit_=(1, 0.5), entry=(1, 0.5), points=[(900, 901), (900, 703)])

# Assessment analysis
p3.v("Assessment answer analysis · assessment_analysis.phase", 980, 640, 480, 300, group_style("#ffffff", "#bbbbbb"))
a0 = p3.v("", 1000, 700, 20, 20, ST["start"])
aa1 = p3.v("transcribe<br><span style=\"font-size:10px\">poll every 3 s</span>", 1050, 687, 170, SH, ST["state"])
aa2 = p3.v("cleanup<br><span style=\"font-size:10px\">delete S3 audio + job</span>", 1050, 777, 170, SH, ST["state"])
aa3 = p3.v("evaluate<br><span style=\"font-size:10px\">rubric score + quotes</span>", 1270, 777, 170, SH, ST["state"])
aa4 = p3.v("done<br><span style=\"font-size:10px\">flag if low confidence</span>", 1270, 867, 170, SH, ST["state_ok"])
p3.e(a0, aa1); p3.e(aa1, aa2, "transcript ready"); p3.e(aa2, aa3); p3.e(aa3, aa4, "")
p3.e(aa1, aa3, "no cleanup needed<br>(Whisper)", EDGE_DASH, exit_=(1, 0.5), entry=(0.5, 0), points=[(1355, 710)])

# Email outcomes
p3.v("Email delivery outcome · email_sends / provider events", 980, 100, 480, 220, group_style("#ffffff", "#bbbbbb"))
m1 = p3.v("approved &amp; queued", 1000, 140, 140, 40, ST["state"])
m2 = p3.v("provider accepted", 1160, 140, 140, 40, ST["state"])
m3 = p3.v("delivered", 1320, 130, 120, 34, ST["state_ok"])
m4 = p3.v("bounced", 1320, 175, 120, 34, ST["state_end"])
m5 = p3.v("failed / rejected", 1160, 240, 140, 40, ST["state_end"])
m6 = p3.v("unknown → reconcile", 1000, 240, 140, 40, ST["state_warn"])
p3.e(m1, m2); p3.e(m2, m3, "", exit_=(1, 0.3), entry=(0, 0.5)); p3.e(m2, m4, "", exit_=(1, 0.7), entry=(0, 0.5))
p3.e(m1, m5, "", exit_=(0.75, 1), entry=(0.25, 0)); p3.e(m1, m6, "timeout", exit_=(0.5, 1), entry=(0.5, 0))
P3_W, P3_H = 1720, 980

xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<mxfile host="app.diagrams.net" agent="Claude Code" version="24.7.0">'
       + p1.xml(P1_W, P1_H) + p2.xml(P2_W, P2_H) + p3.xml(P3_W, P3_H) + "</mxfile>\n")
with open(OUT, "w", encoding="utf-8") as fh:
    fh.write(xml)
print("wrote", OUT, len(xml), "bytes")

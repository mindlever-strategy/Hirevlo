import asyncio
import hashlib
import html
import re
from contextlib import asynccontextmanager, suppress
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any, Literal
from urllib.parse import quote, unquote, urlsplit

from fastapi import Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool

from .admin import Admin
from .team import Teams
from .trials import DAY, REQUESTS_PER_CLIENT, Trials, forget_old_requests
from .failures import describe
from .deployment import deployment_from_env, is_hosted, legal_from_env, staff_mfa_required
from .scanning import configured_upload_scanner, file_problem
from .database import Database, WorkflowError, audit
from .assessment import AudioAssessments, AssessmentQuestion, AssessmentSettings, InvalidAssessmentLink, MAX_AUDIO_BYTES, MAX_QUESTIONS, MIN_QUESTIONS
from .assessment_ai import configured_answer_evaluator, configured_transcriber
from .agents.mode import agent_switches
from .agents.openings import OpeningAgentWorker
from .agents.orchestrator import Orchestrator
from .agents.proposals import Approvals
from .agents.run import agent_run_handler
from .agents.tasks import agent_task_handler
from .assessment_analysis import AssessmentAnalysis, AssessmentWorker
from .candidate_email import CandidateEmail, accept_webhook
from .candidate_access import LinkVerification
from .email_provider import MAX_WEBHOOK_BYTES, configured_email_provider, verify_webhook, mailbox
from .final_review import FinalReview
from .interviewers import Interviewers
from .identity import BROWSER_COOKIE, BROWSER_SECONDS, MAX_IMAGE_BYTES, IdentityReviews, expire_identity_images
from .metricai_export import configured_reporter
from .notices import reminder
from .operations import opening_operations
from .plans import MAX_ROUNDS, HiringPlans, Interviewer, RoundDraft, RoundName
from .rounds import MAX_UPLOAD_BYTES, RoundWork
from .scheduling import Scheduling, expire_holds
from .invitations import Invitations
from .job_intake import DraftWorker, JobIntake
from .profile_generator import configured_generator
from .profile_schema import JobProfile
from .resume_documents import MAX_BATCH_BYTES, MAX_BATCH_FILES, MAX_FILE_BYTES, filename_only, validate_upload
from .resume_intake import IncomingResume, ResumeIntake, parse_document
from .resume_model import configured_resume_reader
from .resume_profile import ResumeValues
from .screening import ScreeningReview, run_screening
from .screening_model import configured_screening_evaluator
from .security import SESSION_COOKIE, SESSION_SECONDS, StaffAuth, failure_limiter, too_many_attempts
from .worker import Worker, WorkResult
from .workflow import Workflow, opening_for, application_for, check_opening_state


PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATIC = PROJECT_ROOT / "frontend"
ASSET_REFERENCE = re.compile(r'(/assets/[\w.-]+\.(?:js|css))"')


CONTACT_PLACEHOLDER = "demo@example.com"
LEGAL_LINKS = re.compile(r'<span class="legal-links">.*?</span>', re.DOTALL)
DRAFT_NOTE = re.compile(r'<p class="draft-note">.*?</p>', re.DOTALL)


CRAWL_BLOCKED = ("/api/", "/setup/", "/trial/", "/assessment/", "/book/", "/round/", "/status/")
PRIVATE_PAGES = {"/app", "/admin"}
PRIVATE_PREFIXES = ("/api/", "/setup/", "/trial/", "/assessment/", "/book/", "/round/", "/status/")
ORIGIN_TAG = re.compile(r'[ \t]*<(?:link|meta)[^>\n]*\{\{site_origin\}\}[^>\n]*>\n?')
ORIGIN_SCRIPT = re.compile(r'[ \t]*<script type="application/ld\+json">(?:(?!</script>).)*?\{\{site_origin\}\}.*?</script>\n?', re.DOTALL)


def page(name, *, private=False, contact=None, legal=None, origin=None):
    """Serve a page whose script and style addresses carry a content hash, so no browser keeps a stale copy after an upgrade.
    Without ``legal`` its links to the terms and privacy pages are left out, because those pages aren't published.
    ``origin`` is the public address; without it, tags that need an absolute address (canonical, social previews,
    structured data) are left out rather than pointing at a guess."""
    def tagged(match):
        asset = STATIC / match.group(1).removeprefix("/assets/")
        version = hashlib.sha256(asset.read_bytes()).hexdigest()[:12] if asset.is_file() else "missing"
        return f'{match.group(1)}?v={version}"'
    content = ASSET_REFERENCE.sub(tagged, (STATIC / name).read_text(encoding="utf-8"))
    if origin:
        content = content.replace("{{site_origin}}", origin.rstrip("/"))
    else:
        content = ORIGIN_SCRIPT.sub("", ORIGIN_TAG.sub("", content))
    if contact:
        content = content.replace(CONTACT_PLACEHOLDER, html.escape(contact))
    if legal is None:
        content = LEGAL_LINKS.sub("", content)
    else:
        content = content.replace("{{company_address}}", html.escape(legal.address)).replace("{{legal_date}}", legal.date)
        if legal.approved:
            content = DRAFT_NOTE.sub("", content)
    return HTMLResponse(content, headers={"Cache-Control": "no-store" if private else "no-cache"})
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Password = Annotated[str, StringConstraints(min_length=1, max_length=256)]
LIMIT_WINDOW_SECONDS = 15 * 60
FAILED_SIGN_INS_PER_ACCOUNT = 5
FAILED_SIGN_INS_PER_CLIENT = 20
INVALID_LINKS_PER_CLIENT = 30
LOOP_RETRY_SECONDS = 5             # a background loop that fails waits this long, then twice as long each time ...
LOOP_RETRY_LIMIT = 5 * 60           # ... up to this


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid")
    justification: Reason


class VersionedCommand(Command):
    version: int


class OpeningCommand(Command):
    title: Text


class ApplicationCommand(Command):
    name: Text
    email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254)] | None = None


class CriteriaCommand(Command):
    intake: Annotated[str, StringConstraints(strip_whitespace=True, max_length=8000)] = ""
    profile: JobProfile | None = None
    generate: bool = False


class DraftChange(Command):
    profile: JobProfile
    edit_version: int


class CriteriaApproval(VersionedCommand):
    edit_version: int


class ScreeningCommand(VersionedCommand):
    criteria_id: Text


class ScreeningDecision(VersionedCommand):
    result_id: Text
    action: Literal["approve", "clarify", "override"]
    disposition: Literal["shortlist", "reject"] | None = None


class ProfileReview(VersionedCommand):
    revision: int
    values: ResumeValues
    verify: bool = False
    acknowledge_unknowns: bool = False


class DuplicateReview(VersionedCommand):
    resolution: Literal["link", "keep_separate", "dismiss"]


class CandidateEmailDraft(Command):
    reply_id: Text | None = None


class CandidateEmailApproval(Command):
    version_id: Text


class CandidateEmailEdit(CandidateEmailApproval):
    recipient: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=254)]
    subject: Text
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)]


class CandidateReplyRoute(Command):
    application_id: Text


class AssessmentDraft(Command):
    questions: Annotated[list[AssessmentQuestion], Field(min_length=MIN_QUESTIONS, max_length=MAX_QUESTIONS)]
    expected_version_id: Text | None = None
    settings: AssessmentSettings = Field(default_factory=AssessmentSettings)
    round_id: Text | None = None


class PlanDraft(Command):
    template: Text
    rounds: Annotated[list[RoundDraft], Field(min_length=1, max_length=MAX_ROUNDS - 1)] | None = None


class RoundDetails(Command):
    name: RoundName
    interviewer: Interviewer | None = None


class InterviewSlot(Command):
    starts_at: Annotated[str, StringConstraints(max_length=40)]
    minutes: Annotated[int, Field(strict=True, ge=15, le=240)]
    location: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class StaffBooking(Command):
    slot_id: Text


class SlotChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slot_id: Text


class PlanWeights(Command):
    weights: dict[Annotated[str, StringConstraints(max_length=64)], Annotated[int, Field(strict=True, ge=0, le=100)] | None]
    expected_weights: dict[Annotated[str, StringConstraints(max_length=64)], Annotated[int, Field(strict=True, ge=0, le=100)] | None] | None = None


class RoundDecision(Command):
    outcome: Literal["advance", "reject"]
    scorecard: dict[Annotated[str, StringConstraints(max_length=200)], int] | None = None


class RoundContentDraft(Command):
    content: dict
    expected_id: Text | None = None


class RoundMarks(Command):
    marks: dict[Annotated[str, StringConstraints(max_length=4)], int] | None = None
    score: Annotated[int, Field(strict=True, ge=0, le=100)] | None = None
    expected_reviewed_at: Text | None = None


class RoundAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answers: dict


class AssessmentLink(Command):
    replace: bool = False
    identity_mode: Literal["email_code"] | None = None


class VerificationCode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{6}$")]


class IdentityReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["consistent", "flag"]
    reason: Reason


class InterviewIdentity(Command):
    round_id: Text

class AssessmentRecovery(Command):
    question_index: Annotated[int, Field(ge=0, le=9)] | None = None
    extra_seconds: Annotated[int, Field(ge=0, le=86400)] = 0
    extra_attempts: Annotated[int, Field(ge=0, le=3)] = 0

class RoundRecovery(Command):
    extra_seconds: Annotated[int, Field(ge=1, le=86400)]

class WrittenResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    response: Annotated[str, StringConstraints(min_length=1, max_length=8000)]


class RecordingConsent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    accepted: bool
    photos: bool = False


class AssessmentScoreReview(Command):
    score: Annotated[int, Field(strict=True, ge=0, le=100)]
    expected_reviewed_at: Text | None = None


class FinalistApproval(Command):
    snapshot: Text
    session_ids: Annotated[list[Text], Field(min_length=1, max_length=50)]
    round_id: Text | None = None


class Credentials(BaseModel):
    username: Text
    password: Password
    code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=12)] | None = None


class CandidateAccessSettings(Command):
    support_email: Annotated[str, StringConstraints(max_length=254)] | None = None
    require_code: bool = True


class PanelAssignment(Command):
    username: Text
    email: Annotated[str, StringConstraints(max_length=254)] | None = None
    buffer_minutes: Annotated[int, Field(ge=0, le=120)] = 15
    remove: bool = False


class BlockedTime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    starts_at: Text
    ends_at: Text


class BookingConfirmation(Command):
    revision: Annotated[int, Field(ge=0)]


class InterviewFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notes: Reason
    scorecard: dict[Text, Annotated[int, Field(strict=True, ge=1, le=5)]]
    expected_revision: Annotated[int, Field(ge=0)]


class FinalDecision(Command):
    outcome: Literal["hire", "reject", "hold", "additional_interview", "reassessment", "withdraw"]
    snapshot: Text
    prior_id: Text | None = None
    review_at: Text | None = None
    instructions: Reason | None = None


class FollowupReview(Command):
    score: Annotated[int, Field(strict=True, ge=0, le=100)]


class Reminder(Command):
    kind: Literal["assessment", "round"]
    session_id: Text


class ProposalApproval(BaseModel):
    """A reason is needed only when the person changed what the agent prepared."""
    model_config = ConfigDict(extra="forbid")
    justification: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None
    changes: dict[str, Any] | None = None


class BulkApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_ids: Annotated[list[Text], Field(min_length=1, max_length=200)]
    justification: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None
    evidence_reviewed: bool = False


Email = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=254)]


class NewPerson(Command):
    name: Text
    email: Email


class NewCustomer(NewPerson):
    company: Text


class CompanyName(Command):
    name: Text


class SignInSwitch(Command):
    enabled: bool


class OfferChange(Command):
    offer: Literal["trial", "single", "small", "standard"]
    base_cents: Annotated[int, Field(strict=True, ge=0)]
    extra_cents: Annotated[int, Field(strict=True, ge=0)]
    request_id: Text | None = None


class UpgradeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    offer: Literal["single", "small", "standard"]


class TeamInvite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text
    email: Email
    role: Literal["hiring_manager", "recruiter"]


class TrialRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Text
    company: Text
    email: Email


class FreeCandidates(Command):
    count: Annotated[int, Field(strict=True, ge=1, le=100)]


class TeamRole(Command):
    staff_id: Text
    role: Literal["recruiter", "hiring_manager"]
    remove: bool = False


class SetupAccount(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: Annotated[str, StringConstraints(min_length=12, max_length=256)]
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=6, max_length=10)]


def create_app(db_path: Path | str | None = None, *, secure_cookie: bool = True,
               allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1"), generate_profiles: bool = True,
               parse_resumes: bool = True, screen_candidates: bool = True, run_agents: bool = True, email_provider=None,
               email_webhook_secret: str | None = None, dispatch_email: bool = True,
               assessment_transcriber=None, assessment_evaluator=None, process_assessments: bool = True,
               background: str | None = None, public_origin: str | None = None, upload_scanner=None,
               require_staff_mfa: bool | None = None):
    """``background`` is "in_process" (this process runs the worker loops; the default) or "external" (serve requests
    only; ``python -m interview_mvp worker`` runs the loops). INTERVIEW_BACKGROUND_WORK sets the default.

    ``public_origin`` (default: INTERVIEW_PUBLIC_ORIGIN) is the address in links emailed to candidates; when unset the
    staff request's own address is used, as before. Its host is always allowed."""
    if public_origin is None:
        public_origin = deployment_from_env().public_origin
    if public_origin:
        allowed_hosts = tuple(dict.fromkeys((*allowed_hosts, urlsplit(public_origin).hostname)))
    background = (background or os.environ.get("INTERVIEW_BACKGROUND_WORK") or "in_process").strip().lower()
    if background not in {"in_process", "external"}:
        raise ValueError("background must be 'in_process' or 'external'")
    path = Path(db_path) if db_path is not None else PROJECT_ROOT / ".local" / "recruiting.db"
    database = Database(path)
    if require_staff_mfa is None:
        require_staff_mfa = staff_mfa_required(public_origin)
    auth = StaffAuth(database, require_mfa=require_staff_mfa)
    workflow = Workflow(database)
    admin = Admin(database)
    # Shown on the public pages. A hosted site without it keeps them private instead of publishing a placeholder.
    contact_email = mailbox(os.environ.get("INTERVIEW_CONTACT_EMAIL", "").strip()) or None
    public_pages = contact_email is not None or not is_hosted(public_origin)
    legal = legal_from_env(is_hosted(public_origin)) if public_pages else None
    intake = JobIntake(database)
    scanner = upload_scanner if upload_scanner is not None else configured_upload_scanner()
    resumes = ResumeIntake(database, scanner)
    screening = ScreeningReview(database)
    candidate_email = CandidateEmail(database)
    mail = email_provider if email_provider is not None else configured_email_provider(path.parent / "outbox")
    trials = Trials(database, mail, public=legal is not None, contact=contact_email,
                    terms_date=legal.date if legal and legal.approved else None)
    teams = Teams(admin, mail)
    assessments = AudioAssessments(database, mail)
    identity = IdentityReviews(database)
    analysis = AssessmentAnalysis(database)
    plans = HiringPlans(database)
    round_work = RoundWork(database, scanner)
    scheduling = Scheduling(database)
    interviewers = Interviewers(database)
    final_review = FinalReview(database)
    invitations = Invitations(database, candidate_email)
    link_codes = LinkVerification(database, mail)
    # Approving a proposal calls the same objects as the manual screens.
    approvals = Approvals(database, SimpleNamespace(
        database=database, screening=screening, email=candidate_email, invitations=invitations, identity=identity, intake=resumes,
        reminder=reminder, job_intake=intake, plans=plans, assessments=assessments, round_work=round_work, analysis=analysis,
        scheduling=scheduling))
    transcriber = assessment_transcriber if assessment_transcriber is not None else configured_transcriber()
    answer_evaluator = assessment_evaluator if assessment_evaluator is not None else configured_answer_evaluator()
    assessment_processing = process_assessments and transcriber is not None and answer_evaluator is not None
    # Failures are keyed by client address. Uvicorn substitutes the forwarded client only for trusted local proxies.
    account_failures = failure_limiter(database, "sign_in_account", FAILED_SIGN_INS_PER_ACCOUNT, LIMIT_WINDOW_SECONDS)
    client_failures = failure_limiter(database, "sign_in_client", FAILED_SIGN_INS_PER_CLIENT, LIMIT_WINDOW_SECONDS)
    link_failures = failure_limiter(database, "invalid_links", INVALID_LINKS_PER_CLIENT, LIMIT_WINDOW_SECONDS)
    trial_attempts = failure_limiter(database, "trial_requests", REQUESTS_PER_CLIENT, DAY)
    webhook_secret = email_webhook_secret if email_webhook_secret is not None else os.environ.get(
        "INTERVIEW_EMAIL_WEBHOOK_SECRET", "",
    )

    async def keep_running(name, step, idle_seconds, busy_seconds=0.1):
        """Every background loop runs here. A pass that fails (a locked or restarting database, say) is logged and tried
        again, because a loop that ends stays ended until the process restarts, and nothing else would show it."""
        failures = 0
        while True:
            try:
                pause = busy_seconds if await run_in_threadpool(step) else idle_seconds
                failures = 0
            except Exception as error:
                pause = min(LOOP_RETRY_SECONDS * 2 ** min(failures, 10), LOOP_RETRY_LIMIT)
                failures += 1
                logging.getLogger(__name__).error("Background loop %s failed; trying again in %s seconds: %s", name, pause, describe(error))
            await asyncio.sleep(pause)

    def process_work(name, worker):
        return keep_running(name, worker.run_once, 0.5, 0)

    @asynccontextmanager
    async def lifespan(_):
        await run_in_threadpool(database.migrate)
        if background == "external":
            yield
            return
        worker_tasks = []
        if generate_profiles:
            worker_tasks.append(asyncio.create_task(process_work("job drafts", DraftWorker(database, configured_generator()))))
        handlers = {}
        if parse_resumes:
            model_reader = configured_resume_reader()
            handlers["parse_resume"] = lambda work: WorkResult(
                "parse_review", resume_profile=parse_document(database, work, model_reader),
            )
        if screen_candidates:
            evaluator = configured_screening_evaluator()
            handlers["screen_candidate"] = lambda work: WorkResult(
                "screening_review", screening_result=run_screening(database, work, evaluator),
            )
            # Its own worker: an agent run takes tens of seconds and must not hold up resume parsing or email.
            worker_tasks.append(asyncio.create_task(process_work("screening agent", Worker(database, {"agent_run": agent_run_handler(database)}))))
        if run_agents:
            worker_tasks.append(asyncio.create_task(process_work("candidate agents", Worker(database, {"agent_task": agent_task_handler(database)}))))
            worker_tasks.append(asyncio.create_task(keep_running("opening agents", OpeningAgentWorker(database).run_once, 2)))
        if dispatch_email and mail is not None:
            handlers["candidate_email"] = lambda work: WorkResult(provider_reference=mail.send(work))
        if handlers:
            worker_tasks.append(asyncio.create_task(process_work("resumes, screening and email", Worker(database, handlers))))
        if assessment_processing:
            worker_tasks.append(asyncio.create_task(process_work("voice answers", AssessmentWorker(database, transcriber, answer_evaluator))))
        if run_agents and any(switch != "off" for switch in agent_switches().values()):
            worker_tasks.append(asyncio.create_task(keep_running("orchestrator", Orchestrator(database).run_once, 2)))
        reporter = configured_reporter(database)
        if reporter is not None:
            worker_tasks.append(asyncio.create_task(keep_running("usage reports", reporter.run_once, 10)))

        # These return nothing, so each waits its full interval between passes.
        def expire_images():
            expire_identity_images(database)

        def forget_requests():
            forget_old_requests(database)

        def release_expired_holds():
            with database.connect(write=True) as connection:
                expire_holds(connection)

        worker_tasks.append(asyncio.create_task(keep_running("identity image expiry", expire_images, 60 * 60)))
        worker_tasks.append(asyncio.create_task(keep_running("trial request expiry", forget_requests, 60 * 60)))
        worker_tasks.append(asyncio.create_task(keep_running("interview hold expiry", release_expired_holds, 60)))
        if getattr(mail, "polling_enabled", False):
            worker_tasks.append(asyncio.create_task(keep_running("email events", lambda: mail.poll(database), 1.0)))
        try:
            yield
        finally:
            for task in worker_tasks:
                task.cancel()
            for task in worker_tasks:
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="Interview Management System", lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))
    app.mount("/assets", StaticFiles(directory=STATIC), name="assets")

    @app.middleware("http")
    async def protect_browser(request, call_next):
        signed_webhook = request.method == "POST" and request.url.path == "/api/email/provider-webhook"
        if (request.method not in {"GET", "HEAD", "OPTIONS"} and not signed_webhook
                and request.headers.get("x-workflow-request") != "1"):
            return JSONResponse({"detail": "Required request header is missing"}, status_code=403)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; media-src 'self' blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        if public_origin and public_origin.startswith("https://"):
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        path = request.url.path
        if path in PRIVATE_PAGES or path.startswith(PRIVATE_PREFIXES):
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        elif "Cache-Control" not in response.headers:
            # Pages and scripts are revalidated on every load, so an upgrade never mixes an old page with new scripts.
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(WorkflowError)
    async def workflow_error(_request, error):
        return JSONResponse({"detail": str(error)}, status_code=error.status, headers=error.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _error):
        return JSONResponse({"detail": "Check the submitted fields"}, status_code=422)

    def current_staff(request: Request):
        return auth.session_staff(request.cookies.get(SESSION_COOKIE))

    Staff = Annotated[dict, Depends(current_staff)]

    def current_owner(request: Request):
        return auth.session_owner(request.cookies.get(SESSION_COOKIE))

    Owner = Annotated[dict, Depends(current_owner)]

    def set_session(response: Response, token: str):
        response.set_cookie(SESSION_COOKIE, token, httponly=True, secure=secure_cookie,
                            samesite="strict", max_age=SESSION_SECONDS)

    def client_address(request: Request):
        return request.client.host if request.client else "unknown"

    def candidate_link(request: Request, action, *args):
        """Run a token-authorized candidate action, throttling clients that keep presenting unknown links."""
        client = client_address(request)
        wait = link_failures.retry_after(client)
        if wait:
            raise too_many_attempts(wait, "Too many invalid assessment links were opened from this network.")
        try:
            return action(*args)
        except InvalidAssessmentLink:
            link_failures.record(client)
            raise
    # Route annotations below evaluate this local dependency alias when routes are defined.

    @app.get("/")
    def home(request: Request):
        """The landing page. Signed-in people go to their workspace; the browser keeps an old bookmark's #opening."""
        try:
            workspace = "/admin" if current_staff(request)["is_owner"] else "/app"
        except WorkflowError:
            workspace = None if public_pages else "/app"
        if workspace:
            return RedirectResponse(workspace, status_code=303, headers={"Cache-Control": "no-store"})
        # Not cached: the same address answers differently once someone signs in.
        return page("landing.html", private=True, contact=contact_email, legal=legal, origin=public_origin)

    @app.get("/home")
    def landing_page():
        """Where the logo on the public pages leads: always the landing page, signed in or not."""
        if not public_pages:
            return RedirectResponse("/app", status_code=303, headers={"Cache-Control": "no-store"})
        return page("landing.html", contact=contact_email, legal=legal, origin=public_origin)

    @app.get("/pricing")
    def pricing_page():
        if not public_pages:
            return RedirectResponse("/app", status_code=303, headers={"Cache-Control": "no-store"})
        return page("pricing.html", contact=contact_email, legal=legal, origin=public_origin)

    def crawl_origin(request: Request):
        return (public_origin or str(request.base_url)).rstrip("/")

    @app.get("/robots.txt")
    def robots_file(request: Request):
        if not public_pages:
            return PlainTextResponse("User-agent: *\nDisallow: /\n")
        lines = []
        # Named so the policy for AI search and answer engines is explicit. Private pages stay closed to all of them.
        for agent in ("*", "GPTBot", "OAI-SearchBot", "ChatGPT-User", "PerplexityBot", "ClaudeBot", "Google-Extended"):
            lines += [f"User-agent: {agent}", "Allow: /", *(f"Disallow: {path}" for path in CRAWL_BLOCKED), ""]
        lines.append(f"Sitemap: {crawl_origin(request)}/sitemap.xml")
        return PlainTextResponse("\n".join(lines) + "\n", headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/sitemap.xml")
    def sitemap_file(request: Request):
        if not public_pages:
            raise WorkflowError(404, "Not found")
        origin = crawl_origin(request)
        paths = ["/", "/pricing", "/trial"] + (["/terms", "/privacy"] if legal is not None else [])
        body = "".join(f"  <url><loc>{origin}{path}</loc></url>\n" for path in paths)
        return Response('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                        + body + "</urlset>\n", media_type="application/xml", headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/llms.txt")
    def llms_file(request: Request):
        if not public_pages:
            raise WorkflowError(404, "Not found")
        origin = crawl_origin(request)
        text = (STATIC / "llms.txt").read_text(encoding="utf-8").replace("{{site_origin}}", origin)
        if legal is None:
            text = "\n".join(line for line in text.splitlines() if "/terms" not in line and "/privacy" not in line) + "\n"
        if contact_email:
            text = text.replace(CONTACT_PLACEHOLDER, contact_email)
        else:
            text = "\n".join(line for line in text.splitlines() if CONTACT_PLACEHOLDER not in line and line != "## Contact") + "\n"
        return PlainTextResponse(text, headers={"Cache-Control": "public, max-age=3600"})

    @app.get("/terms")
    def terms_page():
        return legal_page("terms.html")

    @app.get("/privacy")
    def privacy_page():
        return legal_page("privacy.html")

    def legal_page(name):
        if legal is None:
            raise WorkflowError(404, "This page isn't published yet.")
        return page(name, contact=contact_email, legal=legal, origin=public_origin)

    @app.get("/app")
    def workspace_page():
        return page("index.html")

    @app.get("/admin")
    def admin_page():
        return page("admin.html")

    @app.get("/setup/{token}")
    def setup_page(token: str):
        return page("setup.html", private=True)

    @app.get("/api/setup/{token}")
    def setup_state(token: str, request: Request):
        return candidate_link(request, admin.setup, token)

    @app.post("/api/setup/{token}")
    def setup_account(token: str, body: SetupAccount, request: Request, response: Response):
        session = candidate_link(request, admin.finish_setup, token, body.password, body.code)
        auth.sign_out(request.cookies.get(SESSION_COOKIE))
        set_session(response, session)
        return {"signed_in": True}

    def site_address(request: Request):
        return (public_origin or str(request.base_url)).rstrip("/")

    @app.get("/trial")
    def trial_page():
        if not public_pages:
            return RedirectResponse("/app", status_code=303, headers={"Cache-Control": "no-store"})
        return page("trial.html", contact=contact_email, legal=legal, origin=public_origin)

    @app.get("/trial/{token}")
    def trial_setup_page(token: str):
        return page("setup.html", private=True)

    @app.get("/api/trial")
    def trial_state():
        return {"available": trials.available()}

    @app.post("/api/trial")
    def ask_for_trial(body: TrialRequest, request: Request):
        client = client_address(request)
        wait = trial_attempts.retry_after(client)
        if wait:
            raise WorkflowError(429, "Several trials were asked for from this network today. Try again tomorrow, or contact us.",
                                headers={"Retry-After": str(wait)})
        try:
            result = trials.request(body.name, body.company, body.email, site_address(request))
        except WorkflowError as error:
            if error.status == 502:
                trial_attempts.record(client)
            raise
        trial_attempts.record(client)            # only what reached the email provider counts, so a typing mistake costs nothing
        return result

    @app.get("/api/trial/{token}")
    def trial_setup(token: str, request: Request):
        return candidate_link(request, trials.setup, token)

    @app.post("/api/trial/{token}")
    def finish_trial(token: str, body: SetupAccount, request: Request, response: Response):
        session = candidate_link(request, trials.finish, token, body.password, body.code)
        auth.sign_out(request.cookies.get(SESSION_COOKIE))
        set_session(response, session)
        return {"signed_in": True}

    @app.post("/api/openings/{opening_id}/upgrade-request", status_code=201)
    def ask_for_upgrade(opening_id: str, body: UpgradeRequest, staff: Staff):
        admin.request_upgrade(staff["id"], opening_id, body.offer)
        return {"requested": True}

    @app.post("/api/openings/{opening_id}/upgrade-request/cancel")
    def cancel_upgrade(opening_id: str, staff: Staff):
        admin.cancel_upgrade(staff["id"], opening_id)
        return {"cancelled": True}

    @app.post("/api/openings/{opening_id}/team", status_code=201)
    def invite_teammate(opening_id: str, body: TeamInvite, staff: Staff, request: Request):
        return teams.invite(staff["id"], opening_id, body.name, body.email, body.role, site_address(request))

    @app.post("/api/openings/{opening_id}/team/{staff_id}/invite")
    def invite_teammate_again(opening_id: str, staff_id: str, staff: Staff, request: Request):
        return teams.invite_again(staff["id"], opening_id, staff_id, site_address(request))

    def with_address(result, request: Request):
        """Turn a new setup link's path into the full address the owner can copy."""
        link = result["link"]
        address = site_address(request) + link["path"]
        return result | {"link": {key: value for key, value in link.items() if key != "path"} | {"url": address}}

    @app.get("/api/admin/customers")
    def admin_customers(owner: Owner):
        return admin.customers()

    @app.get("/api/admin/log")
    def admin_log(owner: Owner, customer: str | None = None, before: Annotated[int | None, Query(ge=1)] = None):
        return admin.log(customer, before)

    @app.post("/api/admin/customers", status_code=201)
    def admin_add_customer(body: NewCustomer, owner: Owner, request: Request):
        return with_address(admin.add_customer(owner["id"], body.company, body.name, body.email, body.justification), request)

    @app.post("/api/admin/customers/{customer_id}/people", status_code=201)
    def admin_add_person(customer_id: str, body: NewPerson, owner: Owner, request: Request):
        return with_address(admin.add_person(owner["id"], customer_id, body.name, body.email, body.justification), request)

    @app.post("/api/admin/customers/{customer_id}/rename")
    def admin_rename(customer_id: str, body: CompanyName, owner: Owner):
        return admin.rename(owner["id"], customer_id, body.name, body.justification)

    @app.post("/api/admin/customers/{customer_id}/suspend")
    def admin_suspend(customer_id: str, body: Command, owner: Owner):
        return admin.suspend(owner["id"], customer_id, body.justification)

    @app.post("/api/admin/customers/{customer_id}/restore")
    def admin_restore(customer_id: str, body: Command, owner: Owner):
        return admin.restore(owner["id"], customer_id, body.justification)

    @app.post("/api/admin/people/{staff_id}/sign-in")
    def admin_sign_in(staff_id: str, body: SignInSwitch, owner: Owner):
        return admin.set_sign_in(owner["id"], staff_id, body.enabled, body.justification)

    @app.post("/api/admin/people/{staff_id}/setup-link", status_code=201)
    def admin_setup_link(staff_id: str, body: Command, owner: Owner, request: Request):
        return with_address(admin.new_setup_link(owner["id"], staff_id, body.justification), request)

    @app.post("/api/admin/openings/{opening_id}/offer")
    def admin_offer(opening_id: str, body: OfferChange, owner: Owner):
        return admin.set_offer(owner["id"], opening_id, body.offer, body.base_cents, body.extra_cents, body.justification, body.request_id)

    @app.post("/api/admin/upgrade-requests/{request_id}/decline")
    def admin_decline(request_id: str, body: Command, owner: Owner):
        return admin.decline_upgrade(owner["id"], request_id, body.justification)

    @app.post("/api/admin/openings/{opening_id}/free-candidates")
    def admin_free(opening_id: str, body: FreeCandidates, owner: Owner):
        return admin.add_free(owner["id"], opening_id, body.count, body.justification)

    @app.post("/api/admin/openings/{opening_id}/pause")
    def admin_pause(opening_id: str, body: Command, owner: Owner):
        return admin.pause_opening(owner["id"], opening_id, body.justification)

    @app.post("/api/admin/openings/{opening_id}/resume")
    def admin_resume(opening_id: str, body: Command, owner: Owner):
        return admin.resume_opening(owner["id"], opening_id, body.justification)

    @app.post("/api/admin/openings/{opening_id}/roles")
    def admin_role(opening_id: str, body: TeamRole, owner: Owner):
        return admin.change_role(owner["id"], opening_id, body.staff_id, body.role, body.remove, body.justification)

    @app.get("/assessment/{token}")
    def candidate_assessment_page(token: str):
        return page("candidate.html", private=True, legal=legal)

    def browser(request: Request):
        return request.cookies.get(BROWSER_COOKIE)

    @app.get("/api/assessment/{token}")
    def candidate_assessment(token: str, request: Request):
        return candidate_link(request, assessments.candidate_state, token, browser(request))

    @app.post("/api/assessment/{token}/code")
    def candidate_send_code(token: str, request: Request):
        return candidate_link(request, assessments.send_code, token)

    @app.post("/api/assessment/{token}/verify")
    def candidate_verify_code(token: str, body: VerificationCode, request: Request, response: Response):
        verified = candidate_link(request, assessments.verify_code, token, body.code)
        # The cookie only travels with this link's own requests, so a forwarded link needs its own code.
        response.set_cookie(BROWSER_COOKIE, verified, max_age=BROWSER_SECONDS, path="/api/assessment/" + quote(token, safe=""),
                            httponly=True, secure=secure_cookie, samesite="strict")
        return assessments.candidate_state(token, verified)

    @app.post("/api/assessment/{token}/consent")
    def candidate_consent(token: str, body: RecordingConsent, request: Request):
        return candidate_link(request, assessments.consent, token, body.accepted, browser(request), body.photos)

    @app.post("/api/assessment/{token}/questions/{question_index}/start")
    def candidate_start_question(token: str, question_index: int, request: Request):
        return candidate_link(request, assessments.start_question, token, question_index, browser(request))

    @app.put("/api/assessment/{token}/captures/{kind}")
    async def candidate_capture(token: str, kind: str, request: Request, question: int | None = None,
                                x_attempt_id: Annotated[str | None, Header(max_length=64)] = None):
        image = bytearray()
        async for chunk in request.stream():
            if len(image) + len(chunk) > MAX_IMAGE_BYTES:
                raise WorkflowError(413, "Photos can be at most 500 KB.")
            image.extend(chunk)
        return await run_in_threadpool(candidate_link, request, assessments.save_capture, token, kind, question, bytes(image), browser(request), x_attempt_id)

    @app.put("/api/assessment/{token}/answers/{question_index}")
    async def save_audio_answer(token: str, question_index: int, request: Request, x_audio_duration_ms: Annotated[int, Header()],
                                x_tab_switches: Annotated[int, Header()] = 0,
                                x_attempt_id: Annotated[str | None, Header(max_length=64)] = None):
        await run_in_threadpool(candidate_link, request, assessments.authorize_answer, token, question_index, browser(request), x_attempt_id)
        audio = bytearray()
        async for chunk in request.stream():
            if len(audio) + len(chunk) > MAX_AUDIO_BYTES:
                raise WorkflowError(413, "Audio recording exceeds the 20 MiB limit.")
            audio.extend(chunk)
        mime_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        return await run_in_threadpool(assessments.save_answer, token, question_index, mime_type, x_audio_duration_ms, bytes(audio),
                                       browser(request), x_tab_switches, x_attempt_id)

    @app.put("/api/assessment/{token}/answers/{question_index}/text")
    def save_written_answer(token: str, question_index: int, request: Request, body: WrittenResponse):
        return candidate_link(request, assessments.save_text, token, question_index, body.response, browser(request))

    @app.get("/api/assessment/{token}/answers/{question_index}/audio")
    def candidate_answer_audio(token: str, question_index: int, request: Request):
        audio, mime_type = candidate_link(request, assessments.candidate_audio, token, question_index, browser(request))
        return Response(audio, media_type=mime_type)

    @app.post("/api/assessment/{token}/submit")
    def submit_assessment(token: str, request: Request):
        return candidate_link(request, assessments.submit, token, browser(request))

    @app.get("/book/{token}")
    def candidate_booking_page(token: str):
        return page("book.html", private=True, legal=legal)

    @app.get("/api/book/{token}")
    def candidate_booking(token: str, request: Request):
        return candidate_link(request, scheduling.candidate_state, token, browser(request))

    @app.post("/api/book/{token}")
    def candidate_booking_choice(token: str, body: SlotChoice, request: Request):
        return candidate_link(request, scheduling.candidate_book, token, body.slot_id, browser(request))

    @app.get("/api/book/{token}/calendar")
    def candidate_booking_calendar(token: str, request: Request):
        return Response(candidate_link(request, scheduling.candidate_calendar, token, browser(request)), media_type="text/calendar",
                        headers={"Content-Disposition": "attachment; filename=interview.ics"})

    @app.get("/round/{token}")
    def candidate_round_page(token: str):
        return page("round.html", private=True, legal=legal)

    @app.get("/api/round/{token}")
    def candidate_round(token: str, request: Request):
        return candidate_link(request, round_work.candidate_state, token, browser(request))

    def verify_private_link(purpose, url_path, service, token, body, request, response):
        verified = candidate_link(request, link_codes.verify, purpose, service._access, token, body.code)
        response.set_cookie(BROWSER_COOKIE, verified, max_age=BROWSER_SECONDS, path=f"/api/{url_path}/" + quote(token, safe=""),
                            httponly=True, secure=secure_cookie, samesite="strict")
        return service.candidate_state(token, verified)

    @app.post("/api/round/{token}/code")
    def round_code(token: str, request: Request):
        return candidate_link(request, link_codes.send, "round", round_work._access, token)

    @app.post("/api/round/{token}/verify")
    def round_verify(token: str, body: VerificationCode, request: Request, response: Response):
        return verify_private_link("round", "round", round_work, token, body, request, response)

    @app.post("/api/book/{token}/code")
    def booking_code(token: str, request: Request):
        return candidate_link(request, link_codes.send, "booking", scheduling._access, token)

    @app.post("/api/book/{token}/verify")
    def booking_verify(token: str, body: VerificationCode, request: Request, response: Response):
        return verify_private_link("booking", "book", scheduling, token, body, request, response)

    @app.post("/api/book/{token}/cancel")
    def booking_cancel(token: str, request: Request):
        return candidate_link(request, scheduling.cancel_booking, token, browser(request))

    @app.get("/status/{token}")
    def status_page(token: str):
        return page("status.html", private=True, legal=legal)

    @app.get("/api/status/{token}")
    def candidate_status(token: str, request: Request):
        return candidate_link(request, final_review.candidate_state, token, browser(request))

    @app.post("/api/status/{token}/code")
    def status_code(token: str, request: Request):
        return candidate_link(request, link_codes.send, "status", final_review._access, token)

    @app.post("/api/status/{token}/verify")
    def status_verify(token: str, body: VerificationCode, request: Request, response: Response):
        return verify_private_link("status", "status", final_review, token, body, request, response)

    @app.post("/api/status/{token}/withdraw")
    def status_withdraw(token: str, body: Command, request: Request):
        return candidate_link(request, final_review.candidate_withdraw, token, body.justification, browser(request))

    @app.post("/api/status/{token}/followups/{followup_id}/submit")
    def status_followup(token: str, followup_id: str, body: WrittenResponse, request: Request):
        return candidate_link(request, final_review.submit_followup, token, followup_id, body.response, browser(request))

    @app.post("/api/round/{token}/start")
    def candidate_round_start(token: str, request: Request):
        return candidate_link(request, round_work.start, token, browser(request))

    @app.put("/api/round/{token}/answers")
    def candidate_round_answers(token: str, body: RoundAnswers, request: Request):
        return candidate_link(request, round_work.save_answers, token, body.answers, browser(request))

    @app.put("/api/round/{token}/upload")
    async def candidate_round_upload(token: str, request: Request, x_filename: Annotated[str, Header(max_length=200)] = "submission.pdf"):
        await run_in_threadpool(candidate_link, request, round_work.authorize_upload, token, browser(request))
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > MAX_UPLOAD_BYTES:
                raise WorkflowError(413, "Files can be up to 10 MB.")
            data.extend(chunk)
        return await run_in_threadpool(round_work.save_upload, token, unquote(x_filename), bytes(data), browser(request))

    @app.post("/api/round/{token}/submit")
    def candidate_round_submit(token: str, request: Request):
        return candidate_link(request, round_work.submit, token, browser(request))

    @app.post("/api/session")
    def sign_in(credentials: Credentials, response: Response, request: Request):
        client = client_address(request)
        account = (client, credentials.username.casefold())
        wait = max(account_failures.retry_after(account), client_failures.retry_after(client))
        if wait:
            # Checked before the password so a blocked client gets no signal about whether a guess was right.
            raise too_many_attempts(wait, "Too many failed sign-in attempts.")
        try:
            token = auth.sign_in(credentials.username, credentials.password, credentials.code or None)
        except WorkflowError as error:
            if error.status == 401:
                account_failures.record(account)
                client_failures.record(client)
            raise
        account_failures.clear(account)
        auth.sign_out(request.cookies.get(SESSION_COOKIE))
        set_session(response, token)
        return {"username": credentials.username} | {"is_owner": auth.session_staff(token)["is_owner"]}

    @app.get("/api/session")
    def session(staff: Staff):
        return staff

    @app.delete("/api/session")
    def sign_out(request: Request, response: Response):
        auth.sign_out(request.cookies.get(SESSION_COOKIE))
        response.delete_cookie(SESSION_COOKIE, secure=secure_cookie, httponly=True, samesite="strict")
        return {"signed_out": True}

    @app.get("/api/openings")
    def openings(staff: Staff):
        return workflow.list_openings(staff["id"])

    @app.post("/api/openings", status_code=201)
    def new_opening(body: OpeningCommand, staff: Staff):
        return workflow.create_opening(staff["id"], body.title, body.justification)

    @app.get("/api/openings/{opening_id}")
    def opening(opening_id: str, staff: Staff):
        return workflow.opening(staff["id"], opening_id)

    @app.post("/api/openings/{opening_id}/candidate-access")
    def candidate_access_settings(opening_id: str, body: CandidateAccessSettings, staff: Staff):
        with database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, staff["id"], "recruiter")
            check_opening_state(opening, {"draft", "active", "paused"})
            address = mailbox(body.support_email) if body.support_email else None
            if body.support_email and not address:
                raise WorkflowError(422, "Enter a valid recruiting contact email.")
            mode = "email_code" if body.require_code else opening["candidate_access_mode"]
            connection.execute("UPDATE openings SET support_email=?, candidate_access_mode=? WHERE id=?", (address, mode, opening_id))
            audit(connection, opening_id, staff["id"], "opening.candidate_access", body.justification,
                  {"support_email": opening["support_email"], "mode": opening["candidate_access_mode"]}, {"support_email": address, "mode": mode})
        return {"support_email": address, "candidate_access_mode": mode}

    @app.get("/api/openings/{opening_id}/applications/{application_id}/final-review")
    def final_review_state(opening_id: str, application_id: str, staff: Staff):
        return final_review.state(staff["id"], opening_id, application_id)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/final-review/decision")
    def final_decision(opening_id: str, application_id: str, body: FinalDecision, staff: Staff):
        return final_review.decide(staff["id"], opening_id, application_id, body.outcome, body.justification,
                                   body.snapshot, body.prior_id, body.review_at, body.instructions)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/followups/{followup_id}/review")
    def review_followup(opening_id: str, application_id: str, followup_id: str, body: FollowupReview, staff: Staff):
        return final_review.review_followup(staff["id"], opening_id, application_id, followup_id, body.score, body.justification)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/status-link")
    def status_link(opening_id: str, application_id: str, body: Command, staff: Staff, request: Request):
        return final_review.issue_status_link(staff["id"], opening_id, application_id,
                                              public_origin or str(request.base_url), body.justification)

    @app.get("/api/openings/{opening_id}/closure")
    def opening_closure(opening_id: str, staff: Staff):
        return final_review.closure(staff["id"], opening_id)

    @app.post("/api/openings/{opening_id}/closure")
    def close_opening(opening_id: str, body: Command, staff: Staff):
        return final_review.closure(staff["id"], opening_id, True, body.justification)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/reminder")
    def candidate_reminder(opening_id: str, application_id: str, body: Reminder, staff: Staff):
        return reminder(database, staff["id"], opening_id, application_id, body.kind, body.session_id, body.justification)

    @app.get("/api/interviews")
    def assigned_interviews(staff: Staff):
        return interviewers.assigned(staff["id"])

    @app.post("/api/interviews/blocks", status_code=201)
    def block_time(body: BlockedTime, staff: Staff):
        return interviewers.block(staff["id"], body.starts_at, body.ends_at)

    @app.delete("/api/interviews/blocks/{block_id}")
    def unblock_time(block_id: str, staff: Staff):
        interviewers.unblock(staff["id"], block_id)
        return {"ok": True}

    @app.post("/api/openings/{opening_id}/rounds/{round_id}/panel")
    def assign_panel(opening_id: str, round_id: str, body: PanelAssignment, staff: Staff):
        return interviewers.assign(staff["id"], opening_id, round_id, body.username, body.email,
                                   body.buffer_minutes, body.justification, body.remove)

    @app.post("/api/openings/{opening_id}/rounds/{round_id}/slots/{slot_id}/external-check")
    def coordinator_check(opening_id: str, round_id: str, slot_id: str, body: Command, staff: Staff):
        interviewers.external_check(staff["id"], opening_id, round_id, slot_id, body.justification)
        return {"ok": True}

    @app.post("/api/interviews/{round_id}/slots/{slot_id}/confirm")
    def confirm_slot(round_id: str, slot_id: str, body: Command, staff: Staff):
        interviewers.confirm_slot(staff["id"], round_id, slot_id, body.justification)
        return {"ok": True}

    @app.post("/api/interviews/{round_id}/bookings/{booking_id}/confirm")
    def confirm_booking(round_id: str, booking_id: str, body: BookingConfirmation, staff: Staff):
        return scheduling.confirm_booking(staff["id"], round_id, booking_id, body.revision, body.justification)

    @app.get("/api/interviews/{round_id}/applications/{application_id}/briefing")
    def interview_briefing(round_id: str, application_id: str, staff: Staff):
        return interviewers.briefing(staff["id"], round_id, application_id)

    @app.post("/api/interviews/{round_id}/applications/{application_id}/feedback")
    def interview_feedback(round_id: str, application_id: str, body: InterviewFeedback, staff: Staff):
        return interviewers.feedback(staff["id"], round_id, application_id, body.notes, body.scorecard, body.expected_revision)

    @app.get("/api/interviews/{round_id}/applications/{application_id}/identity/{capture_id}")
    def interviewer_image(round_id: str, application_id: str, capture_id: str, staff: Staff):
        image, mime = interviewers.image(staff["id"], round_id, application_id, capture_id)
        return Response(image, media_type=mime, headers={"Cache-Control": "no-store"})

    @app.post("/api/interviews/{round_id}/applications/{application_id}/identity/confirm")
    def interviewer_identity(round_id: str, application_id: str, body: Command, staff: Staff):
        return interviewers.confirm_identity(staff["id"], round_id, application_id, body.justification)

    @app.get("/api/openings/{opening_id}/plan")
    def hiring_plan(opening_id: str, staff: Staff):
        return plans.state(staff["id"], opening_id)

    @app.post("/api/openings/{opening_id}/plan/drafts", status_code=201)
    def hiring_plan_draft(opening_id: str, body: PlanDraft, staff: Staff):
        return plans.draft(staff["id"], opening_id, body.template, body.rounds, body.justification)

    @app.post("/api/openings/{opening_id}/plan/{plan_id}/approve")
    def hiring_plan_approve(opening_id: str, plan_id: str, body: Command, staff: Staff):
        return plans.approve(staff["id"], opening_id, plan_id, body.justification)

    @app.post("/api/openings/{opening_id}/rounds/{round_id}/details")
    def round_details(opening_id: str, round_id: str, body: RoundDetails, staff: Staff):
        return plans.change_round_details(staff["id"], opening_id, round_id, body.name, body.interviewer, body.justification)

    @app.post("/api/openings/{opening_id}/rounds/{round_id}/slots", status_code=201)
    def add_slot(opening_id: str, round_id: str, body: InterviewSlot, staff: Staff):
        scheduling.add_slot(staff["id"], opening_id, round_id, body.starts_at, body.minutes, body.location, body.justification)
        return round_work.state(staff["id"], opening_id, round_id)

    @app.post("/api/openings/{opening_id}/rounds/{round_id}/slots/{slot_id}/cancel")
    def cancel_slot(opening_id: str, round_id: str, slot_id: str, body: Command, staff: Staff):
        scheduling.cancel_slot(staff["id"], opening_id, round_id, slot_id, body.justification)
        return round_work.state(staff["id"], opening_id, round_id)

    @app.get("/api/openings/{opening_id}/rounds/{round_id}/slots/{slot_id}/calendar")
    def slot_calendar(opening_id: str, round_id: str, slot_id: str, staff: Staff):
        return Response(scheduling.staff_calendar(staff["id"], opening_id, round_id, slot_id), media_type="text/calendar",
                        headers={"Content-Disposition": "attachment; filename=interview.ics"})

    @app.post("/api/openings/{opening_id}/applications/{application_id}/rounds/{round_id}/booking-link", status_code=201)
    def booking_link(opening_id: str, application_id: str, round_id: str, body: AssessmentLink, staff: Staff):
        return scheduling.issue_link(staff["id"], opening_id, application_id, round_id, body.replace, body.justification)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/rounds/{round_id}/booking")
    def staff_booking(opening_id: str, application_id: str, round_id: str, body: StaffBooking, staff: Staff):
        scheduling.book_for_candidate(staff["id"], opening_id, application_id, round_id, body.slot_id, body.justification)
        return round_work.state(staff["id"], opening_id, round_id)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/rounds/{round_id}/booking/revoke")
    def revoke_booking(opening_id: str, application_id: str, round_id: str, body: Command, staff: Staff):
        scheduling.revoke_booking(staff["id"], opening_id, application_id, round_id, body.justification)
        return round_work.state(staff["id"], opening_id, round_id)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/rounds/{round_id}/invitation", status_code=201)
    def round_invitation(opening_id: str, application_id: str, round_id: str, body: Command, staff: Staff, request: Request):
        return invitations.draft(staff["id"], opening_id, application_id, round_id,
                                 public_origin or str(request.base_url), body.justification)

    @app.post("/api/openings/{opening_id}/plan/weights")
    def plan_weights(opening_id: str, body: PlanWeights, staff: Staff):
        return plans.change_weights(staff["id"], opening_id, body.weights, body.justification, body.expected_weights)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/rounds/{round_id}/decision")
    def round_decision(opening_id: str, application_id: str, round_id: str, body: RoundDecision, staff: Staff):
        return plans.decide(staff["id"], opening_id, application_id, round_id, body.outcome, body.justification, body.scorecard)

    @app.get("/api/openings/{opening_id}/rounds/{round_id}/work")
    def round_work_state(opening_id: str, round_id: str, staff: Staff):
        return round_work.state(staff["id"], opening_id, round_id)

    @app.post("/api/openings/{opening_id}/rounds/{round_id}/content/drafts", status_code=201)
    def round_content_draft(opening_id: str, round_id: str, body: RoundContentDraft, staff: Staff):
        return round_work.save_draft(staff["id"], opening_id, round_id, body.content, body.expected_id, body.justification)

    @app.post("/api/openings/{opening_id}/rounds/{round_id}/content/{content_id}/publish")
    def round_content_publish(opening_id: str, round_id: str, content_id: str, body: Command, staff: Staff):
        return round_work.publish(staff["id"], opening_id, round_id, content_id, body.justification)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/rounds/{round_id}/link", status_code=201)
    def round_link(opening_id: str, application_id: str, round_id: str, body: AssessmentLink, staff: Staff):
        return round_work.issue_link(staff["id"], opening_id, application_id, round_id, body.replace, body.justification)

    @app.post("/api/openings/{opening_id}/round-sessions/{session_id}/marks")
    def round_marks(opening_id: str, session_id: str, body: RoundMarks, staff: Staff):
        return round_work.review(staff["id"], opening_id, session_id, body.marks, body.score, body.justification, body.expected_reviewed_at)

    @app.post("/api/openings/{opening_id}/round-sessions/{session_id}/recover")
    def recover_round(opening_id: str, session_id: str, body: RoundRecovery, staff: Staff):
        return round_work.recover(staff["id"], opening_id, session_id, body.extra_seconds, body.justification)

    @app.post("/api/openings/{opening_id}/assessment/sessions/{session_id}/recover")
    def recover_assessment(opening_id: str, session_id: str, body: AssessmentRecovery, staff: Staff):
        return assessments.recover(staff["id"], opening_id, session_id, body.question_index, body.extra_seconds, body.extra_attempts, body.justification)

    @app.post("/api/openings/{opening_id}/assessment/sessions/{session_id}/accommodation")
    def accommodate_assessment(opening_id: str, session_id: str, body: Command, staff: Staff):
        return assessments.accommodation(staff["id"], opening_id, session_id, body.justification)

    @app.get("/api/openings/{opening_id}/round-sessions/{session_id}/upload")
    def round_upload(opening_id: str, session_id: str, staff: Staff):
        data, name = round_work.staff_upload(staff["id"], opening_id, session_id)
        return Response(data, media_type="application/pdf",
                        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(name)})

    @app.get("/api/openings/{opening_id}/assessment")
    def assessment_state(opening_id: str, staff: Staff, round: str | None = None):
        return assessments.state(staff["id"], opening_id, round)

    @app.get("/api/openings/{opening_id}/assessment/evaluation")
    def assessment_comparison(opening_id: str, staff: Staff, round: str | None = None):
        return analysis.comparison(staff["id"], opening_id, round) | {"processing_enabled": assessment_processing,
            "transcription_model": transcriber.transcriber_id if transcriber else None,
            "evaluation_model": answer_evaluator.model_id if answer_evaluator and hasattr(answer_evaluator, "model_id") else None}

    @app.post("/api/openings/{opening_id}/assessment/sessions/{session_id}/answers/{question_index}/retry")
    def retry_answer_analysis(opening_id: str, session_id: str, question_index: int, body: Command, staff: Staff):
        return analysis.retry(staff["id"], opening_id, session_id, question_index, body.justification)

    @app.post("/api/openings/{opening_id}/assessment/sessions/{session_id}/answers/{question_index}/review")
    def review_answer_score(opening_id: str, session_id: str, question_index: int, body: AssessmentScoreReview, staff: Staff):
        return analysis.review(staff["id"], opening_id, session_id, question_index, body.score, body.justification, body.expected_reviewed_at)

    @app.post("/api/openings/{opening_id}/assessment/finalists/approve")
    def approve_finalists(opening_id: str, body: FinalistApproval, staff: Staff):
        return analysis.approve(staff["id"], opening_id, body.snapshot, body.session_ids, body.justification, body.round_id)

    @app.post("/api/openings/{opening_id}/assessment/drafts", status_code=201)
    def assessment_draft(opening_id: str, body: AssessmentDraft, staff: Staff):
        return assessments.save_draft(staff["id"], opening_id, body.questions, body.expected_version_id, body.justification,
                                      body.settings, body.round_id)

    @app.post("/api/openings/{opening_id}/assessment/versions/{version_id}/publish")
    def assessment_publish(opening_id: str, version_id: str, body: Command, staff: Staff):
        return assessments.publish(staff["id"], opening_id, version_id, body.justification)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/assessment/link", status_code=201)
    def issue_assessment_link(opening_id: str, application_id: str, body: AssessmentLink, staff: Staff):
        return assessments.issue_link(staff["id"], opening_id, application_id, body.replace, body.justification, body.identity_mode)

    @app.get("/api/openings/{opening_id}/assessment/code-email")
    def code_email(opening_id: str, staff: Staff):
        return identity.code_email(staff["id"], opening_id)

    @app.post("/api/openings/{opening_id}/assessment/code-email/approve")
    def approve_code_email(opening_id: str, body: Command, staff: Staff):
        return identity.approve_code_email(staff["id"], opening_id, body.justification)

    @app.get("/api/openings/{opening_id}/identity/captures/{capture_id}")
    def identity_image(opening_id: str, capture_id: str, staff: Staff):
        image, mime_type = identity.image(staff["id"], opening_id, capture_id)
        return Response(image, media_type=mime_type, headers={"Cache-Control": "no-store"})

    @app.post("/api/openings/{opening_id}/assessment/sessions/{session_id}/identity-review")
    def identity_review(opening_id: str, session_id: str, body: IdentityReview, staff: Staff):
        return identity.review(staff["id"], opening_id, session_id, body.outcome, body.reason)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/identity/confirm")
    def confirm_identity(opening_id: str, application_id: str, body: InterviewIdentity, staff: Staff):
        return identity.confirm_at_interview(staff["id"], opening_id, application_id, body.round_id, body.justification)

    @app.get("/api/openings/{opening_id}/assessment/sessions/{session_id}/answers/{question_index}/audio")
    def staff_answer_audio(opening_id: str, session_id: str, question_index: int, staff: Staff):
        audio, mime_type = assessments.staff_audio(staff["id"], opening_id, session_id, question_index)
        return Response(audio, media_type=mime_type)

    @app.get("/api/approvals")
    def approval_inbox(staff: Staff, opening: str | None = None):
        items = approvals.inbox(staff["id"], opening)
        return {"enabled": bool(items) or "propose" in agent_switches().values(), "items": items}

    @app.post("/api/approvals/bulk")
    def approve_proposals(body: BulkApproval, staff: Staff, request: Request):
        return {"results": approvals.approve_many(staff["id"], body.proposal_ids, reason=body.justification,
                                                  evidence_reviewed=body.evidence_reviewed, base_url=public_origin or str(request.base_url))}

    @app.post("/api/approvals/{proposal_id}/approve")
    def approve_proposal(proposal_id: str, body: ProposalApproval, staff: Staff, request: Request):
        return approvals.approve(staff["id"], proposal_id, changes=body.changes, reason=body.justification,
                                 base_url=public_origin or str(request.base_url))

    @app.post("/api/approvals/{proposal_id}/reject")
    def reject_proposal(proposal_id: str, body: Command, staff: Staff):
        return approvals.reject(staff["id"], proposal_id, body.justification)

    @app.get("/api/openings/{opening_id}/operations")
    def operations(opening_id: str, staff: Staff):
        return opening_operations(database, opening_id, staff["id"])

    @app.post("/api/openings/{opening_id}/actions/{action}")
    def opening_action(opening_id: str, action: Literal["pause", "resume", "terminate"],
                       body: VersionedCommand, staff: Staff):
        return workflow.change_opening(staff["id"], opening_id, action, body.version, body.justification)

    @app.post("/api/openings/{opening_id}/criteria", status_code=201)
    def new_criteria(opening_id: str, body: CriteriaCommand, staff: Staff):
        return intake.create(staff["id"], opening_id, body.intake, body.profile, body.generate, body.justification)

    @app.get("/api/openings/{opening_id}/criteria")
    def criteria_versions(opening_id: str, staff: Staff):
        return intake.list(staff["id"], opening_id)

    @app.put("/api/openings/{opening_id}/criteria/{criteria_id}")
    def update_criteria(opening_id: str, criteria_id: str, body: DraftChange, staff: Staff):
        return intake.edit(staff["id"], opening_id, criteria_id, body.profile, body.edit_version, body.justification)

    @app.post("/api/openings/{opening_id}/criteria/{criteria_id}/approve")
    def approve_criteria(opening_id: str, criteria_id: str, body: CriteriaApproval, staff: Staff):
        intake.approve(staff["id"], opening_id, criteria_id, body.version, body.edit_version, body.justification)
        return workflow.opening(staff["id"], opening_id)

    @app.get("/api/openings/{opening_id}/applications")
    def applications(opening_id: str, staff: Staff):
        return workflow.list_applications(staff["id"], opening_id)

    @app.post("/api/openings/{opening_id}/applications", status_code=201)
    def new_application(opening_id: str, body: ApplicationCommand, staff: Staff):
        return workflow.add_application(staff["id"], opening_id, body.name, body.email or None, body.justification)

    @app.get("/api/openings/{opening_id}/applications/{application_id}")
    def application(opening_id: str, application_id: str, staff: Staff):
        return workflow.application(staff["id"], opening_id, application_id)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/screening", status_code=202)
    def queue_screening(opening_id: str, application_id: str, body: ScreeningCommand, staff: Staff):
        return workflow.queue_screening(staff["id"], opening_id, application_id, body.criteria_id, body.version,
                                        body.justification)

    @app.get("/api/openings/{opening_id}/screening")
    def screening_queue(opening_id: str, staff: Staff):
        return screening.queue(staff["id"], opening_id)

    @app.get("/api/openings/{opening_id}/applications/{application_id}/screening")
    def screening_detail(opening_id: str, application_id: str, staff: Staff):
        return screening.detail(staff["id"], opening_id, application_id)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/screening/decision", status_code=201)
    def review_screening(opening_id: str, application_id: str, body: ScreeningDecision, staff: Staff):
        return screening.decide(staff["id"], opening_id, application_id, body.result_id, body.version,
                                body.action, body.disposition, body.justification)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/screening/reopen")
    def reopen_screening(opening_id: str, application_id: str, body: VersionedCommand, staff: Staff):
        screening.reopen(staff["id"], opening_id, application_id, body.version, body.justification)
        return workflow.application(staff["id"], opening_id, application_id)

    @app.get("/api/openings/{opening_id}/applications/{application_id}/email")
    def email_details(opening_id: str, application_id: str, staff: Staff):
        return candidate_email.details(staff["id"], opening_id, application_id) | {"dispatch_configured": mail is not None}

    @app.post("/api/openings/{opening_id}/applications/{application_id}/email/messages", status_code=201)
    def email_draft(opening_id: str, application_id: str, body: CandidateEmailDraft, staff: Staff):
        return candidate_email.draft(staff["id"], opening_id, application_id, body.justification, reply_id=body.reply_id)

    @app.put("/api/openings/{opening_id}/applications/{application_id}/email/messages/{message_id}")
    def email_edit(opening_id: str, application_id: str, message_id: str, body: CandidateEmailEdit, staff: Staff):
        return candidate_email.edit(staff["id"], opening_id, application_id, message_id, body.version_id,
                                    body.recipient, body.subject, body.body, body.justification)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/email/messages/{message_id}/approve",
              status_code=202)
    def email_approve(opening_id: str, application_id: str, message_id: str, body: CandidateEmailApproval, staff: Staff):
        return candidate_email.approve(staff["id"], opening_id, application_id, message_id, body.version_id,
                                       body.justification)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/email/replies/{reply_id}/handle")
    def email_handle_reply(opening_id: str, application_id: str, reply_id: str, body: Command, staff: Staff):
        candidate_email.handle_reply(staff["id"], opening_id, application_id, reply_id, body.justification)
        return {"handled": True}

    @app.get("/api/openings/{opening_id}/email/unmatched")
    def unmatched_email(opening_id: str, staff: Staff):
        return candidate_email.unmatched(staff["id"], opening_id)

    @app.post("/api/openings/{opening_id}/email/unmatched/{reply_id}/route")
    def route_unmatched_email(opening_id: str, reply_id: str, body: CandidateReplyRoute, staff: Staff):
        candidate_email.route(staff["id"], opening_id, reply_id, body.application_id, body.justification)
        return {"routed": True}

    @app.post("/api/email/provider-webhook")
    async def email_webhook(request: Request):
        contents = bytearray()
        async for chunk in request.stream():
            if len(contents) + len(chunk) > MAX_WEBHOOK_BYTES:
                raise WorkflowError(413, "Email webhook exceeds the payload limit.")
            contents.extend(chunk)
        payload = bytes(contents)
        signed_id = verify_webhook(webhook_secret, request.headers, payload)
        try:
            event = json.loads(payload)
        except (ValueError, UnicodeError) as error:
            raise WorkflowError(400, "Invalid email event payload.") from error
        recorded = await run_in_threadpool(accept_webhook, database, mail, signed_id, event)
        return {"recorded": recorded}

    @app.get("/api/openings/{opening_id}/resume-batches")
    def resume_batches(opening_id: str, staff: Staff):
        return resumes.batches(staff["id"], opening_id)

    @app.get("/api/openings/{opening_id}/resume-batches/{batch_id}")
    def resume_batch(opening_id: str, batch_id: str, staff: Staff):
        return resumes.batch(staff["id"], opening_id, batch_id)

    @app.post("/api/openings/{opening_id}/resume-batches", status_code=202)
    async def upload_batch(opening_id: str, request: Request, staff: Staff,
                           x_upload_id: Annotated[str | None, Header(max_length=100)] = None):
        await run_in_threadpool(resumes.authorize_upload, staff["id"], opening_id)
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            raise WorkflowError(415, "Upload resumes as multipart form data.")

        async def bounded_stream():
            received = 0
            async for chunk in request.stream():
                received += len(chunk)
                if received > MAX_BATCH_BYTES + 512 * 1024:
                    raise MultiPartException("This batch exceeds the 45 MiB upload limit.")
                yield chunk

        try:
            form = await MultiPartParser(request.headers, bounded_stream(), max_files=MAX_BATCH_FILES,
                                         max_fields=1, max_part_size=12_000).parse()
        except MultiPartException as error:
            raise WorkflowError(400, str(error)) from error
        try:
            justification = form.get("justification")
            files = form.getlist("files")
            if not isinstance(justification, str) or not 1 <= len(justification.strip()) <= 2000:
                raise WorkflowError(422, "Enter a reason for uploading this batch.")
            if not files or not all(isinstance(item, UploadFile) for item in files):
                raise WorkflowError(422, "Choose at least one resume file.")
            if sum(item.size or 0 for item in files) > MAX_BATCH_BYTES:
                raise WorkflowError(413, "This batch exceeds the 45 MiB upload limit.")
            incoming = []
            for item in files:
                if (item.size or 0) > MAX_FILE_BYTES:
                    incoming.append(IncomingResume(item.filename or "resume", b"", "This file exceeds the 10 MiB limit."))
                else:
                    incoming.append(IncomingResume(item.filename or "resume", await item.read(MAX_FILE_BYTES + 1)))
            return await run_in_threadpool(resumes.upload, staff["id"], opening_id, incoming, x_upload_id,
                                           justification.strip())
        finally:
            await form.close()

    @app.put("/api/openings/{opening_id}/applications/{application_id}/resume", status_code=201)
    async def attach_resume(opening_id: str, application_id: str, request: Request, staff: Staff,
                            x_resume_filename: Annotated[str, Header(max_length=3000)],
                            x_application_version: Annotated[int, Header()],
                            x_change_reason: Annotated[str, Header(max_length=12000)]):
        filename = unquote(x_resume_filename).strip()
        justification = unquote(x_change_reason).strip()
        if not 1 <= len(filename) <= 200 or not 1 <= len(justification) <= 2000:
            raise WorkflowError(422, "A filename and change reason are required within the field limits")
        existing = await run_in_threadpool(workflow.application, staff["id"], opening_id, application_id)
        # Complete the authorizing mutation inside a write transaction after streaming the bounded request.
        if existing["version"] != x_application_version:
            raise WorkflowError(409, "This record changed. Refresh and try again.")
        contents = bytearray()
        async for chunk in request.stream():
            if len(contents) + len(chunk) > MAX_FILE_BYTES:
                raise WorkflowError(413, "Resume exceeds the 10 MiB limit")
            contents.extend(chunk)
        if not contents:
            raise WorkflowError(400, "A document is required")
        safe_filename = filename_only(filename)
        error = validate_upload(safe_filename, contents) or await run_in_threadpool(file_problem, scanner, contents)
        if error:
            raise WorkflowError(422, error)
        return await run_in_threadpool(workflow.attach_resume, staff["id"], opening_id, application_id,
                                       safe_filename, bytes(contents), x_application_version, justification)

    @app.get("/api/openings/{opening_id}/applications/{application_id}/documents/{document_id}")
    def download(opening_id: str, application_id: str, document_id: str, staff: Staff):
        document = workflow.resume(staff["id"], opening_id, application_id, document_id)
        return Response(document["contents"], media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(document["filename"], safe=""),
            "Cache-Control": "no-store",
        })

    @app.get("/api/openings/{opening_id}/applications/{application_id}/resume-profile")
    def resume_profile(opening_id: str, application_id: str, staff: Staff, revision: int | None = None):
        return resumes.profile(staff["id"], opening_id, application_id, revision)

    @app.put("/api/openings/{opening_id}/applications/{application_id}/resume-profile")
    def review_profile(opening_id: str, application_id: str, body: ProfileReview, staff: Staff):
        return resumes.update_profile(staff["id"], opening_id, application_id, body.version, body.revision,
                                      body.values, body.justification, verify=body.verify,
                                      acknowledge_unknowns=body.acknowledge_unknowns)

    @app.post("/api/openings/{opening_id}/applications/{application_id}/duplicates/{flag_id}")
    def resolve_duplicate(opening_id: str, application_id: str, flag_id: str, body: DuplicateReview, staff: Staff):
        return resumes.resolve_duplicate(staff["id"], opening_id, application_id, flag_id, body.version,
                                         body.resolution, body.justification)

    @app.get("/api/openings/{opening_id}/audit")
    def history(opening_id: str, staff: Staff, before: Annotated[int | None, Query(ge=1)] = None):
        return workflow.history(staff["id"], opening_id, before)

    @app.post("/api/openings/{opening_id}/tasks/{task_id}/retry")
    def retry(opening_id: str, task_id: str, body: Command, staff: Staff):
        return workflow.retry(staff["id"], opening_id, task_id, body.justification)

    return app

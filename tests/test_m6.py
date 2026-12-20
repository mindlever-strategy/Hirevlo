import json
import threading
import time

from interview_mvp import api
from interview_mvp.email_provider import ResendEmail
from interview_mvp.operations import set_dispatch_pause
from interview_mvp.resume_model import resume_reader
from interview_mvp.screening_model import model_evaluator
from interview_mvp.screening_rules import Criterion, ScreeningEvidence, local_evaluate
from interview_mvp.worker import Worker, WorkResult
from test_m1 import REQUEST, REASON, environment
from test_m2 import approve, create_draft, get_draft, opening_fixture, save_draft, screen
from test_m3 import batch, docx, pdf, profile, scanned
from test_m4 import SCREENING_PROFILE, decide, opening_with_policy, review
from interview_mvp.profile_generator import local_suggestion
from test_m5 import (ControlledInbox, SECRET, approval, approved_candidate, event,
                     make_draft, message, webhook)


def wait_for(fetch, condition, label, timeout=18):
    end = time.monotonic() + timeout
    while True:
        value = fetch()
        if condition(value):
            return value
        if time.monotonic() >= end:
            raise AssertionError(f"Timed out waiting for {label}")
        time.sleep(0.12)


def resume_lines(name, skills):
    return [name, name.lower().replace(" ", ".") + "@example.test",
            "Skills: " + skills, "Projects", "Built an automated CI pipeline"]


class ReleaseInbox(ControlledInbox):
    def __init__(self):
        super().__init__()
        self.lock = threading.Lock()
        self.failure_modes = {
            "ada.rivera@example.test": "once_429",
            "grace.holt@example.test": "timeout",
        }

    def transport(self, request, *, timeout):
        with self.lock:
            if request.get_method() == "POST":
                address = json.loads(request.data)["to"][0]
                self.mode = self.failure_modes.pop(address, None)
            return super().transport(request, timeout=timeout)


def verified_record(client, base, item):
    url = base + "/applications/" + item["application_id"]
    current = client.get(url).json()
    draft = profile(client, base, item).json()["current"]
    answer = client.put(url + "/resume-profile", headers=REQUEST, json=REASON | {
        "version": current["version"], "revision": draft["revision"],
        "values": draft["profile"]["values"], "verify": True, "acknowledge_unknowns": True,
    })
    assert answer.status_code == 200, answer.text
    assert answer.json()["current"]["verified_at"]
    return client.get(url).json(), url


def assert_approval_audit(database):
    with database.connect() as connection:
        checks = (
            ("criteria_versions", "id", "approved_by", "approved_at",
             "a.action = 'criteria.approved' AND json_extract(a.updated_value, '$.criteria_id')"),
            ("decisions", "id", "approved_by", "approved_at",
             "a.action IN ('screening.approve','screening.override','screening.clarify') "
             "AND json_extract(a.updated_value, '$.decision_id')"),
            ("email_sends", "version_id", "approved_by", "approved_at",
             "a.action = 'email.approved' AND json_extract(a.updated_value, '$.version_id')"),
        )
        counts = {}
        for table, key, actor, approved_at, where in checks:
            rows = connection.execute(f"""
                SELECT r.{key} AS reference, r.{actor} AS reviewer,
                   (SELECT COUNT(*) FROM audit_events a WHERE {where} = r.{key}
                    AND a.actor = r.{actor} AND length(a.justification) > 0
                    AND a.occurred_at IS NOT NULL AND a.previous_value IS NOT NULL
                    AND a.updated_value IS NOT NULL) AS audit_count
                FROM {table} r WHERE r.{approved_at} IS NOT NULL
            """).fetchall()
            assert all(row["audit_count"] == 1 for row in rows)
            counts[table] = len(rows)
        assert counts == {"criteria_versions": 2, "decisions": 5, "email_sends": 2}


def test_ac_6_1_and_6_2_two_opening_release_flow(environment, monkeypatch):
    env = environment
    sources = {
        "text.pdf": (pdf(*resume_lines("Ada Rivera", "Python, Kubernetes")), "pdf",
                     "\n".join(resume_lines("Ada Rivera", "Python, Kubernetes"))),
        "scan.pdf": (scanned("PDF", *resume_lines("Lin Avery", "Python, Kubernetes")), "pdf",
                     "\n".join(resume_lines("Lin Avery", "Python, Kubernetes"))),
        "photo.png": (scanned("PNG", *resume_lines("Pat Quinn", "Python")), "png",
                      "\n".join(resume_lines("Pat Quinn", "Python"))),
    }
    by_bytes = {data: (kind, body) for data, kind, body in sources.values()}
    document_requests = []
    model_lock = threading.Lock()
    failed_image = False

    def document_provider(**request):
        nonlocal failed_image
        block = request["messages"][0]["content"][1]
        attachment = block.get("document") or block["image"]
        data = attachment["source"]["bytes"]
        kind, content = by_bytes[data]
        assert attachment["format"] == kind
        if kind == "pdf":
            assert attachment["citations"]["enabled"]
        with model_lock:
            document_requests.append(kind)
            if kind == "png" and not failed_image:
                failed_image = True
                raise TimeoutError("Synthetic model interruption")
        return {"stopReason": "end_turn", "usage": {"inputTokens": 120, "outputTokens": 40},
                "output": {"message": {"content": [{"text": json.dumps(
                    {"pages": [{"page": 1, "text": content}]}
                )}]}}}

    def screening_provider(**request):
        payload = json.loads(request["messages"][0]["content"][0]["text"])
        assert "example.test" not in json.dumps(payload)
        criteria = [Criterion.model_validate(item) for item in payload["criteria"]]
        evidence = [ScreeningEvidence(**item, location="Fixture reference") for item in payload["evidence"]]
        evaluated = local_evaluate(criteria, evidence)
        return {"stopReason": "end_turn", "usage": {"inputTokens": 70, "outputTokens": 30},
                "output": {"message": {"content": [{"text": evaluated.findings.model_dump_json()}]}}}

    monkeypatch.setattr(api, "configured_resume_reader", lambda: resume_reader(document_provider, "fixture-doc"))
    monkeypatch.setattr(api, "configured_screening_evaluator", lambda: model_evaluator(screening_provider, "fixture-screen"))
    monkeypatch.setattr(api, "configured_generator", lambda: local_suggestion)
    monkeypatch.setenv("INTERVIEW_MODEL_PRICING_JSON", json.dumps({
        "fixture-doc": {"input_per_million_usd": 1, "output_per_million_usd": 2},
    }))
    inbox = ReleaseInbox()
    provider = ResendEmail("fixture-resend-key", "Recruiting <team@example.test>", "replies.example.test",
                           transport=inbox.transport)
    env.app = api.create_app(env.path, allowed_hosts=("testserver",), email_provider=provider,
                             email_webhook_secret=SECRET)
    set_dispatch_pause(env.db, True, "operator:fixture", "Hold dispatch for release validation")

    with env.client("recruiter") as recruiter, env.client("manager") as manager, \
            env.client("outsider") as second_recruiter:
        draft_opening, base = opening_fixture(env, recruiter)
        draft = create_draft(recruiter, base, intake="Role: Maintain internal services\nExperience: Some experience",
                             generate=True)
        generated = wait_for(lambda: get_draft(manager, base, draft["id"]),
                             lambda value: value["generation_state"] == "generated", "job intake draft")
        questions = generated["profile"]["clarifications"]
        assert questions
        resolved = SCREENING_PROFILE | {
            "clarifications": [item | {"answer": "Resolved in the manager-approved fixture"} for item in questions],
        }
        saved = save_draft(manager, base, generated, resolved)
        assert saved.status_code == 200
        accepted = approve(manager, base, draft_opening, saved.json())
        assert accepted.status_code == 200
        opening = accepted.json()
        other, other_base = opening_with_policy(env, second_recruiter, manager)
        rejection = docx(*resume_lines("Grace Holt", "Python, No Kubernetes experience"))
        initial = batch(recruiter, base, [
            ("text.pdf", sources["text.pdf"][0]), ("resume.docx", rejection),
            ("scan.pdf", sources["scan.pdf"][0]), ("photo.png", sources["photo.png"][0]),
            ("duplicate.docx", rejection), ("corrupt.pdf", b"%PDF-1.7 corrupt document"),
        ], upload_key="release-primary")
        other_batch = batch(second_recruiter, other_base, [
            ("other.docx", docx(*resume_lines("Tess Jordan", "Python, Kubernetes"))),
        ])

        def primary_batch():
            return recruiter.get(base + "/resume-batches/" + initial["id"]).json()

        first = wait_for(primary_batch, lambda value: value["counts"]["succeeded"] == 4
                         and value["counts"]["failed"] == 2, "one model error and one corrupt document")
        photo = next(item for item in first["files"] if item["filename"] == "photo.png")
        assert recruiter.post(base + "/tasks/" + photo["task_id"] + "/retry", headers=REQUEST,
                              json=REASON).status_code == 200
        done = wait_for(primary_batch, lambda value: value["counts"]["succeeded"] == 5, "same-file retry")
        other_done = wait_for(
            lambda: second_recruiter.get(other_base + "/resume-batches/" + other_batch["id"]).json(),
            lambda value: value["counts"]["succeeded"] == 1, "independent opening",
        )
        assert [item["status"] for item in done["files"]].count("failed") == 1
        assert {kind: document_requests.count(kind) for kind in ("pdf", "png")} == {"pdf": 2, "png": 2}
        entries = {row["filename"]: row for row in done["files"]}
        duplicate = entries["duplicate.docx"]
        duplicate_url = base + "/applications/" + duplicate["application_id"]
        duplicate_state = recruiter.get(duplicate_url).json()
        flag = profile(recruiter, base, duplicate).json()["duplicates"][0]
        assert flag["signal"] == "file"
        assert recruiter.post(duplicate_url + "/duplicates/" + flag["id"], headers=REQUEST, json=REASON | {
            "version": duplicate_state["version"], "resolution": "link",
        }).status_code == 200
        assert screen(recruiter, base, recruiter.get(duplicate_url).json(), opening["active_criteria_id"]).status_code == 409

        reviewed = {}
        for filename in ("text.pdf", "resume.docx", "scan.pdf", "photo.png"):
            candidate, url = verified_record(recruiter, base, entries[filename])
            assert screen(recruiter, base, candidate, opening["active_criteria_id"]).status_code == 202
            reviewed[filename] = (url, candidate)
        other_candidate, other_url = verified_record(second_recruiter, other_base, other_done["files"][0])
        assert screen(second_recruiter, other_base, other_candidate, other["active_criteria_id"]).status_code == 202

        labels = {"text.pdf": "shortlist", "resume.docx": "reject", "scan.pdf": "shortlist", "photo.png": "manual_review"}
        results = {}
        for filename, (url, _) in reviewed.items():
            value = wait_for(lambda: review(recruiter, url), lambda value: value["reviewable"], filename + " review")
            assert value["result"]["recommendation"] == labels[filename]
            results[filename] = value["result"]
        another = wait_for(lambda: review(second_recruiter, other_url), lambda value: value["reviewable"], "other opening review")
        assert another["result"]["recommendation"] == "shortlist"

        url, _ = reviewed["text.pdf"]
        candidate = recruiter.get(url).json()
        document = candidate["documents"][0]["id"]
        unauthorized = [
            second_recruiter.get(url + "/documents/" + document),
            second_recruiter.get(url + "/resume-profile"),
            second_recruiter.get(url + "/screening"),
            second_recruiter.get(url + "/email"),
            second_recruiter.get(base + "/audit"),
            second_recruiter.get(base + "/operations"),
        ]
        assert all(response.status_code == 404 for response in unauthorized)
        assert decide(manager, url, candidate, results["text.pdf"]["id"], "approve").status_code == 404
        for filename, action, disposition in (
            ("text.pdf", "approve", None), ("resume.docx", "approve", None),
            ("scan.pdf", "override", "reject"), ("photo.png", "clarify", None),
        ):
            url, _ = reviewed[filename]
            response = decide(recruiter, url, recruiter.get(url).json(), results[filename]["id"], action, disposition)
            assert response.status_code == 201, response.text
        assert decide(second_recruiter, other_url, second_recruiter.get(other_url).json(),
                      another["result"]["id"], "approve").status_code == 201

        drafts = {}
        for filename in ("text.pdf", "resume.docx"):
            url, _ = reviewed[filename]
            draft = make_draft(recruiter, url)
            assert inbox.sent == []
            assert approval(recruiter, url, draft).status_code == 202
            drafts[filename] = draft
        operations = recruiter.get(base + "/operations").json()
        assert operations["dispatch_paused"]
        assert operations["email_delivery"] == {"queued": 2}
        assert inbox.sent == []
        set_dispatch_pause(env.db, False, "operator:fixture", "Allow controlled inbox dispatch")

        shortlist_url, _ = reviewed["text.pdf"]
        reject_url, _ = reviewed["resume.docx"]
        wait_for(lambda: message(recruiter, shortlist_url, drafts["text.pdf"]),
                 lambda value: value["sends"][0]["delivery"] == "accepted", "known transient retry")
        timed_out = wait_for(lambda: message(recruiter, reject_url, drafts["resume.docx"]),
                             lambda value: value["sends"][0]["delivery"] == "unknown", "ambiguous provider outcome")
        assert len(inbox.sent) == 2
        assert len({payload["id"] for payload in inbox.sent}) == 2
        assert len(inbox.requests) == 3
        accepted = {row["to"][0]: row for row in inbox.sent}
        shortlist = accepted["ada.rivera@example.test"]
        rejection_mail = accepted["grace.holt@example.test"]
        assert [item[0] for item in inbox.requests if item[1]["to"] == ["ada.rivera@example.test"]].count(
            next(item[0] for item in inbox.requests if item[1]["to"] == ["ada.rivera@example.test"])
        ) == 2

        set_dispatch_pause(env.db, True, "operator:fixture", "Preserve in-flight history during incident")
        delivered = event("email.delivered", shortlist["id"])
        assert webhook(recruiter, "release-delivered", delivered).status_code == 200
        assert webhook(recruiter, "release-delivered", delivered).json()["recorded"] is False
        Worker(env.db, {}).reconcile_email(timed_out["sends"][0]["task_id"], rejection_mail["id"],
                                         "Confirmed in the controlled mailbox")
        assert webhook(recruiter, "release-bounce", event("email.bounced", rejection_mail["id"])).status_code == 200
        inbox.inbound["release-reply"] = {
            "id": "release-reply", "from": shortlist["to"][0], "to": [shortlist["reply_to"]],
            "subject": "A question", "text": "Could you confirm the next step?",
        }
        assert webhook(recruiter, "release-inbound", event("email.received", "release-reply")).status_code == 200
        replies = recruiter.get(shortlist_url + "/email").json()["replies"]
        assert len(replies) == 1 and replies[0]["thread_message_id"] == drafts["text.pdf"]["id"]
        assert recruiter.post(shortlist_url + "/email/replies/" + replies[0]["id"] + "/handle",
                              headers=REQUEST, json=REASON).status_code == 200
        ops = recruiter.get(base + "/operations").json()
        assert ops["dispatch_paused"] and ops["email_delivery"] == {"delivered": 1, "bounced": 1}
        assert ops["resumes_processed_last_hour"] == 5
        model_stats = {row["model_id"]: row for row in ops["model_calls"]}
        assert model_stats["fixture-doc"]["calls"] == 4
        assert model_stats["fixture-doc"]["failures"] == 1
        assert model_stats["fixture-doc"]["priced_calls"] == 3
        assert model_stats["fixture-doc"]["estimated_usd"] > 0
        assert model_stats["fixture-screen"]["calls"] == 4
        assert model_stats["fixture-screen"]["estimated_usd"] is None
        assert "Ada Rivera" not in json.dumps(ops) and "example.test" not in json.dumps(ops)
        assert len(inbox.sent) == 2
        assert_approval_audit(env.db)


def test_ac_6_3_support_pause_after_claim_and_resume(environment):
    env = environment
    inbox = ControlledInbox()
    provider = ResendEmail("fixture-resend-key", "Recruiting <team@example.test>", "replies.example.test",
                           transport=inbox.transport)
    with env.client("recruiter") as recruiter, env.client("manager") as manager:
        _, base, _, url = approved_candidate(env, recruiter, manager)
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        runner = Worker(env.db, {"candidate_email": lambda work: WorkResult(provider_reference=provider.send(work))})
        claimed = runner.claim()
        assert claimed is not None
        assert set_dispatch_pause(env.db, True, "operator:fixture", "Pause before provider handoff")
        assert not runner.start_dispatch(claimed)
        assert not runner.run_once()
        assert inbox.sent == []
        assert recruiter.get(base + "/operations").json()["email_delivery"] == {"queued": 1}
        assert set_dispatch_pause(env.db, False, "operator:fixture", "Resume eligible work")
        assert runner.run_once()
        assert len(inbox.sent) == 1
        with env.db.connect() as connection:
            history = connection.execute("SELECT * FROM release_control_events ORDER BY id").fetchall()
            assert [(row["previous_paused"], row["updated_paused"]) for row in history] == [(0, 1), (1, 0)]
            assert all(row["actor"] and row["occurred_at"] and row["justification"] for row in history)

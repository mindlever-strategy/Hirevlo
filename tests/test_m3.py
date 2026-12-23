from io import BytesIO
import json
from xml.sax.saxutils import escape
from zipfile import ZipFile, ZipInfo

from PIL import Image, ImageDraw, ImageFont
import pytest

from interview_mvp.resume_documents import ResumeParseError, extract_sources
from interview_mvp.resume_intake import parse_document
from interview_mvp.resume_model import resume_reader
from interview_mvp.worker import Worker, WorkResult
from test_m1 import REQUEST, REASON, active_opening, environment, stage_email


def pdf(*lines):
    drawing = ["BT /F1 14 Tf 45 750 Td 22 TL"]
    for index, line in enumerate(lines):
        if index:
            drawing.append("T*")
        drawing.append("(" + line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj")
    contents = " ".join(drawing + ["ET"]).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Count 1 /Kids [3 0 R] >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(contents)).encode() + b" >>\nstream\n" + contents + b"\nendstream",
    ]
    stream = BytesIO(b"%PDF-1.4\n")
    stream.seek(0, 2)
    offsets = [0]
    for index, item in enumerate(objects, 1):
        offsets.append(stream.tell())
        stream.write(f"{index} 0 obj\n".encode() + item + b"\nendobj\n")
    location = stream.tell()
    stream.write(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets[1:]:
        stream.write(f"{offset:010} 00000 n \n".encode())
    stream.write(f"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n{location}\n%%EOF\n".encode())
    return stream.getvalue()


def docx(*lines):
    """The same lines always give the same bytes: ZipInfo has a fixed date, where a plain name would get the current time."""
    content = "".join("<w:p><w:r><w:t>" + escape(line) + "</w:t></w:r></w:p>" for line in lines)
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(ZipInfo("word/document.xml"), '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                         "<w:body>" + content + "</w:body></w:document>")
        archive.writestr(ZipInfo("[Content_Types].xml"), '<?xml version="1.0"?>'
                         '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                         '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
                         "</Types>")
        archive.writestr(ZipInfo("_rels/.rels"), '<?xml version="1.0"?>'
                         '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                         '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
                         "</Relationships>")
    return buffer.getvalue()


def scanned(format, *lines):
    buffer = BytesIO()
    with Image.new("RGB", (1240, 620), "white") as image:
        drawing = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=40)
        for index, line in enumerate(lines):
            drawing.text((55, 55 + index * 70), line, font=font, fill="black")
        image.save(buffer, format=format, resolution=110)
    return buffer.getvalue()


def batch(client, base, files, *, upload_key=None):
    headers = REQUEST | ({"X-Upload-Id": upload_key} if upload_key else {})
    response = client.post(base + "/resume-batches", data=REASON,
                           files=[("files", (name, contents)) for name, contents in files], headers=headers)
    assert response.status_code == 202, response.text
    return response.json()


def parser_worker(environment, model_reader=None):
    return Worker(environment.db, {
        "parse_resume": lambda work: WorkResult("parse_review", resume_profile=parse_document(
            environment.db, work, model_reader,
        )),
    })


def process_all(worker):
    while worker.run_once():
        pass


def profile(client, base, item, **parameters):
    return client.get(base + "/applications/" + item["application_id"] + "/resume-profile", params=parameters)


def test_ac_3_1_mixed_batch_native_model_attachments_partial_failure_and_retry(environment):
    files = [
        ("text.pdf", pdf("Avery Solis", "avery@example.test", "Skills: Python, SQL")),
        ("cv.docx", docx("Drew Ellis", "drew@example.test", "Education", "BSc Computing")),
        ("photo.png", scanned("PNG", "Morgan Rivera", "Experience", "Engineer Jan 2020 to Jun 2022")),
        ("scan.pdf", scanned("PDF", "Jamie Ortega", "Skills", "Python and SQL")),
        ("corrupt.pdf", b"%PDF-1.7 corrupt document"),
        ("wrong.gif", b"GIF87a"),
    ]
    with environment.client("recruiter") as recruiter:
        # A draft opening can parse; screening continues to require an approved, active role.
        opening = recruiter.post("/api/openings", json=REASON | {"title": "Engineer"}, headers=REQUEST).json()
        base = "/api/openings/" + opening["id"]
        upload = batch(recruiter, base, files, upload_key="same-request")
        assert upload["counts"]["queued"] == 5
        assert upload["counts"]["validation_failed"] == 1
        assert batch(recruiter, base, files, upload_key="same-request")["id"] == upload["id"]
        conflict = recruiter.post(base + "/resume-batches", data=REASON, headers=REQUEST | {"X-Upload-Id": "same-request"},
                                  files=[("files", ("different.pdf", files[0][1]))])
        assert conflict.status_code == 409

        model_text = {
            files[0][1]: ("pdf", "Avery Solis\navery@example.test\nSkills: Python, SQL"),
            files[2][1]: ("png", "Morgan Rivera\nExperience\nEngineer Jan 2020 to Jun 2022"),
            files[3][1]: ("pdf", "Jamie Ortega\nSkills\nPython and SQL"),
        }
        attached = []
        def model(**request):
            block = request["messages"][0]["content"][1]
            source = block.get("document") or block["image"]
            blob = source["source"]["bytes"]
            kind, text = model_text[blob]
            assert source["format"] == kind
            if kind == "pdf":
                assert source["citations"] == {"enabled": True}
            else:
                assert "image" in block
            attached.append(blob)
            payload = json.dumps({"pages": [{"page": 1, "text": text}]})
            content = {"citationsContent": {"content": [{"text": payload}], "citations": []}} if kind == "pdf" else {
                "text": payload,
            }
            return {"stopReason": "end_turn", "output": {"message": {"content": [content]}}}

        original_worker = parser_worker(environment, resume_reader(model, "fixture-model"))
        transient = {"once": True}
        def process(work):
            if work.task_id == upload["files"][1]["task_id"] and transient["once"]:
                transient["once"] = False
                raise ResumeParseError("Temporary document reader error.")
            return original_worker.handlers["parse_resume"](work)
        process_all(Worker(environment.db, {"parse_resume": process}))
        url = base + "/resume-batches/" + upload["id"]
        first = recruiter.get(url).json()
        outcomes = {item["filename"]: item for item in first["files"]}
        assert first["counts"] == {"queued": 0, "running": 0, "succeeded": 3,
                                   "failed": 2, "validation_failed": 1, "cancelled": 0}
        assert "could not be read" in outcomes["corrupt.pdf"]["error"]
        assert outcomes["wrong.gif"]["application_id"] is None
        assert outcomes["cv.docx"]["error"] == "Temporary document reader error."
        good = {name: profile(recruiter, base, outcomes[name]).json()["current"]
                for name in ("text.pdf", "photo.png", "scan.pdf")}
        assert good["text.pdf"]["profile"]["evidence"]["skills"][0]["location"] == "Page 1"
        assert good["photo.png"]["profile"]["evidence"]["experience"][0]["method"] == "model"
        assert good["scan.pdf"]["profile"]["evidence"]["skills"][0]["method"] == "model"
        assert set(attached) == set(model_text) and len(attached) == 3

        retry = recruiter.post(base + "/tasks/" + outcomes["cv.docx"]["task_id"] + "/retry", json=REASON, headers=REQUEST)
        assert retry.status_code == 200, retry.text
        process_all(original_worker)
        second = recruiter.get(url).json()
        assert second["counts"]["succeeded"] == 4
        assert second["counts"]["failed"] == 1
        after = {item["filename"]: item for item in second["files"]}
        for name, unchanged in good.items():
            assert after[name]["task_id"] == outcomes[name]["task_id"]
            assert profile(recruiter, base, after[name]).json()["current"] == unchanged
        result = profile(recruiter, base, after["cv.docx"]).json()["current"]["profile"]
        assert result["values"]["education"] == ["BSc Computing"]
        assert result["evidence"]["education"][0]["location"] == "Paragraph 4"


def test_local_text_and_model_page_validation():
    sources = extract_sources("text.pdf", pdf("Avery Solis", "Skills: Python and SQL"))
    assert {(source.location, source.method) for source in sources} == {("Page 1", "text")}
    scan = scanned("PDF", "Avery Solis", "Skills", "Python and SQL")
    with pytest.raises(ResumeParseError, match="document-capable model"):
        extract_sources("scan.pdf", scan)
    response = {"stopReason": "end_turn", "output": {"message": {"content": [
        {"text": '{"pages":[{"page":2,"text":"Unverified page location"}]}'},
    ]}}}
    with pytest.raises(ResumeParseError, match="incomplete page"):
        extract_sources("scan.pdf", scan, resume_reader(lambda **_: response, "fixture"))


def test_ac_3_2_evidence_review_revision_and_overlap_calculation(environment):
    document = docx("Samira Holt", "samira@example.test", "Experience",
                    "Python Engineer | Jan 2020 - Jun 2022", "Python Engineer | Jan 2021 - Dec 2023",
                    "Internship | 2019 - 2020", "Education: BSc Engineering", "Skills: Python, Git",
                    "Projects: Build tools", "Certifications: Cloud fundamentals")
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base = active_opening(environment, recruiter, manager, "Python Engineer")
        item = batch(recruiter, base, [("samira.docx", document)])["files"][0]
        process_all(parser_worker(environment))
        data = profile(recruiter, base, item).json()["current"]
        assert data["relevant_experience"]["months"] == 48
        assert data["relevant_experience"]["incomplete"]
        assert data["profile"]["values"]["projects"] == ["Build tools"]
        assert data["profile"]["values"]["certifications"] == ["Cloud fundamentals"]
        assert data["profile"]["values"]["experience"][2]["kind"] == "internship"
        assert "experience" in data["profile"]["flags"] and "phone" in data["profile"]["flags"]
        assert data["profile"]["evidence"]["experience"][0]["location"] == "Paragraph 4"
        url = base + "/applications/" + item["application_id"]
        assert recruiter.get(url + "/documents/" + data["document_id"]).content == document
        app = recruiter.get(url).json()
        corrected = data["profile"]["values"] | {"phone": "+15551234567"}
        request = REASON | {"version": app["version"], "revision": data["revision"], "values": corrected}
        saved = recruiter.put(url + "/resume-profile", json=request, headers=REQUEST)
        assert saved.status_code == 200, saved.text
        assert saved.json()["current"]["revision"] == 2
        assert recruiter.put(url + "/resume-profile", json=request, headers=REQUEST).status_code == 409
        revised = saved.json()["current"]["profile"]
        assert "phone" in revised["corrected_fields"]
        assert "phone" not in revised["flags"]
        assert revised["evidence"]["experience"] == data["profile"]["evidence"]["experience"]
        assert profile(manager, base, item, revision=1).json()["current"] == data

        current = recruiter.get(url).json()
        request |= {"version": current["version"], "revision": 2, "verify": True}
        assert recruiter.put(url + "/resume-profile", json=request, headers=REQUEST).status_code == 422
        done = recruiter.put(url + "/resume-profile", json=request | {"acknowledge_unknowns": True}, headers=REQUEST)
        assert done.status_code == 200, done.text
        assert done.json()["current"]["verified_at"]
        assert done.json()["current"]["relevant_experience"]["months"] == 48
        assert done.json()["current"]["profile"]["flags"]["experience"]
        assert recruiter.get(url).json()["stage"] == "ready_to_screen"


def test_ac_3_3_exact_contact_review_scope_and_linked_duplicate_email_guard(environment):
    original = pdf("Lena Patel", "lena@example.test", "Skills: Python")
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as outsider:
        opening, base = active_opening(environment, recruiter, manager, "Engineer")
        first = batch(recruiter, base, [("original.pdf", original)])["files"][0]
        process_all(parser_worker(environment))
        duplicate_batch = batch(recruiter, base, [("renamed.pdf", original)])
        exact = duplicate_batch["files"][0]
        assert exact["duplicate_count"] == 1
        contact = batch(recruiter, base, [("new-version.docx", docx(
            "Lena Patel", "lena@example.test", "Skills", "Git"))])["files"][0]
        process_all(parser_worker(environment))
        assert len(recruiter.get(base + "/applications").json()) == 3
        flags = profile(recruiter, base, exact).json()["duplicates"]
        assert len(flags) == 1 and flags[0]["signal"] == "file"
        application_url = base + "/applications/" + exact["application_id"]
        assert flags[0]["match_application_id"] == first["application_id"]
        assert any(item["signal"] == "email" for item in profile(recruiter, base, contact).json()["duplicates"])

        outsider_opening = outsider.post("/api/openings", json=REASON | {"title": "Other opening"}, headers=REQUEST).json()
        other_base = "/api/openings/" + outsider_opening["id"]
        independently_imported = batch(outsider, other_base, [("same.pdf", original)])["files"][0]
        process_all(parser_worker(environment))
        assert profile(outsider, other_base, independently_imported).json()["duplicates"] == []
        assert outsider.get(base + "/resume-batches").status_code == 404
        assert outsider.get(base + "/resume-batches/" + duplicate_batch["id"]).status_code == 404
        assert profile(outsider, base, exact).status_code == 404
        assert outsider.get(application_url + "/documents/" + exact["document_id"]).status_code == 404
        assert outsider.get(application_url.replace(base, other_base) + "/documents/" + exact["document_id"]).status_code == 404
        assert manager.get(application_url + "/documents/" + exact["document_id"]).content == original

        first_url = base + "/applications/" + first["application_id"]
        first_state = recruiter.get(first_url).json()
        first_profile = profile(recruiter, base, first).json()["current"]
        original_review = recruiter.put(first_url + "/resume-profile", headers=REQUEST, json=REASON | {
            "version": first_state["version"], "revision": first_profile["revision"],
            "values": first_profile["profile"]["values"], "verify": True, "acknowledge_unknowns": True,
        })
        assert original_review.status_code == 200 and original_review.json()["current"]["verified_at"]
        assert recruiter.get(first_url).json()["stage"] == "ready_to_screen"

        # Screening and mail use explicit workflow gates; intake creates neither on its own.
        with environment.db.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM tasks WHERE kind = 'email'").fetchone()[0] == 0

        candidate = recruiter.get(application_url).json()
        current = profile(recruiter, base, exact).json()["current"]
        verify = REASON | {"version": candidate["version"], "revision": current["revision"],
                           "values": current["profile"]["values"], "verify": True, "acknowledge_unknowns": True}
        held = recruiter.put(application_url + "/resume-profile", json=verify, headers=REQUEST)
        assert held.status_code == 200 and held.json()["verification_held"]
        assert recruiter.get(application_url).json()["stage"] == "parse_review"
        candidate = recruiter.get(application_url).json()
        resolution = recruiter.post(application_url + "/duplicates/" + flags[0]["id"], headers=REQUEST,
                                    json=REASON | {"version": candidate["version"], "resolution": "link"})
        assert resolution.status_code == 200, resolution.text
        linked = recruiter.get(application_url).json()
        assert linked["linked_application_id"] == first["application_id"]

        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE applications SET email = ? WHERE id = ?",
                               ("lena@example.test", linked["id"]))
        stage_email(environment, opening, linked | {"email": "lena@example.test"})
        deliveries = []
        mail = Worker(environment.db, {"email": lambda work: deliveries.append(work.operation_id)})
        assert mail.run_once() is False
        assert deliveries == []
        assert any(row["action"] == "resume.duplicate_resolved" and row["actor"] == environment.ids["recruiter"]
                   for row in recruiter.get(base + "/audit").json())


@pytest.mark.parametrize("decision", ["keep_separate", "dismiss"])
def test_duplicate_resolution_can_leave_distinct_application_in_review(environment, decision):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base = active_opening(environment, recruiter, manager, "Engineering")
        files = [
            ("one.docx", docx("Parker Quinn", "pq1@example.test", "Skills: Python")),
            ("two.docx", docx("Parker Quinn", "pq2@example.test", "Skills: Java")),
        ]
        imported = batch(recruiter, base, files)["files"]
        process_all(parser_worker(environment))
        second = next(item for item in imported if profile(recruiter, base, item).json()["duplicates"])
        review = profile(recruiter, base, second).json()
        assert review["duplicates"][0]["signal"] == "name"
        url = base + "/applications/" + second["application_id"]
        application = recruiter.get(url).json()
        decision_result = recruiter.post(url + "/duplicates/" + review["duplicates"][0]["id"], headers=REQUEST,
                                         json={"version": application["version"], "resolution": decision,
                                               "justification": "Recruiter reviewed this matching name"})
        assert decision_result.status_code == 200, decision_result.text
        application = recruiter.get(url).json()
        assert not application["linked_application_id"]
        current = review["current"]
        verified = recruiter.put(url + "/resume-profile", headers=REQUEST, json=REASON | {
            "version": application["version"], "revision": current["revision"],
            "values": current["profile"]["values"], "verify": True, "acknowledge_unknowns": True,
        })
        assert verified.status_code == 200 and verified.json()["current"]["verified_at"]
        assert recruiter.get(url).json()["stage"] == "ready_to_screen"

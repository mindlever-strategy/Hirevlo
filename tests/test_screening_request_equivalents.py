"""The single-call screening request carries each criterion's equivalent wordings to the model."""
import json

from interview_mvp.screening_model import model_evaluator
from interview_mvp.screening_rules import Criterion, ScreeningEvidence

CRITERIA = [
    Criterion(id="mandatory-1", kind="mandatory", label="Customer handling",
              equivalents=["till operation", "complaint resolution"]),
    Criterion(id="competency-1", kind="competency", label="Stock control", weight=100,
              equivalents=["inventory counts"]),
    Criterion(id="competency-2", kind="competency", label="Teamwork", weight=50),
]
EVIDENCE = [ScreeningEvidence(id="e1", field="experience", location="Page 1", excerpt="Ran the till")]


def test_model_request_carries_each_criterions_equivalents():
    captured = {}

    def scripted(**request):
        captured.update(request)
        findings = [{"criterion_id": item.id, "outcome": "insufficient_evidence", "evidence_ids": [],
                     "rationale": "No evidence"} for item in CRITERIA]
        return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": json.dumps({"findings": findings})}]}}}

    evaluation = model_evaluator(scripted, "test-model")(CRITERIA, EVIDENCE)

    payload = json.loads(captured["messages"][0]["content"][0]["text"])
    sent = {item["id"]: item["equivalents"] for item in payload["criteria"]}
    assert sent == {item.id: item.equivalents for item in CRITERIA}
    assert "equivalents" in captured["system"][0]["text"]
    assert len(evaluation.findings.findings) == len(CRITERIA)

"""Staff MFA (authenticator codes), account disabling and session revocation."""

import time

import pytest
from fastapi.testclient import TestClient

from interview_mvp.api import create_app
from interview_mvp.deployment import DeploymentError, staff_mfa_required
from interview_mvp.mfa import STEP_SECONDS, code_at, matching_step, new_secret, provisioning_uri
from interview_mvp.security import MFA_SETUP_REQUIRED, SIGN_IN_FAILED, StaffAuth
from test_m1 import PASSWORD, REQUEST, environment  # noqa: F401


def now_code(secret, offset=0):
    return code_at(secret, int(time.time() // STEP_SECONDS) + offset)


def test_codes_match_the_rfc_6238_reference_vector():
    # RFC 6238 appendix B, SHA-1, secret "12345678901234567890", T = 59 s -> 94287082 (8 digits); the 6-digit code is 287082.
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
    assert code_at(secret, 59 // 30) == "287082"
    assert matching_step(secret, "287 082", now=59) == 1
    assert matching_step(secret, "287082", now=59, after=1) is None                 # already used
    assert matching_step(secret, "28708", now=59) is None
    assert matching_step(secret, "287082", now=59 + 5 * STEP_SECONDS) is None        # too old
    assert provisioning_uri(secret, "ada").startswith("otpauth://totp/HireVlo:ada?")


def sign_in(app, username, code=None):
    with TestClient(app, base_url="https://testserver") as client:
        body = {"username": username, "password": PASSWORD} | ({"code": code} if code is not None else {})
        return client.post("/api/session", json=body, headers=REQUEST)


def enrolled(environment, username="recruiter"):
    secret = new_secret()
    StaffAuth(environment.db).enroll_mfa(username, secret, now_code(secret))
    return secret


def test_an_enrolled_account_needs_a_fresh_code(environment):
    secret = enrolled(environment)
    assert sign_in(environment.app, "recruiter").json()["detail"] == SIGN_IN_FAILED
    assert sign_in(environment.app, "recruiter", "000000").status_code == 401
    # Enrolment consumed the current step, so the next one is needed; that code then can't be replayed.
    fresh = now_code(secret, 1)
    assert sign_in(environment.app, "recruiter", fresh).status_code == 200
    assert sign_in(environment.app, "recruiter", fresh).status_code == 401
    assert sign_in(environment.app, "manager").status_code == 200                   # other accounts unaffected


def test_wrong_password_and_wrong_code_look_the_same(environment):
    secret = enrolled(environment)
    with TestClient(environment.app, base_url="https://testserver") as client:
        bad_password = client.post("/api/session", headers=REQUEST,
                                   json={"username": "recruiter", "password": "wrong-password-123", "code": now_code(secret, 1)})
    bad_code = sign_in(environment.app, "recruiter", "123456")
    assert bad_password.status_code == bad_code.status_code == 401
    assert bad_password.json() == bad_code.json()


def test_required_mfa_refuses_accounts_without_an_authenticator(environment):
    app = create_app(environment.path, allowed_hosts=("testserver",), generate_profiles=False, parse_resumes=False,
                     screen_candidates=False, process_assessments=False, require_staff_mfa=True)
    refused = sign_in(app, "manager")
    assert refused.status_code == 403 and refused.json()["detail"] == MFA_SETUP_REQUIRED
    secret = enrolled(environment, "manager")
    assert sign_in(app, "manager", now_code(secret, 1)).status_code == 200


def test_disabling_ends_sessions_at_once_and_blocks_sign_in(environment):
    with environment.client("recruiter") as recruiter:
        assert recruiter.get("/api/session").status_code == 200
        StaffAuth(environment.db).set_disabled("recruiter", True)
        assert recruiter.get("/api/session").status_code == 401
        assert sign_in(environment.app, "recruiter").json()["detail"] == SIGN_IN_FAILED
        StaffAuth(environment.db).set_disabled("recruiter", False)
        assert sign_in(environment.app, "recruiter").status_code == 200


def test_revoking_sessions_signs_out_everywhere_and_resetting_mfa_needs_re_enrolment(environment):
    with environment.client("recruiter") as first, environment.client("recruiter") as second:
        assert StaffAuth(environment.db).revoke_sessions("recruiter") >= 2
        assert first.get("/api/session").status_code == 401 and second.get("/api/session").status_code == 401
    enrolled(environment)
    StaffAuth(environment.db).reset_mfa("recruiter")
    assert sign_in(environment.app, "recruiter").status_code == 200                 # optional MFA: password alone again


def test_enrolment_rejects_a_code_from_another_secret(environment):
    with pytest.raises(Exception, match="doesn't match"):
        StaffAuth(environment.db).enroll_mfa("recruiter", new_secret(), now_code(new_secret()))


def test_mfa_is_required_by_default_only_when_hosted():
    assert staff_mfa_required(None, {}) is False
    assert staff_mfa_required("http://127.0.0.1:8031", {}) is False
    assert staff_mfa_required("https://hiring.example.com", {}) is True
    assert staff_mfa_required("https://hiring.example.com", {"INTERVIEW_STAFF_MFA": "optional"}) is False
    assert staff_mfa_required(None, {"INTERVIEW_STAFF_MFA": "required"}) is True
    with pytest.raises(DeploymentError):
        staff_mfa_required(None, {"INTERVIEW_STAFF_MFA": "sometimes"})

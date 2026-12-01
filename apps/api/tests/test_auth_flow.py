from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.modules.identity.mailer import InMemoryMailSender
from app.modules.identity.models import AppUser, AuthEmailToken, AuthRefreshSession
from app.modules.workers.models import BackgroundTask


def _extract_code_from_mail(body: str) -> str:
    match = re.search(r"验证码(?:为)?[：:]\s*(\d{6})", body)
    assert match is not None, f"Could not extract 6-digit code from mail body: {body}"
    return match.group(1)


def _register_and_activate(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    email: str,
    password: str = "StrongPass123",
) -> str:
    reg_resp = client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert reg_resp.status_code == 202
    code = _extract_code_from_mail(mail_sender.sent[-1].text_body)
    verify_resp = client.post(
        "/api/v1/auth/verify-email",
        json={"email": email, "code": code},
    )
    assert verify_resp.status_code == 200
    return code


def test_register_creates_pending_user_and_hashes_secret(
    client: TestClient,
    db_session: Session,
    mail_sender: InMemoryMailSender,
) -> None:
    resp = client.post(
        "/api/v1/auth/register",
        json={"email": "  Alice@Example.COM ", "password": "Password123"},
    )
    assert resp.status_code == 202
    body = resp.json()
    assert body["email"] == "alice@example.com"
    assert body["user_status"] == "PENDING_EMAIL"
    assert body["verification_required"] is True
    assert "access_token" not in body
    assert get_settings().refresh_cookie_name not in resp.cookies

    user = db_session.scalar(select(AppUser).where(AppUser.email == "alice@example.com"))
    assert user is not None
    assert user.status == "PENDING_EMAIL"
    assert user.email_verified_at is None
    assert user.password_hash.startswith("$argon2id$")

    assert len(mail_sender.sent) == 1
    raw_code = _extract_code_from_mail(mail_sender.sent[0].text_body)
    token_row = db_session.scalar(
        select(AuthEmailToken).where(AuthEmailToken.user_id == user.id)
    )
    assert token_row is not None
    assert token_row.purpose == "VERIFY_EMAIL"
    assert token_row.token_hash != raw_code
    assert len(token_row.token_hash) == 64


def test_unverified_account_cannot_login_ac41(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": "pending@example.com", "password": "Password123"},
    )
    assert reg.status_code == 202

    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": "pending@example.com", "password": "Password123"},
    )
    assert login_resp.status_code == 403
    assert login_resp.json()["error"]["code"] == "ACCOUNT_EMAIL_UNVERIFIED"
    assert get_settings().refresh_cookie_name not in login_resp.cookies


def test_verify_email_one_time_expired_and_purpose_isolation_ac42(
    client: TestClient,
    db_session: Session,
    mail_sender: InMemoryMailSender,
) -> None:
    client.post(
        "/api/v1/auth/register",
        json={"email": "bob@example.com", "password": "Password123"},
    )
    raw_code = _extract_code_from_mail(mail_sender.sent[-1].text_body)

    # First verification succeeds
    ok = client.post(
        "/api/v1/auth/verify-email",
        json={"email": "bob@example.com", "code": raw_code},
    )
    assert ok.status_code == 200
    assert ok.json()["user"]["status"] == "ACTIVE"

    # Reusing the same code must fail
    reuse = client.post(
        "/api/v1/auth/verify-email",
        json={"email": "bob@example.com", "code": raw_code},
    )
    assert reuse.status_code == 400
    assert reuse.json()["error"]["code"] == "INVALID_VERIFICATION_TOKEN"

    # RESET_PASSWORD code cannot be used on verify-email
    forgot = client.post("/api/v1/auth/forgot-password", json={"email": "bob@example.com"})
    assert forgot.status_code == 202
    reset_code = _extract_code_from_mail(mail_sender.sent[-1].text_body)
    wrong_purpose = client.post(
        "/api/v1/auth/verify-email",
        json={"email": "bob@example.com", "code": reset_code},
    )
    assert wrong_purpose.status_code == 400
    assert wrong_purpose.json()["error"]["code"] == "INVALID_VERIFICATION_TOKEN"

    # Expired verify code must fail
    client.post(
        "/api/v1/auth/register",
        json={"email": "expired@example.com", "password": "Password123"},
    )
    exp_code = _extract_code_from_mail(mail_sender.sent[-1].text_body)
    exp_user = db_session.scalar(select(AppUser).where(AppUser.email == "expired@example.com"))
    assert exp_user is not None
    tok_row = db_session.scalar(
        select(AuthEmailToken).where(AuthEmailToken.user_id == exp_user.id)
    )
    assert tok_row is not None
    tok_row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    exp_resp = client.post(
        "/api/v1/auth/verify-email",
        json={"email": "expired@example.com", "code": exp_code},
    )
    assert exp_resp.status_code == 400
    assert exp_resp.json()["error"]["code"] == "INVALID_VERIFICATION_TOKEN"


def test_mail_failure_keeps_pending_and_allows_resend(
    client: TestClient,
    db_session: Session,
    mail_sender: InMemoryMailSender,
) -> None:
    mail_sender.fail_next = True
    reg = client.post(
        "/api/v1/auth/register",
        json={"email": "retry@example.com", "password": "Password123"},
    )
    assert reg.status_code == 503
    assert reg.json()["error"]["code"] == "EMAIL_DELIVERY_FAILED"

    user = db_session.scalar(select(AppUser).where(AppUser.email == "retry@example.com"))
    assert user is not None
    assert user.status == "PENDING_EMAIL"

    resend = client.post("/api/v1/auth/resend-verification", json={"email": "retry@example.com"})
    assert resend.status_code == 202
    assert len(mail_sender.sent) == 1
    code = _extract_code_from_mail(mail_sender.sent[-1].text_body)
    verify = client.post(
        "/api/v1/auth/verify-email",
        json={"email": "retry@example.com", "code": code},
    )
    assert verify.status_code == 200


def test_anti_enumeration_on_resend_and_forgot(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    r1 = client.post("/api/v1/auth/resend-verification", json={"email": "nobody@example.com"})
    r2 = client.post("/api/v1/auth/forgot-password", json={"email": "nobody@example.com"})
    assert r1.status_code == 202
    assert r2.status_code == 202
    assert len(mail_sender.sent) == 0


def test_login_refresh_rotation_reuse_detection_and_logout(
    client: TestClient,
    db_session: Session,
    mail_sender: InMemoryMailSender,
) -> None:
    settings = get_settings()
    _register_and_activate(client, mail_sender, "carol@example.com", "Password123")

    # Device 1 login
    login1 = client.post(
        "/api/v1/auth/login",
        json={"email": "carol@example.com", "password": "Password123"},
    )
    assert login1.status_code == 200
    body1 = login1.json()
    cookie1 = login1.cookies.get(settings.refresh_cookie_name)
    assert cookie1 is not None

    # /auth/me works with JWT and fails without
    me_ok = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {body1['access_token']}"},
    )
    assert me_ok.status_code == 200
    assert me_ok.json()["email"] == "carol@example.com"

    me_no_auth = client.get("/api/v1/auth/me")
    assert me_no_auth.status_code == 401

    # Device 2 login (independent session family)
    client.cookies.clear()
    login2 = client.post(
        "/api/v1/auth/login",
        json={"email": "carol@example.com", "password": "Password123"},
    )
    assert login2.status_code == 200
    cookie2 = login2.cookies.get(settings.refresh_cookie_name)
    assert cookie2 is not None and cookie2 != cookie1

    # Rotate device 1 cookie -> gets cookie1_new
    client.cookies.set(settings.refresh_cookie_name, cookie1)
    rot = client.post("/api/v1/auth/refresh")
    assert rot.status_code == 200
    cookie1_new = rot.cookies.get(settings.refresh_cookie_name)
    assert cookie1_new is not None and cookie1_new != cookie1

    # Reusing already-rotated cookie1 triggers family revocation -> cookie1_new also becomes invalid
    client.cookies.set(settings.refresh_cookie_name, cookie1)
    reuse_resp = client.post("/api/v1/auth/refresh")
    assert reuse_resp.status_code == 401
    assert reuse_resp.json()["error"]["code"] == "REFRESH_TOKEN_INVALID"

    client.cookies.set(settings.refresh_cookie_name, cookie1_new)
    revoked_new = client.post("/api/v1/auth/refresh")
    assert revoked_new.status_code == 401

    # Device 2 remains unaffected and can still refresh, then logout revokes only device 2
    client.cookies.set(settings.refresh_cookie_name, cookie2)
    rot2 = client.post("/api/v1/auth/refresh")
    assert rot2.status_code == 200
    cookie2_new = rot2.cookies.get(settings.refresh_cookie_name)
    assert cookie2_new is not None

    client.cookies.set(settings.refresh_cookie_name, cookie2_new)
    out = client.post("/api/v1/auth/logout")
    assert out.status_code == 200

    client.cookies.set(settings.refresh_cookie_name, cookie2_new)
    after_out = client.post("/api/v1/auth/refresh")
    assert after_out.status_code == 401


def test_password_reset_revokes_all_refresh_sessions_ac43(
    client: TestClient,
    db_session: Session,
    mail_sender: InMemoryMailSender,
) -> None:
    settings = get_settings()
    verify_code = _register_and_activate(client, mail_sender, "dave@example.com", "OldPass123")

    # Open two refresh sessions
    l1 = client.post("/api/v1/auth/login", json={"email": "dave@example.com", "password": "OldPass123"})
    c1 = l1.cookies.get(settings.refresh_cookie_name)
    client.cookies.clear()
    l2 = client.post("/api/v1/auth/login", json={"email": "dave@example.com", "password": "OldPass123"})
    c2 = l2.cookies.get(settings.refresh_cookie_name)
    assert c1 and c2

    # VERIFY_EMAIL code cannot be used for reset-password
    bad_purpose = client.post(
        "/api/v1/auth/reset-password",
        json={"email": "dave@example.com", "code": verify_code, "new_password": "NewPass123"},
    )
    assert bad_purpose.status_code == 400
    assert bad_purpose.json()["error"]["code"] == "INVALID_VERIFICATION_TOKEN"

    # Request reset password
    forgot = client.post("/api/v1/auth/forgot-password", json={"email": "dave@example.com"})
    assert forgot.status_code == 202
    reset_code = _extract_code_from_mail(mail_sender.sent[-1].text_body)

    reset_resp = client.post(
        "/api/v1/auth/reset-password",
        json={"email": "dave@example.com", "code": reset_code, "new_password": "NewPass456"},
    )
    assert reset_resp.status_code == 200
    assert reset_resp.json()["revoked_sessions"] == 2

    # Reusing reset code fails
    reuse_reset = client.post(
        "/api/v1/auth/reset-password",
        json={"email": "dave@example.com", "code": reset_code, "new_password": "AnotherPass789"},
    )
    assert reuse_reset.status_code == 400

    # Both old refresh sessions are revoked
    for old_cookie in (c1, c2):
        client.cookies.set(settings.refresh_cookie_name, old_cookie)
        r = client.post("/api/v1/auth/refresh")
        assert r.status_code == 401

    # Old password fails; new password succeeds
    old_login = client.post(
        "/api/v1/auth/login",
        json={"email": "dave@example.com", "password": "OldPass123"},
    )
    assert old_login.status_code == 401

    new_login = client.post(
        "/api/v1/auth/login",
        json={"email": "dave@example.com", "password": "NewPass456"},
    )
    assert new_login.status_code == 200

    user = db_session.scalar(select(AppUser).where(AppUser.email == "dave@example.com"))
    assert user is not None
    active_sessions = db_session.scalars(
        select(AuthRefreshSession).where(
            AuthRefreshSession.user_id == user.id,
            AuthRefreshSession.revoked_at.is_(None),
        )
    ).all()
    assert len(active_sessions) == 1


def test_rate_limit_blocks_excessive_auth_requests(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    limit = get_settings().auth_forgot_password_rate_limit
    for _ in range(limit):
        resp = client.post("/api/v1/auth/forgot-password", json={"email": "rl@example.com"})
        assert resp.status_code == 202

    blocked = client.post("/api/v1/auth/forgot-password", json={"email": "rl@example.com"})
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "RATE_LIMITED"
    assert "Retry-After" in blocked.headers


def test_cross_user_isolation_and_protected_routes_ac02(
    client: TestClient,
    db_session: Session,
    mail_sender: InMemoryMailSender,
) -> None:
    _register_and_activate(client, mail_sender, "usera@example.com", "Password123")
    _register_and_activate(client, mail_sender, "userb@example.com", "Password123")

    # Protected routes reject unauthenticated requests
    assert client.get("/api/v1/workspace/summary").status_code == 401
    assert client.get("/api/v1/datasets").status_code == 401

    login_a = client.post(
        "/api/v1/auth/login",
        json={"email": "usera@example.com", "password": "Password123"},
    ).json()
    login_b = client.post(
        "/api/v1/auth/login",
        json={"email": "userb@example.com", "password": "Password123"},
    ).json()

    user_b = db_session.scalar(select(AppUser).where(AppUser.email == "userb@example.com"))
    assert user_b is not None
    task_b = BackgroundTask(
        id=uuid.uuid4(),
        owner_id=user_b.id,
        task_type="IMPORT_DATASET",
        status="RUNNING",
        progress=45,
        stage_message="Parsing workbook",
    )
    db_session.add(task_b)
    db_session.commit()

    # User B can read own task
    own_resp = client.get(
        f"/api/v1/tasks/{task_b.id}",
        headers={"Authorization": f"Bearer {login_b['access_token']}"},
    )
    assert own_resp.status_code == 200
    assert own_resp.json()["progress"] == 45

    # User A cannot read User B's task (404 without existence leakage)
    other_resp = client.get(
        f"/api/v1/tasks/{task_b.id}",
        headers={"Authorization": f"Bearer {login_a['access_token']}"},
    )
    assert other_resp.status_code == 404
    assert other_resp.json()["error"]["code"] == "NOT_FOUND"

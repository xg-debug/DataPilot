from __future__ import annotations

import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.storage import (
    InMemoryObjectStorage,
    MinioObjectStorage,
    build_owner_object_key,
    create_download_token,
    sanitize_filename,
)
from app.modules.identity.mailer import InMemoryMailSender


def _register_activate_and_login(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    email: str,
    password: str = "StrongPass123",
) -> str:
    reg = client.post("/api/v1/auth/register", json={"email": email, "password": password})
    assert reg.status_code == 202
    match = re.search(r"token=([^\s\"&]+)", mail_sender.sent[-1].text_body)
    assert match is not None
    token = unquote(match.group(1))
    ver = client.post("/api/v1/auth/verify-email", json={"verification_token": token})
    assert ver.status_code == 200
    login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200
    client.cookies.clear()
    return str(login.json()["access_token"])


def test_storage_upload_sign_download_and_delete_lifecycle(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    object_storage: InMemoryObjectStorage,
) -> None:
    token_a = _register_activate_and_login(client, mail_sender, "storage-a@example.com")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    upload = client.post(
        "/api/v1/storage/objects",
        headers=headers_a,
        data={"category": "exports"},
        files={"file": ("../../sales_report.csv", b"region,amount\nEast,100\n", "text/csv")},
    )
    assert upload.status_code == 201
    up_body = upload.json()
    object_key = up_body["object_key"]
    assert up_body["original_filename"] == "sales_report.csv"
    assert "/exports/" in object_key
    assert ".." not in object_key
    assert object_storage.object_exists(object_key)

    signed = client.post(
        "/api/v1/storage/objects/sign-download",
        headers=headers_a,
        json={"object_key": object_key, "expires_seconds": 60},
    )
    assert signed.status_code == 200
    download_url = signed.json()["download_url"]

    dl = client.get(download_url, headers=headers_a)
    assert dl.status_code == 200
    assert dl.content == b"region,amount\nEast,100\n"
    assert "attachment" in dl.headers["content-disposition"]
    assert dl.headers["cache-control"] == "private, no-store"

    deleted = client.delete(
        "/api/v1/storage/objects",
        headers=headers_a,
        params={"object_key": object_key},
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert not object_storage.object_exists(object_key)

    dl_after_delete = client.get(download_url, headers=headers_a)
    assert dl_after_delete.status_code == 404


def test_cross_user_download_denied_ac40(
    client: TestClient,
    mail_sender: InMemoryMailSender,
) -> None:
    token_a = _register_activate_and_login(client, mail_sender, "owner-a@example.com")
    token_b = _register_activate_and_login(client, mail_sender, "owner-b@example.com")

    headers_a = {"Authorization": f"Bearer {token_a}"}
    headers_b = {"Authorization": f"Bearer {token_b}"}

    # User B uploads a private export file and signs a download link
    up_b = client.post(
        "/api/v1/storage/objects",
        headers=headers_b,
        data={"category": "exports"},
        files={"file": ("secret_b.xlsx", b"PK\x03\x04secret", "application/octet-stream")},
    )
    assert up_b.status_code == 201
    key_b = up_b.json()["object_key"]

    sign_b = client.post(
        "/api/v1/storage/objects/sign-download",
        headers=headers_b,
        json={"object_key": key_b},
    )
    assert sign_b.status_code == 200
    download_url_b = sign_b.json()["download_url"]

    # Unauthenticated access is rejected with 401
    unauth = client.get(download_url_b)
    assert unauth.status_code == 401

    # User A obtains User B's download URL -> server strictly rejects with 403 FORBIDDEN (AC-40)
    cross_dl = client.get(download_url_b, headers=headers_a)
    assert cross_dl.status_code == 403
    assert cross_dl.json()["error"]["code"] == "FORBIDDEN"

    # User A cannot sign or delete User B's object key -> 404 without existence leak
    cross_sign = client.post(
        "/api/v1/storage/objects/sign-download",
        headers=headers_a,
        json={"object_key": key_b},
    )
    assert cross_sign.status_code == 404

    cross_del = client.delete(
        "/api/v1/storage/objects",
        headers=headers_a,
        params={"object_key": key_b},
    )
    assert cross_del.status_code == 404


def test_signed_download_expiry_and_validation_guards(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    object_storage: InMemoryObjectStorage,
) -> None:
    token_a = _register_activate_and_login(client, mail_sender, "exp-a@example.com")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    up = client.post(
        "/api/v1/storage/objects",
        headers=headers_a,
        files={"file": ("data.csv", b"a,b\n1,2\n", "text/csv")},
    )
    assert up.status_code == 201
    object_key = up.json()["object_key"]
    owner_id = uuid.UUID(object_key.split("/")[1])

    # Expired download token must be rejected
    expired_token, _ = create_download_token(
        owner_id=owner_id,
        object_key=object_key,
        filename="data.csv",
        expires_seconds=5,
        now=datetime.now(timezone.utc) - timedelta(seconds=60),
    )
    expired_resp = client.get("/api/v1/storage/download", headers=headers_a, params={"token": expired_token})
    assert expired_resp.status_code == 403
    assert expired_resp.json()["error"]["code"] == "TOKEN_EXPIRED"

    # Tampered token must be rejected
    tampered = client.get("/api/v1/storage/download", headers=headers_a, params={"token": "not-a-jwt"})
    assert tampered.status_code == 403
    assert tampered.json()["error"]["code"] == "INVALID_TOKEN"

    # TTL beyond export_url_ttl_seconds is rejected
    max_ttl = get_settings().export_url_ttl_seconds
    bad_ttl = client.post(
        "/api/v1/storage/objects/sign-download",
        headers=headers_a,
        json={"object_key": object_key, "expires_seconds": max_ttl + 10},
    )
    assert bad_ttl.status_code == 422

    # Path traversal key is rejected
    traversal = client.delete(
        "/api/v1/storage/objects",
        headers=headers_a,
        params={"object_key": f"users/{owner_id}/../other/secret.csv"},
    )
    assert traversal.status_code == 404

    assert sanitize_filename("../../etc/passwd") == "passwd"
    assert object_storage.object_exists(object_key)


def test_upload_rejects_oversized_or_empty_file(
    client: TestClient,
    mail_sender: InMemoryMailSender,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_a = _register_activate_and_login(client, mail_sender, "limit-a@example.com")
    headers_a = {"Authorization": f"Bearer {token_a}"}

    empty_resp = client.post(
        "/api/v1/storage/objects",
        headers=headers_a,
        files={"file": ("empty.csv", b"", "text/csv")},
    )
    assert empty_resp.status_code == 422

    monkeypatch.setattr(get_settings(), "upload_max_mb", 1)
    too_big = client.post(
        "/api/v1/storage/objects",
        headers=headers_a,
        files={"file": ("big.csv", b"x" * (1024 * 1024 + 10), "text/csv")},
    )
    assert too_big.status_code == 413
    assert too_big.json()["error"]["code"] == "RESOURCE_LIMIT_EXCEEDED"


@pytest.mark.skipif(
    os.environ.get("TEST_MINIO_INTEGRATION") != "1",
    reason="Set TEST_MINIO_INTEGRATION=1 to run against live MinIO container",
)
def test_live_minio_private_bucket_and_presigned_expiry() -> None:
    settings = get_settings()
    storage = MinioObjectStorage(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        bucket=settings.minio_bucket,
        secure=settings.minio_secure,
        max_url_ttl_seconds=settings.export_url_ttl_seconds,
    )
    storage.ensure_private_bucket()

    owner_id = uuid.uuid4()
    key = build_owner_object_key(owner_id, "exports", uuid.uuid4(), "live_check.csv")
    payload = b"id,metric\n1,42\n"
    meta = storage.put_object(key, payload, "text/csv", {"original_filename": "live_check.csv"})
    assert meta.size_bytes == len(payload)

    try:
        # Direct anonymous HTTP request to MinIO object must be denied (403)
        anon_url = f"http://{settings.minio_endpoint}/{settings.minio_bucket}/{key}"
        anon_resp = httpx.get(anon_url, timeout=5.0)
        assert anon_resp.status_code == 403

        # Presigned URL succeeds while valid, then returns 403 once expired
        presigned = storage.generate_presigned_download_url(key, expires_seconds=1)
        ok_resp = httpx.get(presigned, timeout=5.0)
        assert ok_resp.status_code == 200
        assert ok_resp.content == payload

        time.sleep(2.1)
        expired_resp = httpx.get(presigned, timeout=5.0)
        assert expired_resp.status_code == 403
    finally:
        storage.delete_object(key)
        assert not storage.object_exists(key)

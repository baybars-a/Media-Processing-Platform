from uuid import uuid4


def unique_email() -> str:
    return f"user-{uuid4().hex[:10]}@example.com"


def test_register_login_me(client) -> None:
    email = unique_email()

    r = client.post("/v1/auth/register", json={"email": email, "password": "s3cure-pass-123"})
    assert r.status_code == 201, r.text
    assert r.json()["email"] == email

    r = client.post("/v1/auth/login", json={"email": email, "password": "s3cure-pass-123"})
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]

    r = client.get("/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200
    assert r.json()["email"] == email


def test_duplicate_registration_conflicts(client) -> None:
    email = unique_email()
    payload = {"email": email, "password": "s3cure-pass-123"}
    assert client.post("/v1/auth/register", json=payload).status_code == 201
    r = client.post("/v1/auth/register", json=payload)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "email_already_registered"


def test_wrong_password_is_401_with_envelope(client) -> None:
    email = unique_email()
    client.post("/v1/auth/register", json={"email": email, "password": "s3cure-pass-123"})
    r = client.post("/v1/auth/login", json={"email": email, "password": "wrong-password-1"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "invalid_credentials"


def test_protected_route_requires_token(client) -> None:
    assert client.get("/v1/videos").status_code == 401


def test_health_endpoints(client) -> None:
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200, ready.text
    assert ready.json()["checks"] == {"database": True, "redis": True, "object_storage": True}

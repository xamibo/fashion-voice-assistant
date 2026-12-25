"""Shared test helpers."""
from fastapi.testclient import TestClient

from backend.main import app
from backend.services import auth

TEST_PASSWORD = "correct-horse-battery"


def staff_client(role="owner", username=None):
    """A TestClient signed in as a new staff member (cookie + CSRF header set)."""
    username = username or f"test-{role}"
    if not any(s["username"] == username for s in auth.list_staff()):
        auth.create_staff(username, TEST_PASSWORD, role)
    client = TestClient(app)
    response = client.post("/api/auth/staff/login", json={"username": username, "password": TEST_PASSWORD})
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return client

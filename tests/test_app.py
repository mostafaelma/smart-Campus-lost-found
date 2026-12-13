import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app as module


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(module, "DB_DIR", tmp_path)
    with module.app.app_context():
        module.init_db()
    return module.app.test_client()


def login(client, email, password):
    return client.post("/login", data={"email": email, "password": password}, follow_redirects=True)


def test_public_pages_and_matching(client):
    assert client.get("/").status_code == 200
    assert client.get("/browse?q=wallet").status_code == 200
    with module.app.app_context():
        lost = module.query("SELECT * FROM items WHERE type='LOST' LIMIT 1", one=True)
        matches = module.find_matches(lost)
    assert matches
    assert 0 <= matches[0][0] <= 100


def test_admin_route_requires_admin(client):
    response = client.get("/admin", follow_redirects=True)
    assert response.status_code == 200
    assert b"sign in" in response.data.lower() or b"welcome back" in response.data.lower()
    login(client, "student1@campus.com", "Student123!")
    response = client.get("/admin", follow_redirects=True)
    assert response.status_code == 200
    assert b"admin access is required" in response.data.lower()


def test_student_cannot_claim_own_found_item(client):
    login(client, "student2@campus.com", "Student123!")
    with module.app.app_context():
        found = module.query("SELECT id FROM items WHERE type='FOUND' AND user_id=(SELECT id FROM users WHERE email='student2@campus.com') LIMIT 1", one=True)
    response = client.post(f"/item/{found['id']}/claim", data={"message": "I can identify this item."}, follow_redirects=True)
    assert response.status_code == 200
    with module.app.app_context():
        count = module.query("SELECT COUNT(*) AS c FROM claims WHERE item_id=?", (found["id"],), one=True)["c"]
    assert count == 0
    assert b"cannot claim" in response.data.lower()


def test_login_and_report_creation(client):
    login(client, "student1@campus.com", "Student123!")
    response = client.post("/submit", data={
        "type": "LOST",
        "name": "Pytest campus keys",
        "description": "A small silver keyring with a blue loop for testing.",
        "category": "Keys",
        "location": "Library",
        "item_date": "2026-12-12",
    }, follow_redirects=True)
    assert response.status_code == 200
    with module.app.app_context():
        item = module.query("SELECT * FROM items WHERE name='Pytest campus keys'", one=True)
    assert item["status"] == "PENDING"
    assert b"in review" in response.data.lower()

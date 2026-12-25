"""End-to-end checks against a real PostgreSQL (started by the optional `pgserver` package).

Gemini and Apple are replaced by stand-ins; everything else is the real application: migrations,
models, rate limits, locks and cascades.
"""

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

pgserver = pytest.importorskip("pgserver")

import ai_client  # noqa: E402
import apns  # noqa: E402
import apple_auth  # noqa: E402
import config  # noqa: E402
import daily_tests  # noqa: E402
import db  # noqa: E402
import server  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
APPLE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
NONCE = "integration-test-nonce"
TABLES = ["accounts", "user_profiles", "ai_usage", "device_tokens", "generated_tests", "math_attempts", "notes", "note_folders", "voice_talks"]


def alembic(url, *arguments):
    environment = {**os.environ, "DATABASE_URL": url, "PYTHONPATH": str(ROOT / "backend")}
    return subprocess.run([sys.executable, "-m", "alembic", *arguments], cwd=ROOT, env=environment, capture_output=True, text=True)


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    instance = pgserver.get_server(tmp_path_factory.mktemp("pg"))
    url = instance.get_uri()
    result = alembic(url, "upgrade", "head")
    assert result.returncode == 0, result.stderr
    engine = create_engine(url.replace("postgresql://", "postgresql+psycopg://", 1))
    yield url, engine
    engine.dispose()
    instance.cleanup()


@pytest.fixture()
def client(database, monkeypatch):
    from starlette.testclient import TestClient

    url, engine = database
    monkeypatch.setattr(config, "DATABASE_URL", url)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=engine, expire_on_commit=False))
    public_jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(APPLE_KEY.public_key()))
    monkeypatch.setattr(apple_auth, "apple_public_keys", lambda force=False: {"k": public_jwk})
    with TestClient(server.app) as test_client:
        yield test_client


def apple_token(subject, email=None):
    claims = {"iss": apple_auth.APPLE_ISSUER, "aud": config.APPLE_BUNDLE_ID, "sub": subject, "iat": int(time.time()), "exp": int(time.time()) + 600,
              "nonce": hashlib.sha256(NONCE.encode()).hexdigest()}
    if email:
        claims.update(email=email, email_verified="true")
    return jwt.encode(claims, APPLE_KEY, algorithm="RS256", headers={"kid": "k"})


def sign_in(client, subject, email=None, ip="10.1.0.1"):
    response = client.post("/api/v1/auth/apple", json={"identityToken": apple_token(subject, email), "nonce": NONCE}, headers={"X-Real-IP": ip})
    assert response.status_code == 200, response.text
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def gemini_reply(payload):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}, "finishReason": "STOP"}], "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 20}}


def count(engine, table, where="true"):
    with engine.connect() as connection:
        return connection.execute(text(f"select count(*) from {table} where {where}")).scalar_one()


def swift_seconds(moment):
    return moment.timestamp() - daily_tests.SWIFT_REFERENCE_EPOCH


def snapshot_with_exam(days_ahead=1, cards=5):
    when = datetime.now(timezone.utc) + timedelta(days=days_ahead)
    deck = {"id": "D1", "name": "Bio", "cards": [{"id": f"C{i}", "question": f"Q{i}", "answer": f"A{i}"} for i in range(cards)]}
    return {"schemaVersion": 1, "decks": [deck], "vocabulary": [], "calendarEntries": [{"id": "E1", "title": "Bio-Klausur", "date": swift_seconds(when), "deckID": "D1"}]}


def test_migrations_match_the_models_and_can_be_reversed(database):
    url, _ = database
    drift = alembic(url, "check")
    assert drift.returncode == 0, drift.stdout + drift.stderr
    scratch = pgserver.get_server(Path(url.split("host=")[1]).parent / "scratch")
    try:
        for step in (("upgrade", "head"), ("downgrade", "base"), ("upgrade", "head")):
            result = alembic(scratch.get_uri(), *step)
            assert result.returncode == 0, f"{step}: {result.stderr}"
    finally:
        scratch.cleanup()


def test_health_reports_the_database(client):
    assert client.get("/api/health").json() == {"ok": True, "service": "word-express-api", "database": "ok"}


def test_apple_sign_in_creates_one_account_and_reuses_it(client, database):
    _, engine = database
    first = sign_in(client, "apple-user-1", "one@example.com")
    again = sign_in(client, "apple-user-1", "one@example.com")
    assert count(engine, "accounts", "apple_sub = 'apple-user-1'") == 1
    overview = client.get("/api/v1/account", headers=again).json()
    assert overview["email"] == "one@example.com" and overview["plan"] == "free" and overview["serverPush"] is False
    assert overview["ai"] == {"usedToday": 0, "dailyLimit": config.AI_DAILY_REQUEST_LIMIT, "unlimited": False}
    assert client.get("/api/v1/account", headers=first).status_code == 200


def test_hidden_email_account_reports_no_address(client):
    headers = sign_in(client, "apple-hidden")
    assert client.get("/api/v1/account", headers=headers).json()["email"] is None


def test_tampered_apple_token_is_refused(client):
    token = apple_token("apple-user-x") + "x"
    response = client.post("/api/v1/auth/apple", json={"identityToken": token, "nonce": NONCE}, headers={"X-Real-IP": "10.1.0.9"})
    assert response.status_code == 401


def test_sync_roundtrip_and_revision_conflict(client):
    headers = sign_in(client, "apple-sync")
    assert client.get("/api/v1/profile", headers=headers).json() == {"profile": None, "revision": 0}
    document = snapshot_with_exam()
    assert client.put("/api/v1/profile", json={"profile": document}, headers=headers).status_code == 428
    saved = client.put("/api/v1/profile", json={"profile": document}, headers={**headers, "If-Match": '"0"'})
    assert saved.status_code == 200 and saved.json() == {"revision": 1}
    stale = client.put("/api/v1/profile", json={"profile": document}, headers={**headers, "If-Match": '"0"'})
    assert stale.status_code == 409 and stale.headers["ETag"] == '"1"'
    fetched = client.get("/api/v1/profile", headers=headers).json()
    assert fetched["revision"] == 1 and fetched["profile"]["decks"][0]["name"] == "Bio"
    assert client.put("/api/v1/profile", json={"profile": {"decks": []}}, headers={**headers, "If-Match": '"1"'}).status_code == 422


def test_accounts_cannot_read_each_others_data(client):
    owner = sign_in(client, "apple-owner")
    other = sign_in(client, "apple-other")
    client.put("/api/v1/profile", json={"profile": snapshot_with_exam()}, headers={**owner, "If-Match": '"0"'})
    assert client.get("/api/v1/profile", headers=other).json()["profile"] is None
    assert client.get("/api/v1/profile").status_code == 401


def test_ai_request_is_counted_and_failures_are_not(client, database, monkeypatch):
    _, engine = database
    headers = sign_in(client, "apple-ai")
    body = {"cards": [{"question": "Q", "answer": "A"}], "language": "Deutsch"}
    monkeypatch.setattr(ai_client, "call_gemini", lambda parts, schema: (gemini_reply({"summary": "kurz"}), "primary-flash-lite"))
    assert client.post("/api/summary", json=body, headers=headers).json() == {"summary": "kurz"}
    assert client.get("/api/v1/account", headers=headers).json()["ai"]["usedToday"] == 1

    def unavailable(parts, schema):
        raise HTTPException(status_code=503, detail="AI service is temporarily unavailable")

    monkeypatch.setattr(ai_client, "call_gemini", unavailable)
    assert client.post("/api/summary", json=body, headers=headers).status_code == 503
    assert client.get("/api/v1/account", headers=headers).json()["ai"]["usedToday"] == 1
    assert count(engine, "ai_usage", "state = 'failed' and actual_cost = 0") == 1


def test_daily_limit_blocks_further_requests_but_not_the_operator(client, monkeypatch):
    monkeypatch.setattr(config, "AI_DAILY_REQUEST_LIMIT", 1)
    monkeypatch.setattr(ai_client, "call_gemini", lambda parts, schema: (gemini_reply({"summary": "ok"}), "primary-flash-lite"))
    body = {"cards": [{"question": "Q", "answer": "A"}]}
    limited = sign_in(client, "apple-limited", "limited@example.com")
    assert client.post("/api/summary", json=body, headers=limited).status_code == 200
    refused = client.post("/api/summary", json=body, headers=limited)
    assert refused.status_code == 429 and "Daily" in refused.json()["detail"]
    monkeypatch.setattr(config, "AI_UNLIMITED_ACCOUNT_EMAIL", "admin@example.com")
    operator = sign_in(client, "apple-admin", "admin@example.com")
    assert [client.post("/api/summary", json=body, headers=operator).status_code for _ in range(3)] == [200, 200, 200]
    assert client.get("/api/v1/account", headers=operator).json()["ai"]["unlimited"] is True


def test_global_daily_ceiling_applies_to_everyone_else(client, monkeypatch):
    monkeypatch.setattr(config, "AI_GLOBAL_DAILY_REQUEST_LIMIT", 1)
    headers = sign_in(client, "apple-late")
    response = client.post("/api/summary", json={"cards": [{"question": "Q", "answer": "A"}]}, headers=headers)
    assert response.status_code == 429 and "capacity" in response.json()["detail"]


def test_daily_test_is_checked_first_written_once_and_then_served_from_storage(client, database, monkeypatch):
    _, engine = database
    headers = sign_in(client, "apple-tests")
    calls = []

    def write_test(parts, schema):
        calls.append(parts[0]["text"])
        return gemini_reply({"cards": [{"question": f"Neu {i}?", "answer": f"Antwort {i}"} for i in range(8)]}), "primary-flash-lite"

    monkeypatch.setattr(ai_client, "call_gemini", write_test)
    today = datetime.now(timezone.utc).date()
    cards = [{"question": f"Q{i}", "answer": f"A{i}"} for i in range(6)]
    request = {"kind": "exam", "reference": "E1", "localDay": today.isoformat(), "examDay": (today + timedelta(days=2)).isoformat(), "title": "Bio-Klausur", "cards": cards}

    too_far = client.post("/api/v1/tests", json={**request, "examDay": (today + timedelta(days=9)).isoformat()}, headers=headers)
    not_hard = client.post("/api/v1/tests", json={**request, "kind": "weak", "reference": ""}, headers=headers)
    wrong_day = client.post("/api/v1/tests", json={**request, "localDay": (today + timedelta(days=5)).isoformat()}, headers=headers)
    assert (too_far.status_code, not_hard.status_code, wrong_day.status_code) == (409, 409, 422)
    assert calls == [] and client.get("/api/v1/account", headers=headers).json()["ai"]["usedToday"] == 0

    first = client.post("/api/v1/tests", json=request, headers=headers).json()
    second = client.post("/api/v1/tests", json=request, headers=headers).json()
    assert first["cached"] is False and len(first["questions"]) == 6 and "Bio-Klausur" in calls[0]
    assert second["cached"] is True and second["questions"] == first["questions"] and len(calls) == 1
    assert client.get("/api/v1/account", headers=headers).json()["ai"]["usedToday"] == 1
    assert count(engine, "generated_tests") == 1


def test_quiz_is_written_from_the_learners_items_and_checked(client, monkeypatch):
    headers = sign_in(client, "apple-quiz", ip="10.1.0.42")  # eigene IP: Anmelde-Limit pro IP
    prompts = []

    def write_quiz(parts, schema):
        prompts.append(parts[0]["text"])
        good = [{"question": f"Was heißt w{i}?", "options": [f"t{i}", "x", "y", "z"], "correct": 0, "explanation": "so", "source": i} for i in range(5)]
        broken = {"question": "kaputt", "options": ["a", "b"], "correct": 0, "explanation": ""}
        return gemini_reply({"questions": good + [broken]}), "primary-flash-lite"

    monkeypatch.setattr(ai_client, "call_gemini", write_quiz)
    items = [{"front": f"w{i}", "back": f"t{i}"} for i in range(6)]
    body = {"source": "vocabulary", "focus": "grammar", "title": "Unit 1", "count": 5, "sourceLanguage": "Deutsch", "targetLanguage": "Englisch", "items": items}
    response = client.post("/api/v1/quiz", json=body, headers=headers)
    assert response.status_code == 200, response.text
    questions = response.json()["questions"]
    assert len(questions) == 5 and all(q["options"][q["correct"]] == f"t{q['source']}" for q in questions)
    assert "grammar" in prompts[0] and "Unit 1" in prompts[0] and "0. w0 — t0" in prompts[0]
    assert "exactly one question for each numbered item" not in prompts[0]  # 6 Einträge, 5 Fragen

    client.post("/api/v1/quiz", json={**body, "items": items[:5], "distractors": [{"front": "andere", "back": "other"}]}, headers=headers)
    assert "exactly one question for each numbered item" in prompts[1] and "ONLY as material for plausible wrong options" in prompts[1]
    assert "- andere — other" in prompts[1]

    monkeypatch.setattr(ai_client, "call_gemini", lambda parts, schema: (gemini_reply({"questions": []}), "primary-flash-lite"))
    assert client.post("/api/v1/quiz", json=body, headers=headers).status_code == 502

    # Abgeschnittene Antwort: einmal still neu fragen statt eines Fehlers.
    replies = [({"candidates": [{"finishReason": "MAX_TOKENS", "content": {"parts": [{"text": "{"}]}}]}, "primary-flash-lite")]
    monkeypatch.setattr(ai_client, "call_gemini", lambda parts, schema: replies.pop() if replies else write_quiz(parts, schema))
    assert client.post("/api/v1/quiz", json=body, headers=headers).status_code == 200 and not replies
    monkeypatch.setattr(ai_client, "call_gemini", write_quiz)
    assert client.post("/api/v1/quiz", json={**body, "items": items[:2]}, headers=headers).status_code == 422
    assert client.post("/api/v1/quiz", json={**body, "source": "pdf"}, headers=headers).status_code == 422


def test_push_job_is_closed_without_secret_and_notifies_each_account_once(client, database, monkeypatch):
    _, engine = database
    headers = sign_in(client, "apple-push")
    client.put("/api/v1/profile", json={"profile": snapshot_with_exam()}, headers={**headers, "If-Match": '"0"'})
    token = "ab" * 32
    assert client.put("/api/v1/devices", json={"token": token.upper(), "environment": "sandbox", "language": "en"}, headers=headers).status_code == 204
    assert client.put("/api/v1/devices", json={"token": token, "environment": "sandbox", "language": "en"}, headers=headers).status_code == 204
    assert count(engine, "device_tokens", f"token = '{token}'") == 1

    assert client.post("/api/internal/daily-tests").status_code == 404
    monkeypatch.setattr(config, "JOB_SECRET", "s" * 40)
    assert client.post("/api/internal/daily-tests", headers={"X-Job-Secret": "wrong"}).status_code == 404
    job = {"X-Job-Secret": "s" * 40}
    assert client.post("/api/internal/daily-tests", headers=job).status_code == 503

    sent = []

    class FakeClient:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(apns, "configured", lambda: True)
    monkeypatch.setattr(apns, "open_client", lambda: FakeClient())
    monkeypatch.setattr(apns, "send", lambda http, device, environment, title, body, kind: sent.append((device, environment, body, kind)) or 200)
    assert client.get("/api/v1/account", headers=headers).json()["serverPush"] is True
    first = client.post("/api/internal/daily-tests", headers=job).json()
    second = client.post("/api/internal/daily-tests", headers=job).json()
    assert first["sent"] == 1 and second["sent"] == 0
    assert sent == [(token, "sandbox", "Your test for “Bio-Klausur” is ready.", "exam")]

    assert client.request("DELETE", "/api/v1/devices", json={"token": token}, headers=headers).status_code == 204
    assert count(engine, "device_tokens", f"token = '{token}'") == 0


def test_login_attempts_are_rate_limited_per_address(client):
    attempt = {"email": "nobody@example.com", "password": "wrong-password"}
    statuses = [client.post("/api/v1/auth/login", json=attempt, headers={"X-Real-IP": "10.9.9.9"}).status_code for _ in range(12)]
    assert statuses[:8] == [401] * 8 and statuses[-1] == 429
    assert client.post("/api/v1/auth/login", json=attempt, headers={"X-Real-IP": "10.9.9.10"}).status_code == 401


def test_logout_ends_the_session(client):
    headers = sign_in(client, "apple-logout")
    assert client.post("/api/v1/auth/logout", headers=headers).status_code == 204
    assert client.get("/api/v1/account", headers=headers).status_code == 401


def test_deleting_an_account_removes_every_trace(client, database, monkeypatch):
    _, engine = database
    headers = sign_in(client, "apple-delete", "delete@example.com")
    monkeypatch.setattr(ai_client, "call_gemini", lambda parts, schema: (gemini_reply({"summary": "x"}), "primary-flash-lite"))
    client.put("/api/v1/profile", json={"profile": snapshot_with_exam()}, headers={**headers, "If-Match": '"0"'})
    client.post("/api/summary", json={"cards": [{"question": "Q", "answer": "A"}]}, headers=headers)
    client.put("/api/v1/devices", json={"token": "cd" * 32}, headers=headers)
    with engine.connect() as connection:
        account_id = connection.execute(text("select id from accounts where apple_sub = 'apple-delete'")).scalar_one()
    owned = f"account_id = '{account_id}'"
    assert all(count(engine, table, owned) == 1 for table in ("user_profiles", "ai_usage", "device_tokens"))

    assert client.request("DELETE", "/api/v1/account", headers=headers).status_code == 204
    assert count(engine, "accounts", f"id = '{account_id}'") == 0
    assert all(count(engine, table, owned) == 0 for table in TABLES[1:])
    assert client.get("/api/v1/account", headers=headers).status_code == 401
    # Signing in again starts from nothing.
    fresh = sign_in(client, "apple-delete", "delete@example.com")
    assert client.get("/api/v1/profile", headers=fresh).json() == {"profile": None, "revision": 0}


def test_math_task_adapts_and_check_records_strengths(client, database, monkeypatch):
    _, engine = database
    headers = sign_in(client, "apple-math")
    prompts = []

    def fake(parts, schema, temperature=None):
        prompts.append(parts[0]["text"])
        if "correct" in schema["properties"]:
            return gemini_reply({"correct": False, "score": 0.5, "feedback": "Fast", "firstErrorStep": 2, "mistakeSkill": "Vorzeichen"}), "primary-flash-lite"
        return gemini_reply({"question": "Löse $2x + 3 = 7$", "formula": "$2x + 3 = 7$", "hint": "Erst subtrahieren",
                             "steps": [{"explanation": "3 abziehen", "formula": "2x = 4"}, {"explanation": "durch 2 teilen", "formula": "$x = 2$"}, "nur Text"],
                             "finalAnswer": "$x = 2$"}), "primary-flash-lite"

    monkeypatch.setattr(ai_client, "call_gemini", fake)
    base = {"level": "middle", "topic": "linear_equations", "topicName": "Lineare Gleichungen"}
    task = client.post("/api/v1/math/task", json=base, headers=headers).json()
    assert task["difficulty"] == 2 and task["finalAnswer"] == "x = 2" and "Difficulty 2" in prompts[-1]
    assert task["formula"] == "2x + 3 = 7" and task["steps"][1] == {"explanation": "durch 2 teilen", "formula": "x = 2"}
    assert task["steps"][2] == {"explanation": "nur Text", "formula": ""}
    assert task["solutionSteps"][0] == "3 abziehen $2x = 4$"  # ältere App-Versionen

    check = {**base, "difficulty": 2, "question": task["question"], "referenceSteps": task["solutionSteps"], "referenceAnswer": "x = 2", "steps": ["2x = 10", "x = 5"], "answer": "x = 5"}
    result = client.post("/api/v1/math/check", json=check, headers=headers).json()
    assert result["correct"] is False and result["firstErrorStep"] == 2 and result["topic"]["attempts"] == 1
    assert count(engine, "math_attempts", "mistake_skill = 'Vorzeichen'") == 1

    client.post("/api/v1/math/task", json=base, headers=headers)
    assert "Vorzeichen" in prompts[-1]
    profile = client.get("/api/v1/math/profile", headers=headers).json()
    assert profile["topics"]["linear_equations"]["attempts"] == 1

    assert client.post("/api/v1/math/task", json={**base, "topic": "Bad Topic!"}, headers=headers).status_code == 422


def note(note_id, title, updated, **extra):
    return {"id": note_id, "title": title, "richData": "eyJ2IjoyfQ==", "plainText": title, "colorIndex": 1, "isPinned": False,
            "createdAt": "2026-11-01T10:00:00Z", "updatedAt": updated, **extra}


def test_notes_sync_between_two_devices(client):
    headers = sign_in(client, "apple-notes")
    folder_id, first_id, second_id = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222", "33333333-3333-3333-3333-333333333333"

    # Device A uploads a folder and two notes.
    a = client.post("/api/v1/notes/sync", headers=headers, json={
        "folders": [{"id": folder_id, "name": "Bio", "createdAt": "2026-11-01T10:00:00Z"}],
        "notes": [note(first_id, "Zelle", "2026-11-01T10:00:00Z", folderID=folder_id), note(second_id, "Osmose", "2026-11-01T10:00:00Z")],
    })
    assert a.status_code == 200, a.text
    cursor_a = a.json()["cursor"]

    # Device B starts from nothing and receives both notes with their folder.
    b = client.post("/api/v1/notes/sync", headers=headers, json={}).json()
    assert sorted(n["title"] for n in b["notes"]) == ["Osmose", "Zelle"]
    assert b["folders"] == [{"id": folder_id, "name": "Bio", "createdAt": "2026-11-01T10:00:00Z", "parentID": None, "kind": None}]
    assert next(n for n in b["notes"] if n["id"] == first_id)["folderID"] == folder_id

    # B edits "Zelle" later and deletes "Osmose" for good.
    client.post("/api/v1/notes/sync", headers=headers, json={
        "cursor": b["cursor"], "notes": [note(first_id, "Zelle (neu)", "2026-11-02T10:00:00Z")], "removedNotes": [second_id],
    })
    # A sends an older edit of "Zelle": the newer one from B wins, and A learns about both changes.
    a2 = client.post("/api/v1/notes/sync", headers=headers, json={
        "cursor": cursor_a, "notes": [note(first_id, "Zelle (alt)", "2026-11-01T12:00:00Z")],
    }).json()
    by_id = {n["id"]: n for n in a2["notes"]}
    assert by_id[first_id]["title"] == "Zelle (neu)"
    assert by_id[second_id] == {"id": second_id, "removed": True}
    # A deleted note cannot come back through an old upload.
    client.post("/api/v1/notes/sync", headers=headers, json={"notes": [note(second_id, "Osmose", "2026-11-05T10:00:00Z")]})
    fresh = client.post("/api/v1/notes/sync", headers=headers, json={}).json()
    assert [n["title"] for n in fresh["notes"]] == ["Zelle (neu)"]

    # Nothing new since the last cursor, and other accounts see nothing.
    assert client.post("/api/v1/notes/sync", headers=headers, json={"cursor": fresh["cursor"]}).json()["notes"] == []
    other = sign_in(client, "apple-notes-other")
    assert client.post("/api/v1/notes/sync", headers=other, json={}).json()["notes"] == []

    # Gespeicherte Begriffe: eigener Abgleich, gleiche Regeln (neuere Bearbeitung gewinnt, Löschen bleibt gelöscht).
    term_a, term_b = "44444444-4444-4444-4444-444444444444", "55555555-5555-5555-5555-555555555555"
    t = client.post("/api/v1/notes/terms/sync", headers=headers, json={"terms": [
        {"id": term_a, "word": " Osmose ", "source": "Biologie der Zelle", "createdAt": "2026-12-01T10:00:00Z", "updatedAt": "2026-12-01T10:00:00Z"},
        {"id": term_b, "word": "domain", "source": "  ", "createdAt": "2026-12-01T10:00:00Z", "updatedAt": "2026-12-01T10:00:00Z"},
    ]})
    assert t.status_code == 200, t.text
    by_word = {row["word"]: row for row in t.json()["terms"]}
    assert by_word["Osmose"]["source"] == "Biologie der Zelle" and by_word["domain"]["source"] is None
    # Older edit loses, newer edit (moved to another book) wins; then a delete reaches the other device.
    client.post("/api/v1/notes/terms/sync", headers=headers, json={"terms": [
        {"id": term_a, "word": "Osmose", "source": "Alt", "createdAt": "2026-12-01T10:00:00Z", "updatedAt": "2026-11-30T10:00:00Z"}]})
    moved = client.post("/api/v1/notes/terms/sync", headers=headers, json={"terms": [
        {"id": term_a, "word": "Osmose", "source": "Zellbiologie", "createdAt": "2026-12-01T10:00:00Z", "updatedAt": "2026-12-02T10:00:00Z"}]}).json()
    deleted = client.post("/api/v1/notes/terms/sync", headers=headers, json={"cursor": moved["cursor"], "removedTerms": [term_b]}).json()
    assert deleted["terms"] == [{"id": term_b, "removed": True}]
    assert [(r["word"], r["source"]) for r in client.post("/api/v1/notes/terms/sync", headers=headers, json={}).json()["terms"]] == [("Osmose", "Zellbiologie")]
    assert client.post("/api/v1/notes/terms/sync", headers=other, json={}).json()["terms"] == []
    assert client.post("/api/v1/notes/terms/sync", headers=headers, json={"terms": [{"id": term_a, "word": "", "createdAt": "2026-12-01T10:00:00Z", "updatedAt": "2026-12-03T10:00:00Z"}]}).status_code == 422


def test_note_subfolders_keep_their_parent(client):
    headers = sign_in(client, "apple-notes-subfolders")
    subject, topic = "55555555-5555-5555-5555-555555555555", "66666666-6666-6666-6666-666666666666"
    client.post("/api/v1/notes/sync", headers=headers, json={"folders": [
        {"id": subject, "name": "Bio", "createdAt": "2026-11-01T10:00:00Z"},
        {"id": topic, "name": "Zelle", "parentID": subject, "createdAt": "2026-11-01T10:00:00Z"},
        # A folder pointing at itself is stored without a parent.
        {"id": "77777777-7777-7777-7777-777777777777", "name": "Kaputt", "parentID": "77777777-7777-7777-7777-777777777777", "createdAt": "2026-11-01T10:00:00Z"},
    ]})
    folders = {f["name"]: f for f in client.post("/api/v1/notes/sync", headers=headers, json={}).json()["folders"]}
    assert folders["Zelle"]["parentID"] == subject
    assert folders["Bio"]["parentID"] is None
    assert folders["Kaputt"]["parentID"] is None
    assert folders["Bio"]["kind"] is None

    # Notebooks keep their kind.
    notebook = "88888888-8888-8888-8888-888888888888"
    client.post("/api/v1/notes/sync", headers=headers, json={"folders": [
        {"id": notebook, "name": "Urlaub 2027", "kind": "notebook", "createdAt": "2026-11-01T10:00:00Z"},
    ]})
    # An older app version renames it without knowing the field: it stays a notebook.
    client.post("/api/v1/notes/sync", headers=headers, json={"folders": [
        {"id": notebook, "name": "Urlaub 2027 Italien", "createdAt": "2026-11-01T10:00:00Z"},
    ]})
    folders = {f["id"]: f for f in client.post("/api/v1/notes/sync", headers=headers, json={}).json()["folders"]}
    assert (folders[notebook]["name"], folders[notebook]["kind"]) == ("Urlaub 2027 Italien", "notebook")


def test_notes_sync_rejects_bad_input(client):
    headers = sign_in(client, "apple-notes-bad")
    assert client.post("/api/v1/notes/sync", json={}).status_code == 401
    bad = note("44444444-4444-4444-4444-444444444444", "x", "2026-11-01T10:00:00Z", richData="@@not base64@@")
    assert client.post("/api/v1/notes/sync", headers=headers, json={"notes": [bad]}).status_code == 400
    assert client.post("/api/v1/notes/sync", headers=headers, json={"cursor": "gestern"}).status_code == 400
    assert client.post("/api/v1/notes/sync", headers=headers, json={"unknown": 1}).status_code == 422


def test_cards_from_a_pdf_are_all_taken_over_not_invented(client, monkeypatch):
    headers = sign_in(client, "apple-pdf-cards", ip="10.1.0.43")
    prompts = []

    def copy_cards(parts, schema):
        prompts.append(parts[0]["text"])
        done = "Bereits" in parts[0]["text"] or "already taken over" in parts[0]["text"]
        cards = [] if done else [{"question": f"Frage {i}?", "answer": f"Antwort {i}"} for i in range(25)]
        return gemini_reply({"cards": cards}), "primary-flash-lite"

    monkeypatch.setattr(ai_client, "call_gemini", copy_cards)
    body = {"message": "Füge alle Karten aus der PDF dem Deck Bio hinzu", "decks": ["Bio"], "language": "German", "mode": "automatic",
            "sourceLanguage": "Deutsch", "targetLanguage": "Englisch", "vocabularyFolders": [], "documentText": "Frage 0? Antwort 0 …", "documentName": "karten.pdf"}
    first = client.post("/api/agent-plan", json=body, headers=headers)
    assert first.status_code == 200, first.text
    action = first.json()["actions"][0]
    assert action["deckName"] == "Bio" and len(action["cards"]) == 25
    assert "take over EVERY" in prompts[0] and "exactly 10" not in prompts[0]

    rest = client.post("/api/agent-plan", json={**body, "excludeTerms": ["Frage 0?"]}, headers=headers).json()
    assert rest["actions"] == [] and "already taken over" in prompts[1]

    generated = client.post("/api/generate-cards", json={"text": "Frage 1? Antwort 1", "excludeQuestions": ["Frage 0?"]}, headers=headers)
    assert generated.status_code == 200 and "Frage 0?" in prompts[2]


def test_pdf_cards_into_a_new_deck_use_the_fixed_route(client, monkeypatch):
    headers = sign_in(client, "apple-pdf-newdeck", ip="10.1.0.44")
    monkeypatch.setattr(ai_client, "call_gemini", lambda parts, schema: (gemini_reply({"cards": [{"question": f"F{i}?", "answer": f"A{i}"} for i in range(35)]}), "primary-flash-lite"))
    body = {"message": "Übernimm alle Karten aus der PDF in ein neues Deck Zellbiologie", "decks": ["Bio"], "language": "German", "mode": "automatic",
            "sourceLanguage": "Deutsch", "targetLanguage": "Englisch", "vocabularyFolders": [], "documentText": "F0? A0 …", "documentName": "karten.pdf"}
    plan = client.post("/api/agent-plan", json=body, headers=headers).json()
    assert [(a["type"], a["deckName"], len(a.get("cards") or [])) for a in plan["actions"]] == [("create_deck", "Zellbiologie", 0), ("create_cards", "Zellbiologie", 35)]
    more = client.post("/api/agent-plan", json={**body, "excludeTerms": ["F0?"]}, headers=headers).json()
    assert [a["type"] for a in more["actions"]] == ["create_cards"]  # beim Weiterfragen kein zweites create_deck


def test_an_empty_plan_with_attachment_is_asked_again(client, monkeypatch):
    headers = sign_in(client, "apple-pdf-retry", ip="10.1.0.45")
    replies = iter([{"reply": "Ich schlage vor …", "actions": []},
                    {"reply": "ok", "actions": [{"type": "create_cards", "deckName": "Bio", "cards": [{"question": "Q", "answer": "A"}]}]}])
    monkeypatch.setattr(ai_client, "call_gemini", lambda parts, schema: (gemini_reply(next(replies)), "primary-flash-lite"))
    body = {"message": "Was steht in der PDF? Mach was Sinnvolles daraus", "decks": ["Bio"], "language": "German", "mode": "automatic",
            "sourceLanguage": "Deutsch", "targetLanguage": "Englisch", "vocabularyFolders": [], "documentText": "Text", "documentName": "x.pdf"}
    plan = client.post("/api/agent-plan", json=body, headers=headers).json()
    assert [a["type"] for a in plan["actions"]] == ["create_cards"]


def test_terms_from_a_pdf_keep_only_foreign_words_when_asked(client, monkeypatch):
    headers = sign_in(client, "apple-pdf-terms", ip="10.1.0.46")
    seen = {}

    def glossary(parts, schema, temperature=None):
        seen["temperature"], seen["prompt"] = temperature, parts[0]["text"]
        return gemini_reply({"terms": [
            {"term": "Proteine", "foreign": True, "definition": "Eiweiße"},
            {"term": "Stoffwechsel", "foreign": False, "definition": "Umsatz von Stoffen"},
            {"term": "Vitamin A, D, E, K", "foreign": True, "definition": "fettlöslich"},
            {"term": "Calcium", "foreign": True, "definition": "Mineralstoff"},
            {"term": "proteine", "foreign": True, "definition": "doppelt"},
        ]}), "primary-flash-lite"

    monkeypatch.setattr(ai_client, "call_gemini", glossary)
    body = {"message": "Such dir aus der PDF Biologie Fremdbegriffe heraus und füge sie im Ordner Biologie (Begriffe) hinzu.", "decks": [],
            "language": "German", "mode": "automatic", "sourceLanguage": "Deutsch", "targetLanguage": "Englisch", "vocabularyFolders": [],
            "termSubjects": ["Biologie (3)"], "documentText": "…", "documentName": "bio.pdf"}
    plan = client.post("/api/agent-plan", json=body, headers=headers).json()
    action = plan["actions"][0]
    assert (action["type"], action["subjectName"]) == ("add_terms", "Biologie")
    assert [entry["term"] for entry in action["termEntries"]] == ["Proteine", "Calcium"]
    assert seen["temperature"] == 0.1 and "WHOLE material" in seen["prompt"]

    plain = client.post("/api/agent-plan", json={**body, "message": "Zieh die Fachbegriffe aus der PDF ins Fach Chemie"}, headers=headers).json()
    assert plain["actions"][0]["type"] == "create_term_subject" and len(plain["actions"][0]["termEntries"]) == 3


def speak(client, headers, text="tomato", language="en-GB", voice="Leda"):
    return client.post("/api/v1/speech", json={"text": text, "language": language, "voice": voice}, headers=headers)


@pytest.fixture()
def voices(database, monkeypatch):
    import speech

    calls = []

    def stand_in(text_value, language, voice):
        calls.append((text_value, language, voice))
        return b"ID3" + text_value.encode(), len(speech.repeated(text_value))

    with database[1].begin() as connection:
        connection.execute(text("truncate speech_clips, speech_usage, rate_limit_buckets"))
    monkeypatch.setattr(config, "GOOGLE_TTS_CREDENTIALS", "{}")
    monkeypatch.setattr(speech, "synthesize", stand_in)
    return calls


def test_a_word_is_generated_once_and_shared_between_accounts(client, database, voices):
    first, second = sign_in(client, "speech-1", ip="10.9.0.1"), sign_in(client, "speech-2", ip="10.9.0.2")
    response = speak(client, first)
    assert response.status_code == 200 and response.content == b"ID3tomato" and response.headers["content-type"] == "audio/mpeg"
    assert speak(client, second, text="  tomato ").content == b"ID3tomato"
    assert voices == [("tomato", "en-GB", "Leda")]
    speak(client, first, language="en-US")
    speak(client, first, voice="Achird")
    speak(client, first, text="番茄", language="zh-CN")
    assert voices[1:] == [("tomato", "en-US", "Leda"), ("tomato", "en-GB", "Achird"), ("番茄", "cmn-CN", "Leda")]


def test_russian_uses_voices_that_google_offers(client, voices):
    headers = sign_in(client, "speech-ru", ip="10.9.0.9")
    for voice in ("Achernar", "Leda", "Achird"):
        assert speak(client, headers, text="помидор", language="ru-RU", voice=voice).status_code == 200
    assert voices == [("помидор", "ru-RU", "Aoede"), ("помидор", "ru-RU", "Leda"), ("помидор", "ru-RU", "Puck")]


def test_speech_rejects_strangers_and_unknown_input(client, voices):
    headers = sign_in(client, "speech-3", ip="10.9.0.3")
    assert client.post("/api/v1/speech", json={"text": "a", "language": "en-GB"}).status_code == 401
    assert speak(client, headers, language="la-VA").status_code == 400
    assert speak(client, headers, text="?!").status_code == 400
    assert speak(client, headers, voice="Kore").status_code == 422
    assert speak(client, headers, text="a" * 301).status_code == 422
    assert voices == []


def test_speech_limits_count_only_new_characters(client, database, voices, monkeypatch):
    import speech

    _, engine = database
    headers, other = sign_in(client, "speech-4", ip="10.9.0.4"), sign_in(client, "speech-5", ip="10.9.0.5")
    cost = len(speech.repeated("tomato"))
    monkeypatch.setattr(config, "SPEECH_DAILY_CHARACTER_LIMIT", cost + 5)
    assert speak(client, headers, text="tomato").status_code == 200
    assert speak(client, headers, text="potato").status_code == 429
    assert speak(client, headers, text="tomato").status_code == 200  # stored words stay available
    assert speak(client, other, text="potato").status_code == 200
    # The refused request left no trace in the shared counter.
    assert count(engine, "speech_usage", f"subject = 'all' and characters = {2 * cost}") == 1

    monkeypatch.setattr(config, "SPEECH_MONTHLY_CHARACTER_LIMIT", 2 * cost)
    monkeypatch.setattr(config, "SPEECH_DAILY_CHARACTER_LIMIT", 1000)
    assert speak(client, other, text="new").json()["detail"] == "Speech capacity reached"

    monkeypatch.setattr(config, "SPEECH_MONTHLY_CHARACTER_LIMIT", 1000)

    def broken(*_):
        raise HTTPException(status_code=502, detail="Speech is temporarily unavailable")

    monkeypatch.setattr(speech, "synthesize", broken)
    assert speak(client, other, text="failure").status_code == 502
    assert count(engine, "speech_usage", f"subject = 'all' and characters = {2 * cost}") == 1

    assert client.delete("/api/v1/account", headers=other).status_code == 204
    assert count(engine, "speech_usage", "subject <> 'all'") == 1


def test_speech_without_a_key_still_serves_stored_words(client, voices, monkeypatch):
    headers = sign_in(client, "speech-6", ip="10.9.0.6")
    speak(client, headers)
    monkeypatch.setattr(config, "GOOGLE_TTS_CREDENTIALS", "")
    assert speak(client, headers).status_code == 200
    assert speak(client, headers, text="unknown").status_code == 503


def recording(*parts):
    """WAV from (seconds, loudness) parts; quiet parts stand for silence or breathing."""
    import io
    import wave
    from array import array

    samples = array("h")
    for seconds, loudness in parts:
        samples.extend(loudness if i // 60 % 2 else -loudness for i in range(int(seconds * 24000)))
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(24000)
        file.writeframes(samples.tobytes())
    return output.getvalue()


WORD, PAUSE = (0.5, 8000), (0.6, 80)
GOOD = recording(PAUSE, WORD, PAUSE, WORD, PAUSE, WORD, (1.0, 80))


def seconds(audio):
    return (len(audio) - 44) / 48000


def test_only_matching_takes_are_used():
    import speech

    take = speech.best_take(GOOD, "работа")
    assert take.startswith(b"RIFF") and 0.5 <= seconds(take) <= 0.8  # cut out, without the breath around it
    # A phrase with a short pause of its own stays in one piece.
    phrase = (WORD, (0.2, 80), WORD)
    assert 1.2 <= seconds(speech.best_take(recording(*phrase, PAUSE, *phrase, PAUSE, *phrase), "der Hund, die Hunde")) <= 1.5
    for bad in (
        recording((0.3, 80)),  # nothing but a short breath
        recording(WORD, PAUSE, WORD),  # one take missing
        recording(WORD, PAUSE, (0.1, 8000), PAUSE, WORD),  # a take cut short
        recording(WORD, PAUSE, WORD, PAUSE, WORD, PAUSE, (2, 8000)),  # invented speech at the end
        recording((9, 8000), PAUSE, (9, 8000), PAUSE, (9, 8000)),  # far too long for the word
    ):
        assert speech.best_take(bad, "нет") is None


def test_unreliable_words_are_repeated_and_then_spoken_by_a_stable_voice(monkeypatch):
    import socket

    import speech

    answers, calls = [], []

    def google(source, language, voice, encoding, timeout=12):
        calls.append((source, voice, encoding))
        answer = answers.pop(0)
        if answer is None:
            raise socket.timeout
        return answer

    monkeypatch.setattr(speech, "_request_audio", google)
    source = "Нет.\n\nНет.\n\nНет."
    broken = recording((0.3, 80))

    answers[:] = [broken, GOOD]
    audio, characters = speech.synthesize("Нет", "ru-RU", "Leda")
    assert audio.startswith(b"RIFF") and characters == 2 * len(source)
    assert calls == [(source, "Chirp3-HD-Leda", "LINEAR16")] * 2

    calls.clear()
    answers[:] = [broken, None, broken, recording(WORD)]
    audio, characters = speech.synthesize("Нет", "ru-RU", "Puck")
    assert audio.startswith(b"RIFF") and characters == 3 * len(source) + 3
    assert calls[-1] == ("Нет", "Wavenet-D", "LINEAR16")

    calls.clear()
    answers[:] = [recording(WORD)]
    assert speech.synthesize("Ei", "de-DE", "Achird")[1] == 2 and calls == [("Ei", "Wavenet-H", "LINEAR16")]
    assert speech.is_tiny("犬") and not speech.is_tiny("谢谢") and not speech.is_tiny("Нет")

    answers[:] = [broken] * 3
    with pytest.raises(HTTPException) as caught:
        speech.synthesize("ne", "hr-HR", "Leda")
    assert caught.value.status_code == 422

    sentence = "This sentence is long enough to be spoken in one go."
    answers[:] = [b"ID3"]
    assert speech.synthesize(sentence, "en-GB", "Leda") == (b"ID3", len(sentence))
    assert speech.repeated("¿Qué tal?") == "¿Qué tal?\n\n¿Qué tal?\n\n¿Qué tal?"


def test_speech_credentials_accept_json_text_and_files(tmp_path, monkeypatch):
    import speech

    key = {"client_email": "a@example.com", "private_key": "line one\nline two"}
    path = tmp_path / "key.json"
    path.write_text(json.dumps(key))
    for value in (json.dumps(key), json.dumps(key).replace("\\n", "\n"), str(path)):
        monkeypatch.setattr(config, "GOOGLE_TTS_CREDENTIALS", value)
        assert speech.credentials() == key
    for value in ("{}", "{broken", str(tmp_path / "missing.json")):
        monkeypatch.setattr(config, "GOOGLE_TTS_CREDENTIALS", value)
        with pytest.raises(HTTPException) as caught:
            speech.credentials()
        assert caught.value.status_code == 503


TALK = {"source": "vocabulary", "mode": "quiz", "title": "Unit 1", "language": "German", "sourceLanguage": "Deutsch", "targetLanguage": "Englisch",
        "items": [{"front": "Hund", "back": "dog"}, {"front": "Katze", "back": "cat"}]}


@pytest.fixture()
def live(database, monkeypatch):
    import voice_talk

    setups = []
    monkeypatch.setattr(config, "GEMINI_API_KEY", "secret-key")
    monkeypatch.setattr(config, "VOICE_TALK_FOR_ALL", True)
    monkeypatch.setattr(voice_talk, "create_token", lambda setup, seconds: setups.append((setup, seconds)) or "auth_tokens/one")
    with database[1].begin() as connection:
        connection.execute(text("truncate voice_talks, rate_limit_buckets"))
    return setups


def test_voice_talk_reserves_time_and_returns_what_was_not_used(client, database, live):
    headers = sign_in(client, "voice-1", ip="10.11.0.1")
    assert client.get("/api/v1/voice", headers=headers).json() == {"enabled": True, "remainingSeconds": 600, "dailySeconds": 600}
    started = client.post("/api/v1/voice/talks", json=TALK, headers=headers)
    assert started.status_code == 200, started.text
    talk = started.json()
    assert talk["token"] == "auth_tokens/one" and talk["seconds"] == 600 and "secret-key" not in started.text
    instructions = live[0][0]["systemInstruction"]["parts"][0]["text"]
    assert "Hund = dog" in instructions
    # Spelled the way it sounds, because the voices mispronounce "Eulio".
    assert "Äuljo" in instructions and "Eulio" not in instructions
    # The running conversation holds the whole time, so a second one cannot start.
    assert client.post("/api/v1/voice/talks", json=TALK, headers=headers).status_code == 429
    end = f"/api/v1/voice/talks/{talk['id']}/end"
    report = {"seconds": 120, "audioInputTokens": 1_000_000, "audioOutputTokens": 1_000_000}
    assert client.post(end, json=report, headers=headers).json() == {"seconds": 120, "costUsd": 15.0, "remainingSeconds": 480}
    # A second report must not hand back more time.
    assert client.post(end, json={"seconds": 0}, headers=headers).json()["remainingSeconds"] == 480
    assert client.post("/api/v1/voice/talks", json=TALK, headers=headers).json()["seconds"] == 480


@pytest.mark.parametrize("voice", ["Leda", "Charon"])
def test_voice_talk_uses_the_chosen_voice(client, live, voice):
    headers = sign_in(client, f"voice-{voice}", ip="10.11.0.7")
    assert client.post("/api/v1/voice/talks", json={**TALK, "voice": voice}, headers=headers).status_code == 200
    assert live[0][0]["generationConfig"]["speechConfig"]["voiceConfig"] == {"prebuiltVoiceConfig": {"voiceName": voice}}
    assert client.post("/api/v1/voice/talks", json={**TALK, "voice": "Somebody"}, headers=headers).status_code == 422


@pytest.mark.parametrize("source, mode, judged", [
    ("terms", "quiz", True), ("terms", "conversation", True), ("terms", "explain", True), ("vocabulary", "quiz", True), ("vocabulary", "conversation", False),
])
def test_voice_talk_compares_answers_with_the_stored_entry(source, mode, judged):
    import ai_prompts

    instructions = ai_prompts.voice_talk(source, mode, "", "German", "Deutsch", "Englisch", [("Hund", "dog")])
    # A free conversation has no stored answer to compare with.
    assert ("JUDGING ANSWERS" in instructions) is judged
    assert ("For vocabulary, compare the word itself" in instructions) is (source == "vocabulary" and judged)


def test_voice_talk_belongs_to_its_account_and_is_closed_to_others(client, live, monkeypatch):
    owner, stranger = sign_in(client, "voice-2", ip="10.11.0.2"), sign_in(client, "voice-3", ip="10.11.0.3")
    talk = client.post("/api/v1/voice/talks", json=TALK, headers=owner).json()
    assert client.post(f"/api/v1/voice/talks/{talk['id']}/end", json={"seconds": 0}, headers=stranger).status_code == 404
    monkeypatch.setattr(config, "VOICE_TALK_FOR_ALL", False)
    assert client.get("/api/v1/voice", headers=stranger).json()["enabled"] is False
    assert client.post("/api/v1/voice/talks", json=TALK, headers=stranger).status_code == 403
    assert client.post("/api/v1/voice/review", json={"items": TALK["items"], "lines": [{"role": "user", "text": "dog"}]}, headers=stranger).status_code == 403
    assert client.post("/api/v1/voice/talks", json=TALK).status_code == 401


def test_voice_talk_costs_no_time_when_google_fails(client, live, monkeypatch):
    import voice_talk

    def broken(setup, seconds):
        raise HTTPException(status_code=503, detail="Voice service could not be reached")

    monkeypatch.setattr(voice_talk, "create_token", broken)
    headers = sign_in(client, "voice-4", ip="10.11.0.4")
    assert client.post("/api/v1/voice/talks", json=TALK, headers=headers).status_code == 503
    assert client.get("/api/v1/voice", headers=headers).json()["remainingSeconds"] == 600


def test_voice_review_keeps_only_known_items(client, live, monkeypatch):
    reply = {"summary": "Gut.", "practiced": [{"item": 2, "result": "unknown", "note": "verwechselt"}, {"item": 2, "result": "known", "note": ""}, {"item": 9, "result": "known", "note": ""}]}
    monkeypatch.setattr(ai_client, "call_gemini", lambda parts, schema, **kwargs: (gemini_reply(reply), "m"))
    headers = sign_in(client, "voice-5", ip="10.11.0.5")
    result = client.post("/api/v1/voice/review", json={"items": TALK["items"], "lines": [{"role": "user", "text": "dog"}]}, headers=headers)
    assert result.json() == {"summary": "Gut.", "practiced": [{"item": 1, "result": "unknown", "note": "verwechselt"}]}

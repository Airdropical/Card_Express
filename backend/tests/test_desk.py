"""Lerntisch (Mac): Lehrer-Eulio und Junior-Eulio über /api/desk/eulio."""

import pytest
from fastapi import HTTPException

import server
from schemas import DeskEulioRequest, TutorHistoryItem

CARD = dict(question="„Der Zug fährt morgen um 7 ab.“", expected="The train leaves at 7 tomorrow.",
            explanation="Feste Fahrpläne stehen im Simple Present, auch für die Zukunft.")


def capture(monkeypatch, result):
    seen = {}

    def fake_ai(request, db, account, parts, schema, temperature=None):
        seen.update(prompt=parts[0]["text"], schema=schema, temperature=temperature)
        return result

    monkeypatch.setattr(server, "execute_ai", fake_ai)
    return seen


def test_first_attempt_gives_a_hint_not_the_solution(monkeypatch):
    seen = capture(monkeypatch, {"verdict": "partial", "rating": "hard", "reply": "Woran erkennst du …?"})
    reply = server.desk_eulio(DeskEulioRequest(role="check", answer="The train will leave at 7.", **CARD), None, None, None)
    assert reply["verdict"] == "partial"
    assert "FIRST attempt" in seen["prompt"] and "do NOT give the expected answer" in seen["prompt"]
    assert seen["schema"]["required"] == ["verdict", "rating", "reply"]


def test_second_attempt_resolves(monkeypatch):
    seen = capture(monkeypatch, {"verdict": "wrong", "rating": "wrong", "reply": "…"})
    server.desk_eulio(DeskEulioRequest(role="check", answer="?", attempt=2, **CARD), None, None, None)
    assert "SECOND and last attempt" in seen["prompt"] and "give the expected answer" in seen["prompt"]


def test_junior_never_teaches_and_plants_one_misconception(monkeypatch):
    seen = capture(monkeypatch, {"reply": "Warum nicht will?", "misconception": False})
    server.desk_eulio(DeskEulioRequest(role="junior", **CARD), None, None, None)
    assert "You do not know the topic" in seen["prompt"] and "never state the answer" in seen["prompt"]
    assert "This is the start" in seen["prompt"]
    assert "Lehrer-Eulio" not in seen["prompt"].split("Junior-Eulio")[0]  # Junior bekommt nicht die Lehrerrolle
    history = [TutorHistoryItem(role="assistant", text="Warum nicht will?"), TutorHistoryItem(role="user", text="Weil Fahrplan.")]
    server.desk_eulio(DeskEulioRequest(role="junior", answer="Weil es ein Fahrplan ist.", history=history, **CARD), None, None, None)
    assert "ONE typical misconception" in seen["prompt"] and "Lehrer: Weil Fahrplan." in seen["prompt"]


def test_review_needs_an_explanation(monkeypatch):
    capture(monkeypatch, {"good": [], "missing": [], "wrong": [], "tip": ""})
    with pytest.raises(HTTPException):
        server.desk_eulio(DeskEulioRequest(role="review", history=[TutorHistoryItem(role="assistant", text="Warum?")], **CARD), None, None, None)


def test_example_requires_text_and_unknown_roles_are_rejected(monkeypatch):
    capture(monkeypatch, {"verdict": "fits", "reply": "Passt."})
    with pytest.raises(HTTPException):
        server.desk_eulio(DeskEulioRequest(role="example", answer=" ", **CARD), None, None, None)
    with pytest.raises(Exception):
        DeskEulioRequest(role="chat", **CARD)


def test_junior_waits_for_a_real_answer_and_voices_the_misconception_only_once(monkeypatch):
    seen = capture(monkeypatch, {"reply": "…", "misconception": False})
    history = [TutorHistoryItem(role="assistant", text="Wie geht das?")]
    server.desk_eulio(DeskEulioRequest(role="junior", answer="Ich versuche es kurz zu halten.", history=history, **CARD), None, None, None)
    assert "is NOT an answer" in seen["prompt"] and "do not voice a misconception" in seen["prompt"]
    assert "technical term from the expected answer" in seen["prompt"]
    server.desk_eulio(DeskEulioRequest(role="junior", answer="Weil Fahrplan.", history=history,
                                       misconception="Dann ist will doch immer richtig, oder?", **CARD), None, None, None)
    assert "Never voice another one" in seen["prompt"] and "Dann ist will doch immer richtig" in seen["prompt"]
    assert "ONE typical misconception" not in seen["prompt"]


def test_review_knows_the_planted_misconception(monkeypatch):
    seen = capture(monkeypatch, {"good": [], "missing": [], "wrong": [], "tip": ""})
    history = [TutorHistoryItem(role="assistant", text="Wie?"), TutorHistoryItem(role="user", text="Fahrplan, also Present.")]
    server.desk_eulio(DeskEulioRequest(role="review", history=history, **CARD), None, None, None)
    assert "voiced no deliberate misconception" in seen["prompt"]
    server.desk_eulio(DeskEulioRequest(role="review", history=history, misconception="Dann will?", **CARD), None, None, None)
    assert 'was exactly: "Dann will?"' in seen["prompt"] and "Every wrong item must refer to something in a 'Lehrer' line" in seen["prompt"]
    assert "real umlauts" in seen["prompt"]
    assert "as a task to do next in the infinitive" in seen["prompt"]


def test_hint_never_gives_the_answer_and_avoids_repeats(monkeypatch):
    seen = capture(monkeypatch, {"reply": "Denk an den Bahnhof."})
    reply = server.desk_eulio(DeskEulioRequest(role="hint", tips=["Schau auf das Wort morgen."], **CARD), None, None, None)
    assert reply["reply"] == "Denk an den Bahnhof."
    assert "Never state the answer" in seen["prompt"] and "- Schau auf das Wort morgen." in seen["prompt"]
    assert seen["schema"]["required"] == ["reply"]

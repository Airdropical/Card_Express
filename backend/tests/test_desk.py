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


def test_junior_never_teaches_and_starts_with_his_own_inner_model(monkeypatch):
    seen = capture(monkeypatch, {"reply": "Warum nicht will?", "move": "ask", "misconception": False, "satisfied": False, "belief": "Ich denke …"})
    server.desk_eulio(DeskEulioRequest(role="junior", **CARD), None, None, None)
    assert "You do not know the topic" in seen["prompt"] and "never state the answer" in seen["prompt"]
    assert "This is the start" in seen["prompt"] and "Invent your inner model" in seen["prompt"]
    assert "Lehrer-Eulio" not in seen["prompt"].split("Junior-Eulio")[0]  # Junior bekommt nicht die Lehrerrolle
    assert seen["schema"]["required"] == ["reply", "move", "misconception", "satisfied", "belief"]
    history = [TutorHistoryItem(role="assistant", text="Warum nicht will?"), TutorHistoryItem(role="user", text="Weil Fahrplan.")]
    server.desk_eulio(DeskEulioRequest(role="junior", answer="Weil es ein Fahrplan ist.", history=history,
                                       belief="Ich glaube, Zukunft heißt immer will.", **CARD), None, None, None)
    assert 'Your inner model so far: "Ich glaube, Zukunft heißt immer will."' in seen["prompt"]
    assert "voice it now" in seen["prompt"] and "Lehrer: Weil Fahrplan." in seen["prompt"]


def test_junior_sounds_like_a_pupil_and_may_be_satisfied(monkeypatch):
    seen = capture(monkeypatch, {"reply": "Ach so!", "move": "satisfied", "misconception": False, "satisfied": True, "belief": "…"})
    history = [TutorHistoryItem(role="assistant", text="Wie?")]
    reply = server.desk_eulio(DeskEulioRequest(role="junior", answer="Fahrplan ist fest, darum Present.", history=history, **CARD), None, None, None)
    assert reply["satisfied"] is True
    for rule in ("do not summarise the learner's explanation", "Do not end every message with a question",
                 "same kind of move twice in a row", "Warte, warum", "a mistake a person would not make", "do not ask anything",
                 "you may doubt a claim"):
        assert rule in seen["prompt"]
    # Ein Denkfehler und Zufriedenheit in derselben Antwort passen nicht zusammen.
    capture(monkeypatch, {"reply": "Dann …?", "move": "conclude", "misconception": True, "satisfied": True, "belief": "…"})
    reply = server.desk_eulio(DeskEulioRequest(role="junior", answer="Weil Fahrplan.", history=history, **CARD), None, None, None)
    assert reply["satisfied"] is False
    capture(monkeypatch, {"reply": "Warum?", "move": "why", "misconception": True, "satisfied": False, "belief": "…"})
    reply = server.desk_eulio(DeskEulioRequest(role="junior", answer="Weil Fahrplan.", history=history, **CARD), None, None, None)
    assert reply["misconception"] is False  # eine Rückfrage ist kein Denkfehler
    seen = capture(monkeypatch, {"reply": "…", "move": "ask", "misconception": False, "satisfied": False, "belief": "…"})
    server.desk_eulio(DeskEulioRequest(role="junior", answer="Weil Fahrplan.", history=history, moves=["ask", "aha"], **CARD), None, None, None)
    assert "Your earlier moves, oldest first: ask, aha. Do not repeat the last one." in seen["prompt"]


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
    seen = capture(monkeypatch, {"reply": "…", "move": "ask", "misconception": False, "satisfied": False, "belief": "…"})
    history = [TutorHistoryItem(role="assistant", text="Wie geht das?")]
    server.desk_eulio(DeskEulioRequest(role="junior", answer="Ich versuche es kurz zu halten.", history=history, **CARD), None, None, None)
    assert "is not an explanation: then your model stays the same" in seen["prompt"]
    assert "technical term from the expected answer" in seen["prompt"]
    server.desk_eulio(DeskEulioRequest(role="junior", answer="Weil Fahrplan.", history=history,
                                       misconception="Dann ist will doch immer richtig, oder?", **CARD), None, None, None)
    assert "Do not voice another deliberate one" in seen["prompt"] and "Dann ist will doch immer richtig" in seen["prompt"]
    assert "Never be satisfied while nobody has contradicted it" in seen["prompt"]
    assert "voice it now" not in seen["prompt"]


def test_review_knows_the_planted_misconception(monkeypatch):
    seen = capture(monkeypatch, {"good": [], "missing": [], "wrong": [], "tip": ""})
    history = [TutorHistoryItem(role="assistant", text="Wie?"), TutorHistoryItem(role="user", text="Fahrplan, also Present.")]
    server.desk_eulio(DeskEulioRequest(role="review", history=history, **CARD), None, None, None)
    assert "voiced no deliberate misconception" in seen["prompt"]
    server.desk_eulio(DeskEulioRequest(role="review", history=history, misconception="Dann will?", **CARD), None, None, None)
    assert 'was exactly: "Dann will?"' in seen["prompt"] and "A 'Junior' line is never a claim of the learner" in seen["prompt"]
    assert "mark the earlier false claim itself as 'corrected'" in seen["prompt"]
    assert "real umlauts" in seen["prompt"]
    assert "as a task to do next in the infinitive" in seen["prompt"]
    server.desk_eulio(DeskEulioRequest(role="review", history=history, belief="Ich glaube, will ist immer falsch.", **CARD), None, None, None)
    assert "What Junior understood at the end" in seen["prompt"] and "will ist immer falsch" in seen["prompt"]


def test_hint_never_gives_the_answer_and_avoids_repeats(monkeypatch):
    seen = capture(monkeypatch, {"reply": "Denk an den Bahnhof."})
    reply = server.desk_eulio(DeskEulioRequest(role="hint", tips=["Schau auf das Wort morgen."], **CARD), None, None, None)
    assert reply["reply"] == "Denk an den Bahnhof."
    assert "Never state the answer" in seen["prompt"] and "- Schau auf das Wort morgen." in seen["prompt"]
    assert seen["schema"]["required"] == ["reply"]


def test_review_judges_each_claim_and_counts_self_corrections(monkeypatch):
    seen = capture(monkeypatch, {"claims": [{"text": "x", "verdict": "corrected"}], "good": ["a"], "missing": [], "wrong": [], "tip": "Übe weiter."})
    history = [TutorHistoryItem(role="assistant", text="Wie?"), TutorHistoryItem(role="user", text="1848. Nein, 1871.")]
    reply = server.desk_eulio(DeskEulioRequest(role="review", history=history, **CARD), None, None, None)
    assert "claims" not in reply  # Denkschritt bleibt im Server
    assert seen["schema"]["propertyOrdering"][0] == "claims"
    for rule in ("A false claim never goes to good", "'corrected' or 'off_topic' never go to wrong",
                 "a sentence that denies something false", "never 'Sie'"):
        assert rule in seen["prompt"]


def test_umlaut_substitutes_trigger_one_retry_and_are_fixed(monkeypatch):
    calls = []

    def fake_ai(request, db, account, parts, schema, temperature=None):
        calls.append(parts[0]["text"])
        return {"claims": [], "good": ["Naehrstoffe erkannt"], "missing": [], "wrong": [],
                "tip": "Ueben Sie die aenderung. Michael und die neue Feuerwehr bleiben."}

    monkeypatch.setattr(server, "execute_ai", fake_ai)
    history = [TutorHistoryItem(role="assistant", text="Wie?"), TutorHistoryItem(role="user", text="So.")]
    reply = server.desk_eulio(DeskEulioRequest(role="review", history=history, **CARD), None, None, None)
    assert len(calls) == 2 and "REMINDER" in calls[1]
    assert reply["tip"] == "Üben Sie die änderung. Michael und die neue Feuerwehr bleiben."
    assert reply["good"] == ["Nährstoffe erkannt"]


def test_clean_umlauts_need_no_retry(monkeypatch):
    calls = []

    def fake_ai(request, db, account, parts, schema, temperature=None):
        calls.append(1)
        return {"reply": "Schau dir die Überschrift an, Michael."}

    monkeypatch.setattr(server, "execute_ai", fake_ai)
    server.desk_eulio(DeskEulioRequest(role="hint", **CARD), None, None, None)
    assert len(calls) == 1


def test_hints_avoid_stock_openings(monkeypatch):
    seen = capture(monkeypatch, {"reply": "Denk an den Bahnhof."})
    server.desk_eulio(DeskEulioRequest(role="hint", tips=["Überlege einmal, wo du suchst."], **CARD), None, None, None)
    assert "Do not begin the way an earlier tip began" in seen["prompt"] and "takes a new angle" in seen["prompt"]

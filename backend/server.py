#!/usr/bin/env python3
"""Word Express API and static web preview: application setup and routes."""

from __future__ import annotations

import base64
import binascii
import json
import re
import secrets
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any, Optional
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

import ai_prompts
import apns
import apple_auth
import config
import daily_tests
import math_skill
import notes_sync
import quiz
import speech
import voice_talk
from agent_plan import (
    detect_new_deck_name,
    detect_term_subject,
    CLAIMS_DONE,
    detect_deck_tree_request,
    detect_existing_deck_cards_request,
    detect_new_subdeck_request,
    language_name,
    no_action_reply,
    preview_reply,
    requests_translation_help,
    sanitize_agent_plan,
    drop_known_cards,
    drop_unknown_deck_actions,
    add_missing_subdecks,
    ensure_targets_exist,
    fill_missing_parents,
    only_cards_requested,
    canonical_folder_names,
    valid_cards,
)
import plan_amounts
from ai_client import daily_limit_for, execute_ai, has_broken_latex, is_unlimited, requests_in_last_day
from auth import DUMMY_PASSWORD_HASH, current_account, hash_password, issue_token, pilot_password_ok, verify_password
from db import Account, Base, DeviceToken, GeneratedTest, MathAttempt, UserProfile, get_db, utcnow  # noqa: F401  (Base is re-exported for tooling)
from middleware import BodyLimitAndSecurityHeadersMiddleware
from profiles import validate_snapshot
from rate_limit import fail_rate_limit
from schemas import (
    DESK_CHECK_SCHEMA,
    DESK_EXAMPLE_SCHEMA,
    DESK_JUNIOR_SCHEMA,
    DESK_REVIEW_SCHEMA,
    DeskEulioRequest,
    AGENT_PLAN_SCHEMA,
    AttachmentFields,
    CARD_SCHEMA,
    QUIZ_SCHEMA,
    TERMS_SCHEMA,
    EVALUATION_SCHEMA,
    MATH_CHECK_SCHEMA,
    MATH_TASK_SCHEMA,
    CHAT_REPLY_SCHEMA,
    MORE_SCHEMAS,
    REPLY_SCHEMA,
    SUMMARY_SCHEMA,
    AgentPlanRequest,
    AppleSignInRequest,
    Credentials,
    DailyTestRequest,
    QuizRequest,
    DeviceRegistration,
    DeviceRemoval,
    MathCheckRequest,
    MathTaskRequest,
    EvaluateRequest,
    GenerateCardsRequest,
    LoginCredentials,
    ProfileWrite,
    SummaryRequest,
    TutorRequest,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    problems = config.startup_problems()
    if problems:
        raise RuntimeError("Invalid configuration: " + "; ".join(problems))
    from auth import describe_pilot_hash
    print(f"[auth] pilot sign-in: PILOT_EMAIL {'set' if config.PILOT_EMAIL else 'NOT set'}, "
          f"PILOT_PASSWORD_HASH {describe_pilot_hash(config.PILOT_PASSWORD_HASH)}", flush=True)
    yield


app = FastAPI(title="Word Express API", version="1.0.0", docs_url=None, redoc_url=None, lifespan=lifespan)
app.add_middleware(BodyLimitAndSecurityHeadersMiddleware, max_bytes=config.MAX_BODY_BYTES)

if config.CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.CORS_ORIGINS,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "If-Match"],
        max_age=600,
    )


def session_response(account: Account) -> dict[str, Any]:
    return {"access_token": issue_token(account), "token_type": "bearer", "expires_in": int(config.TOKEN_TTL.total_seconds()), "email": account.email}


@app.get("/api/health")
def health(db: Session = Depends(get_db)):
    db.execute(select(1))
    return {"ok": True, "service": "word-express-api", "database": "ok"}


@app.get("/api/v1/content")
def content():
    if not config.CONTENT_PATH.is_file():
        raise HTTPException(status_code=503, detail="Content is unavailable")
    return FileResponse(config.CONTENT_PATH, media_type="application/json; charset=utf-8", headers={"Cache-Control": "public, max-age=300"})


@app.post("/api/v1/auth/register", status_code=status.HTTP_201_CREATED)
def register(body: Credentials, request: Request, db: Session = Depends(get_db)):
    email = str(body.email).strip().lower()
    fail_rate_limit(db, request, "register-global", limit=30, window_seconds=3600, subject="all", by_ip=False)
    fail_rate_limit(db, request, "register-ip", limit=5, window_seconds=3600)
    fail_rate_limit(db, request, "register-email", limit=3, window_seconds=3600, subject=email, by_ip=False)
    if not config.REGISTRATION_INVITE_CODE:
        raise HTTPException(status_code=503, detail="Account creation is not configured")
    if not body.invite_code or not secrets.compare_digest(body.invite_code.encode(), config.REGISTRATION_INVITE_CODE.encode()):
        raise HTTPException(status_code=403, detail="Invalid invitation code")
    if db.scalar(select(Account.id).where(Account.email == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    account = Account(id=UUID(bytes=secrets.token_bytes(16), version=4), email=email, password_hash=hash_password(body.password))
    db.add(account)
    db.add(UserProfile(account_id=account.id, document=None, revision=0, updated_at=utcnow()))
    try:
        db.commit()
    except Exception:
        db.rollback()
        # Avoid surfacing database details; a concurrent duplicate registration is common.
        if db.scalar(select(Account.id).where(Account.email == email)):
            raise HTTPException(status_code=409, detail="An account with this email already exists")
        raise HTTPException(status_code=503, detail="Account could not be created")
    return session_response(account)


@app.post("/api/v1/auth/login")
def login(body: LoginCredentials, request: Request, db: Session = Depends(get_db)):
    email = str(body.email).strip().lower()
    fail_rate_limit(db, request, "login-ip", limit=10, window_seconds=900)
    # The tight per-email limit is tied to the caller's address, so guesses from elsewhere
    # do not lock the owner out. The address-independent cap is deliberately looser.
    fail_rate_limit(db, request, "login-email-ip", limit=8, window_seconds=900, subject=email)
    fail_rate_limit(db, request, "login-email", limit=40, window_seconds=900, subject=email, by_ip=False)
    account = db.scalar(select(Account).where(Account.email == email))
    # Use a dummy hash for unknown emails (and Apple-only accounts) to reduce timing-based account discovery.
    encoded_hash = account.password_hash if account is not None and account.password_hash else DUMMY_PASSWORD_HASH
    password_ok = verify_password(body.password, encoded_hash)
    if account is not None and account.password_hash and password_ok:
        return session_response(account)
    # Operator sign-in with PILOT_EMAIL / PILOT_PASSWORD_HASH; creates the account on first use.
    if pilot_password_ok(email, body.password):
        if account is None:
            account = Account(id=UUID(bytes=secrets.token_bytes(16), version=4), email=email, password_hash=hash_password(body.password))
            db.add(account)
            db.add(UserProfile(account_id=account.id, document=None, revision=0, updated_at=utcnow()))
            db.commit()
        return session_response(account)
    raise HTTPException(status_code=401, detail="Email or password is incorrect")


def account_for_apple_identity(db: Session, apple_sub: str, email: Optional[str]) -> Account:
    """Find the account for an Apple identity, link an existing one by verified email, or create it."""
    account = db.scalar(select(Account).where(Account.apple_sub == apple_sub))
    if account is not None:
        return account
    existing = db.scalar(select(Account).where(Account.email == email)) if email else None
    if existing is not None and existing.apple_sub is None:
        existing.apple_sub = apple_sub
        return existing
    # No usable email (hidden, or already taken by another Apple identity): keep the address column unique anyway.
    address = email if email and existing is None else f"{apple_sub[:200]}@apple.invalid"
    account = Account(id=UUID(bytes=secrets.token_bytes(16), version=4), email=address, password_hash=None, apple_sub=apple_sub)
    db.add(account)
    db.add(UserProfile(account_id=account.id, document=None, revision=0, updated_at=utcnow()))
    return account


@app.post("/api/v1/auth/apple")
def sign_in_with_apple(body: AppleSignInRequest, request: Request, db: Session = Depends(get_db)):
    fail_rate_limit(db, request, "apple-ip", limit=20, window_seconds=900)
    claims = apple_auth.verify_identity_token(body.identityToken, body.nonce)
    apple_sub = str(claims["sub"])
    account = account_for_apple_identity(db, apple_sub, apple_auth.verified_email(claims))
    refresh_token = apple_auth.refresh_token_for(body.authorizationCode or "")
    if refresh_token:
        account.apple_refresh_token = refresh_token
    try:
        db.commit()
    except Exception:
        db.rollback()
        # Two first sign-ins at once: the other request created the account.
        account = db.scalar(select(Account).where(Account.apple_sub == apple_sub))
        if account is None:
            raise HTTPException(status_code=503, detail="Account could not be created")
    return session_response(account)


@app.get("/api/v1/account")
def account_overview(response: Response, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    hidden_email = account.email.endswith("@apple.invalid")
    return {
        "email": None if hidden_email else account.email,
        "ai": {
            "usedToday": requests_in_last_day(db, account),
            "dailyLimit": daily_limit_for(account),
            "unlimited": is_unlimited(account),
        },
        "plan": account.plan or "free",
        # True when this account gets its test reminders from the server; the app then plans none itself.
        "serverPush": apns.configured() and db.scalar(select(DeviceToken.token).where(DeviceToken.account_id == account.id).limit(1)) is not None,
    }


@app.put("/api/v1/devices", status_code=status.HTTP_204_NO_CONTENT)
def register_device(body: DeviceRegistration, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """Remember a device for push notifications. A token belongs to whichever account registered it last."""
    fail_rate_limit(db, request, "device", limit=30, window_seconds=3600, subject=str(account.id), by_ip=False)
    token = body.token.lower()
    row = db.get(DeviceToken, token)
    if row is None:
        db.add(DeviceToken(token=token, account_id=account.id, environment=body.environment, language=body.language, updated_at=utcnow()))
    else:
        row.account_id, row.environment, row.language, row.updated_at = account.id, body.environment, body.language, utcnow()
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.delete("/api/v1/devices", status_code=status.HTTP_204_NO_CONTENT)
def remove_device(body: DeviceRemoval, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    db.execute(delete(DeviceToken).where(DeviceToken.token == body.token.lower(), DeviceToken.account_id == account.id))
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/api/v1/tests")
def daily_test(body: DailyTestRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """A test the tutor writes from the learner's cards: checked first, written once per day, then served from storage."""
    today = daily_tests.parse_day(body.localDay)
    if today is None or not daily_tests.plausible_today(today):
        raise HTTPException(status_code=422, detail="The device date does not match the current date")
    cards = [card.model_dump() for card in body.cards]
    if body.kind == "exam":
        material, reason = daily_tests.exam_material(cards, today, daily_tests.parse_day(body.examDay or ""))
    else:
        material, reason = daily_tests.weak_material(cards)
    if not material:
        # Checked before any AI request: nothing is generated, and nothing is counted, for a test that is not due.
        raise HTTPException(status_code=409, detail=reason)
    key = {"account_id": account.id, "kind": body.kind, "reference": body.reference, "day": body.localDay}
    stored = db.get(GeneratedTest, key)
    if stored is not None:
        return {"questions": stored.questions, "cached": True}
    count = daily_tests.question_count(len(material))
    lines = "\n".join("Q: " + card["question"][:300] + "\nA: " + card["answer"][:500] for card in material)
    prompt = ai_prompts.daily_test(body.kind, body.title.strip() or "an exam", count, lines)
    result = execute_ai(request, db, account, [{"text": prompt}], CARD_SCHEMA)
    questions = [{"question": str(card["question"]).strip(), "answer": str(card["answer"]).strip()} for card in valid_cards(result.get("cards"))][:count]
    if len(questions) < daily_tests.MIN_EXAM_CARDS:
        raise HTTPException(status_code=502, detail="AI did not create a usable test; please try again")
    db.add(GeneratedTest(**key, questions=questions, created_at=utcnow()))
    # Old tests are of no further use.
    db.execute(delete(GeneratedTest).where(GeneratedTest.created_at < utcnow() - timedelta(days=7)))
    try:
        db.commit()
    except Exception:
        db.rollback()  # A parallel request stored the same test first; this one is still valid to return.
    return {"questions": questions, "cached": False}


@app.post("/api/v1/quiz")
def multiple_choice_quiz(body: QuizRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """A multiple-choice quiz from the learner's cards, vocabulary or terms. The options are checked and shuffled here."""
    items = [item.model_dump() for item in body.items]
    picked = quiz.pick_items(items)
    count = min(body.count, len(picked))
    distractors = "\n".join(f"- {item.front[:120]} — {item.back[:200]}" for item in body.distractors)
    # Lückentexte mit Antworten in der falschen Sprache fallen bei der Prüfung weg: dafür bis zu zwei Fragen Reserve.
    has_gaps = body.source == "vocabulary" and body.focus != "meaning"
    asked = max(count, min(count + 2, len(picked) - 1)) if has_gaps else count
    prompt = ai_prompts.quiz(body.source, body.focus, body.title.strip() or "my material", asked, quiz.material(picked),
                             body.language, body.sourceLanguage or "the learner's language", body.targetLanguage or "the target language", distractors)
    vocabulary = items + [item.model_dump() for item in body.distractors] if body.source == "vocabulary" else None
    questions: list[dict[str, Any]] = []
    for attempt in range(2):
        try:
            result = execute_ai(request, db, account, [{"text": prompt}], QUIZ_SCHEMA)
        except HTTPException as exc:
            # Etwa jedes zwölfte Quiz läuft bei der KI in eine Endlosausgabe und wird abgeschnitten: einmal still neu fragen.
            if attempt == 0 and exc.status_code == 502 and str(exc.detail).startswith(("AI response was cut off", "AI returned")):
                continue
            raise
        questions = quiz.clean(result.get("questions"), count, len(items), vocabulary=vocabulary)
        if len(questions) >= min(quiz.MIN_QUESTIONS, count):
            break
        # Nur Zahlen, keine Inhalte: hilft im Railway-Protokoll zu sehen, ob die KI zu wenig lieferte oder die Prüfung zu viel verwarf.
        print("Quiz unusable: %d written, %d kept, %d wanted." % (len(result.get("questions") or []), len(questions), count), flush=True)
    if len(questions) < min(quiz.MIN_QUESTIONS, count):
        raise HTTPException(status_code=502, detail="AI did not create a usable quiz; please try again")
    return {"questions": questions}


@app.post("/api/v1/speech")
def read_aloud(body: speech.SpeechRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """A word (WAV) or sentence (MP3) in one of the app's voices."""
    audio = speech.audio_for(request, db, account, body)
    return Response(content=audio, media_type="audio/wav" if audio.startswith(b"RIFF") else "audio/mpeg", headers={"Cache-Control": "private, max-age=31536000"})


@app.get("/api/v1/voice")
def voice_status(account: Account = Depends(current_account), db: Session = Depends(get_db)):
    return voice_talk.status_for(db, account)


@app.post("/api/v1/voice/talks")
def start_voice_talk(body: voice_talk.VoiceTalkRequest, request: Request, response: Response, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """A token for one spoken conversation; the app connects to Google with it."""
    response.headers["Cache-Control"] = "no-store"
    return voice_talk.start(request, db, account, body)


@app.post("/api/v1/voice/talks/{talk_id}/end")
def end_voice_talk(talk_id: UUID, body: voice_talk.VoiceTalkEnd, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    return voice_talk.finish(db, account, talk_id, body)


@app.post("/api/v1/voice/review")
def review_voice_talk(body: voice_talk.VoiceReviewRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """What the learner knew and what not, from the transcript the app sends. Nothing of it is stored."""
    if not voice_talk.allowed(account):
        raise HTTPException(status_code=403, detail="Voice talks are not enabled for this account")
    prompt = ai_prompts.voice_review(body.language, [(item.front, item.back) for item in body.items], [(line.role, line.text) for line in body.lines])
    return voice_talk.clean_review(execute_ai(request, db, account, [{"text": prompt}], voice_talk.REVIEW_SCHEMA), len(body.items))


def math_attempts(db: Session, account: Account, topic: Optional[str] = None, limit: int = 200) -> list[MathAttempt]:
    query = select(MathAttempt).where(MathAttempt.account_id == account.id)
    if topic:
        query = query.where(MathAttempt.topic == topic)
    return list(db.scalars(query.order_by(MathAttempt.created_at.desc()).limit(limit)).all())


def topic_summary(rows: list[MathAttempt]) -> dict[str, Any]:
    attempts = [math_skill.Attempt(row.difficulty, row.score) for row in rows]
    score = math_skill.mastery(attempts)
    return {
        "attempts": len(rows),
        "mastery": None if score is None else round(score, 3),
        "status": math_skill.label(score, len(rows)),
        "nextDifficulty": math_skill.recommended_difficulty(attempts),
        "recentMistakes": [row.mistake_skill for row in rows[:5] if row.mistake_skill],
    }


@app.post("/api/v1/notes/sync")
def notes_sync_endpoint(body: notes_sync.NotesSyncRequest, request: Request, response: Response,
                        account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """Notizen app: upload local changes and receive everything changed on other devices since `cursor`."""
    response.headers["Cache-Control"] = "no-store"
    fail_rate_limit(db, request, "notes-sync", limit=60, window_seconds=60, subject=str(account.id), by_ip=False)
    return notes_sync.sync(db, account, body)


@app.post("/api/v1/notes/terms/sync")
def notes_terms_sync_endpoint(body: notes_sync.TermsSyncRequest, request: Request, response: Response,
                              account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """Notizen app: saved terms (word + book title), same two-way scheme as the notes."""
    response.headers["Cache-Control"] = "no-store"
    fail_rate_limit(db, request, "notes-terms-sync", limit=60, window_seconds=60, subject=str(account.id), by_ip=False)
    return notes_sync.sync_terms(db, account, body)


@app.get("/api/v1/math/profile")
def math_profile(response: Response, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """Strengths and weaknesses per topic, from the learner's checked exercises."""
    response.headers["Cache-Control"] = "no-store"
    by_topic: dict[str, list[MathAttempt]] = {}
    for row in math_attempts(db, account, limit=1000):
        by_topic.setdefault(row.topic, []).append(row)
    return {"topics": {topic: topic_summary(rows[:math_skill.RECENT_ATTEMPTS]) for topic, rows in by_topic.items()}}


@app.post("/api/v1/math/task")
def math_task(body: MathTaskRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """A new exercise. Without a requested difficulty the server picks one from the learner's recent results."""
    summary = topic_summary(math_attempts(db, account, body.topic, limit=math_skill.RECENT_ATTEMPTS))
    difficulty = body.difficulty or summary["nextDifficulty"]
    weaknesses = ", ".join(dict.fromkeys(summary["recentMistakes"]))[:300]
    avoid = " | ".join(question[:200] for question in body.recentQuestions)
    prompt = ai_prompts.math_task(body.level, body.topicName, difficulty, language_name(body.language), weaknesses, avoid, math_skill.variation())
    # Niedrige Temperatur: Formeln und Rechenwege werden damit deutlich verlässlicher.
    result = execute_ai(request, db, account, [{"text": prompt}], MATH_TASK_SCHEMA, temperature=0.3)
    if has_broken_latex(result):
        # Selten zerlegt die KI einen Befehl („herefore“, „qrt{“). Dann einmal neu statt eine unlesbare Aufgabe zu zeigen.
        result = execute_ai(request, db, account, [{"text": prompt}], MATH_TASK_SCHEMA, temperature=0.2)
        if has_broken_latex(result):
            raise HTTPException(status_code=502, detail="AI did not create a usable exercise; please try again")
    question = str(result.get("question", "")).strip()
    structured = math_steps(result.get("steps"))
    answer = strip_dollars(str(result.get("finalAnswer", "")))
    if not question or not answer:
        raise HTTPException(status_code=502, detail="AI did not create a usable exercise; please try again")
    return {
        "question": question,
        "formula": strip_dollars(str(result.get("formula", ""))),
        "hint": str(result.get("hint", "")).strip(),
        "steps": structured,
        # Für ältere App-Versionen und die Prüfung: jeder Schritt als eine Zeile.
        "solutionSteps": [" ".join(part for part in (step["explanation"], f"${step['formula']}$" if step["formula"] else "") if part) for step in structured],
        "finalAnswer": answer,
        "difficulty": difficulty,
    }


def strip_dollars(value: str) -> str:
    """Formeln kommen ohne Dollarzeichen; die KI setzt sie trotzdem manchmal."""
    text = value.strip()
    while text.startswith("$") and text.endswith("$") and len(text) >= 2:
        text = text[1:-1].strip()
    return text[:400]


def math_steps(raw: Any) -> list[dict[str, str]]:
    steps = []
    for entry in raw if isinstance(raw, list) else []:
        if isinstance(entry, dict):
            explanation = str(entry.get("explanation", "")).strip()[:300]
            formula = strip_dollars(str(entry.get("formula", "")))
        else:
            explanation, formula = str(entry).strip()[:300], ""
        if explanation or formula:
            steps.append({"explanation": explanation, "formula": formula})
    return steps[:20]


@app.post("/api/v1/math/check")
def math_check(body: MathCheckRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """Check the learner's working, record the attempt and return the updated standing in the topic."""
    steps = "\n".join(f"{index}. {step[:300]}" for index, step in enumerate((s for s in body.steps if s.strip()), start=1))
    reference = "\n".join(step[:300] for step in body.referenceSteps)
    prompt = ai_prompts.math_check(body.level, body.topicName, body.question, reference, body.referenceAnswer, steps, body.answer, language_name(body.language))
    result = execute_ai(request, db, account, [{"text": prompt}], MATH_CHECK_SCHEMA, temperature=0.2)
    try:
        score = max(0.0, min(1.0, float(result.get("score", 0))))
    except (TypeError, ValueError):
        score = 0.0
    try:
        first_error = max(0, int(result.get("firstErrorStep") or 0))
    except (TypeError, ValueError):
        first_error = 0
    if first_error:
        score = min(score, 0.8)  # Richtiges Ergebnis nach falschem Schritt ist nicht volle Punktzahl.
    correct = bool(result.get("correct")) and score > 0
    mistake = "" if correct else str(result.get("mistakeSkill", "")).strip()[:120]
    db.add(MathAttempt(
        id=UUID(bytes=secrets.token_bytes(16), version=4), account_id=account.id, created_at=utcnow(),
        level=body.level, topic=body.topic, difficulty=body.difficulty, score=score, mistake_skill=mistake,
    ))
    db.commit()
    return {
        "correct": correct,
        "score": round(score, 3),
        "feedback": str(result.get("feedback", "")).strip(),
        "firstErrorStep": first_error,
        "topic": topic_summary(math_attempts(db, account, body.topic, limit=math_skill.RECENT_ATTEMPTS)),
    }


@app.post("/api/internal/daily-tests")
def send_daily_test_notifications(x_job_secret: Optional[str] = Header(default=None, alias="X-Job-Secret"), db: Session = Depends(get_db)):
    """Run once a day by a scheduler: notify accounts whose synced data qualifies for a test. Makes no AI request."""
    if not config.JOB_SECRET or not x_job_secret or not secrets.compare_digest(x_job_secret.encode(), config.JOB_SECRET.encode()):
        raise HTTPException(status_code=404, detail="Not Found")
    if not apns.configured():
        raise HTTPException(status_code=503, detail="Push notifications are not configured")
    today = utcnow().date()
    day = today.isoformat()
    sent = skipped = removed = 0
    account_ids = db.scalars(select(DeviceToken.account_id).distinct()).all()
    with apns.open_client() as client:
        for account_id in account_ids:
            account = db.get(Account, account_id)
            profile = db.get(UserProfile, account_id)
            if account is None or account.last_test_push_day == day:
                skipped += 1
                continue
            offers = daily_tests.snapshot_offers(profile.document if profile else None, today)
            if not offers:
                skipped += 1
                continue
            for device in db.scalars(select(DeviceToken).where(DeviceToken.account_id == account_id)).all():
                title, text = daily_tests.push_text(offers, device.language)
                try:
                    result = apns.send(client, device.token, device.environment, title, text, offers[0]["kind"])
                except Exception:
                    print("Push delivery failed.", flush=True)
                    continue
                if result == 200:
                    sent += 1
                elif result in (400, 410):
                    # Apple no longer knows this device (app removed or token replaced).
                    db.delete(device)
                    removed += 1
            account.last_test_push_day = day
            db.commit()
    return {"sent": sent, "skipped": skipped, "removedDevices": removed}


@app.post("/api/v1/auth/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(account: Account = Depends(current_account), db: Session = Depends(get_db)):
    account.token_version += 1
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/v1/profile")
def get_profile(response: Response, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    row = db.get(UserProfile, account.id)
    if row is None:
        raise HTTPException(status_code=404, detail="Profile record is missing")
    response.headers["ETag"] = f'"{row.revision}"'
    response.headers["Cache-Control"] = "no-store"
    # `profile` is null until a device has uploaded its data for the first time.
    return {"profile": row.document, "revision": row.revision}


@app.put("/api/v1/profile")
def put_profile(
    body: ProfileWrite,
    response: Response,
    request: Request,
    if_match: Optional[str] = Header(default=None, alias="If-Match"),
    account: Account = Depends(current_account),
    db: Session = Depends(get_db),
):
    fail_rate_limit(db, request, "profile-write", limit=30, window_seconds=60, subject=str(account.id), by_ip=False)
    if if_match is None or not re.fullmatch(r'"?\d+"?', if_match.strip()):
        raise HTTPException(status_code=428, detail="If-Match revision is required")
    expected_revision = int(if_match.strip().strip('"'))
    document = validate_snapshot(body.profile)
    row = db.scalar(select(UserProfile).where(UserProfile.account_id == account.id).with_for_update())
    if row is None:
        raise HTTPException(status_code=404, detail="Profile record is missing")
    if row.revision != expected_revision:
        raise HTTPException(status_code=409, detail="Profile changed on another device", headers={"ETag": f'"{row.revision}"'})
    row.document = document
    row.revision += 1
    row.updated_at = utcnow()
    db.commit()
    response.headers["ETag"] = f'"{row.revision}"'
    response.headers["Cache-Control"] = "no-store"
    # The device already has the document; only the new revision goes back.
    return {"revision": row.revision}


@app.delete("/api/v1/account", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """Delete the account with its synced data and usage records. The app asks for confirmation first."""
    fail_rate_limit(db, request, "account-delete", limit=5, window_seconds=3600, subject=str(account.id), by_ip=False)
    refresh_token = account.apple_refresh_token
    speech.forget_account(db, account.id)
    db.delete(account)
    db.commit()
    apple_auth.revoke(refresh_token)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
ATTACHMENT_NOTE = (
    "The learner attached the material that follows. When the request refers to it (for example 'this', 'the picture', "
    "'the PDF', 'the document'), use it as the primary source. Do not invent content that is not in it, and say so "
    "when the material does not answer the question. "
    "If it is a word list or table, every row is exactly one entry: take the row's main word as it is written and put "
    "words from a synonym or alternatives column only into synonyms. Never turn a synonym into its own entry or use it "
    "instead of the main word. "
    "Tables are sometimes extracted column by column: first one long line with all words of one column (often after "
    "row numbers), then the words of the other column one per line. Pair them strictly in order (the n-th line belongs "
    "to the n-th expression of the long line, which can have several words like 'pleased to meet you'), and go on to "
    "the very last line, so that every row becomes an entry."
)


def image_part(image_base64: str, mime_type: str) -> dict[str, Any]:
    """Validated inline image part for Gemini."""
    if mime_type not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(status_code=400, detail="Unsupported image type")
    try:
        image_bytes = base64.b64decode(image_base64, validate=True)
    except (ValueError, binascii.Error):
        raise HTTPException(status_code=400, detail="Invalid image data")
    if len(image_bytes) > config.IMAGE_MAX_BYTES:
        raise HTTPException(status_code=413, detail="Image exceeds 6 MB")
    return {"inlineData": {"mimeType": mime_type, "data": image_base64}}


def attachment_parts(body: AttachmentFields) -> list[dict[str, Any]]:
    """Prompt parts for material attached to a tutor request; empty when nothing is attached."""
    parts: list[dict[str, Any]] = []
    if body.documentText and body.documentText.strip():
        name = body.documentName.strip() or "document"
        parts.append({"text": f"Attached document ({name}):\n" + body.documentText})
    if body.imageBase64:
        parts.append(image_part(body.imageBase64, body.mimeType))
    return [{"text": ATTACHMENT_NOTE}, *parts] if parts else []


@app.post("/api/generate-cards")
def generate_cards(body: GenerateCardsRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    parts: list[dict[str, Any]] = []
    if body.text and body.text.strip():
        parts.append({"text": "Material:\n" + body.text})
    if body.imageBase64:
        parts.append(image_part(body.imageBase64, body.mimeType))
    if not parts:
        raise HTTPException(status_code=400, detail="Provide source text or an image")
    excluded = "\n".join(question[:200] for question in body.excludeQuestions)
    prompt = ai_prompts.card_generation(language_name(body.language), body.style, body.instructions, excluded)
    result = execute_ai(request, db, account, [{"text": prompt}, *parts], CARD_SCHEMA)
    if not isinstance(result.get("cards"), list):
        raise HTTPException(status_code=502, detail="AI returned invalid flashcards")
    return {"cards": valid_cards(result["cards"])[: ai_prompts.CARD_COPY_BATCH]}


@app.post("/api/evaluate")
def evaluate_answer(body: EvaluateRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    if not body.question.strip() or not body.expected.strip():
        raise HTTPException(status_code=400, detail="Question and expected answer are required")
    prompt = ai_prompts.evaluate_answer(language_name(body.language), body.question, body.expected, body.answer)
    return execute_ai(request, db, account, [{"text": prompt}], EVALUATION_SCHEMA)


@app.post("/api/tutor")
def tutor(body: TutorRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    transcript = "\n".join(("Tutor" if message.role == "assistant" else "Learner") + ": " + message.text for message in body.history)
    prompt = ai_prompts.tutor_conversation(
        body.mode,
        language_name(body.language),
        language_name(body.sourceLanguage),
        language_name(body.targetLanguage),
        body.question,
        body.answer,
        transcript,
        body.message,
        requests_translation_help(body.message, body.sourceLanguage),
    )
    # Im freien Gespräch etwas weniger Zufall: Rechenwege und Formeln werden damit deutlich sauberer.
    temperature = 0.5 if body.mode == "chat" else None
    schema = CHAT_REPLY_SCHEMA if body.mode == "chat" else REPLY_SCHEMA
    return execute_ai(request, db, account, [{"text": prompt}, *attachment_parts(body)], schema, temperature=temperature)


# Ersatzschreibungen für Umlaute am Wortanfang („Ueben“, „aendern“) und „ae“ mitten im Wort („naehrstoffen“).
# Echte deutsche Wörter mit „ue“ im Wort („neue“, „Feuer“) bleiben bewusst außen vor.
UMLAUT_SUBSTITUTE = re.compile(r"\b([AOUaou])e(?=[a-zß])|(?<=[A-Za-zß])ae(?=[a-zß])(?!l\b)")  # „Michael“, „Israel“ bleiben
UMLAUTS = {"A": "Ä", "O": "Ö", "U": "Ü", "a": "ä", "o": "ö", "u": "ü"}
UMLAUT_REMINDER = ("\nREMINDER: your previous answer used ae, oe or ue instead of umlauts. Write every umlaut as ä, ö, ü (Ä, Ö, Ü) and "
                   "address the learner with 'du'.")


def _texts(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for item in value for text in _texts(item)]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _texts(item)]
    return []


def _fix_umlauts(value: Any) -> Any:
    if isinstance(value, str):
        return UMLAUT_SUBSTITUTE.sub(lambda m: UMLAUTS[m.group(1)] if m.group(1) else "ä", value)
    if isinstance(value, list):
        return [_fix_umlauts(item) for item in value]
    if isinstance(value, dict):
        return {key: _fix_umlauts(item) for key, item in value.items()}
    return value


def desk_ai(request: Request, db: Session, account: Account, prompt: str, schema: dict[str, Any], temperature: float,
            language: str, fields: tuple[str, ...]) -> dict[str, Any]:
    """Lerntisch-Antwort holen; bei Ersatzumlauten einmal neu fragen und Reste am Wortanfang selbst korrigieren."""
    result = execute_ai(request, db, account, [{"text": prompt}], schema, temperature=temperature)
    if language != "German" or not isinstance(result, dict):
        return result
    shown = lambda answer: [text for field in fields for text in _texts(answer.get(field))]
    if any(UMLAUT_SUBSTITUTE.search(text) for text in shown(result)):
        result = execute_ai(request, db, account, [{"text": prompt + UMLAUT_REMINDER}], schema, temperature=temperature)
        if isinstance(result, dict):
            for field in fields:
                if field in result:
                    result[field] = _fix_umlauts(result[field])
    return result


@app.post("/api/desk/eulio")
def desk_eulio(body: DeskEulioRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    """Lerntisch (Mac): Lehrer-Eulio (check, example, review) und Junior-Eulio (junior)."""
    language = language_name(body.language)
    if body.role == "check":
        prompt = ai_prompts.desk_check(language, body.question, body.expected, body.explanation, body.answer, body.attempt)
        return execute_ai(request, db, account, [{"text": prompt}], DESK_CHECK_SCHEMA, temperature=0.2)
    if body.role == "example":
        if not body.answer.strip():
            raise HTTPException(status_code=400, detail="Example is required")
        prompt = ai_prompts.desk_example(language, body.question, body.expected, body.explanation, body.answer)
        return execute_ai(request, db, account, [{"text": prompt}], DESK_EXAMPLE_SCHEMA, temperature=0.2)
    transcript = "\n".join(("Junior" if item.role == "assistant" else "Lehrer") + ": " + item.text for item in body.history)
    if body.role == "junior":
        turn = sum(1 for item in body.history if item.role == "assistant") + 1
        prompt = ai_prompts.desk_junior(language, body.question, body.expected, body.explanation, transcript, body.answer, turn,
                                        body.misconception, body.belief, body.moves)
        result = desk_ai(request, db, account, prompt, DESK_JUNIOR_SCHEMA, 0.8, language, ("reply",))
        if isinstance(result, dict):
            # Ein Denkfehler ist immer eine eigene Schlussfolgerung; zufrieden ist er nur ohne Denkfehler in derselben Antwort.
            result["misconception"] = bool(result.get("misconception")) and result.get("move") == "conclude"
            result["satisfied"] = bool(result.get("satisfied")) and not result.get("misconception") and result.get("move") in ("aha", "satisfied")
        return result
    if body.role == "hint":
        tips = [tip[:500] for tip in body.tips]
        prompt = ai_prompts.desk_hint(language, body.question, body.expected, body.explanation, transcript, tips)
        return desk_ai(request, db, account, prompt, REPLY_SCHEMA, 0.4, language, ("reply",))
    if not any(item.role != "assistant" for item in body.history):
        raise HTTPException(status_code=400, detail="Nothing to review yet")
    prompt = ai_prompts.desk_review(language, body.question, body.expected, body.explanation, transcript, body.misconception, body.belief)
    result = desk_ai(request, db, account, prompt, DESK_REVIEW_SCHEMA, 0.2, language, ("good", "missing", "wrong", "tip"))
    if isinstance(result, dict):
        result.pop("claims", None)  # nur Denkschritt für die KI, nicht für die App
    return result


def plan_conversation(body: AgentPlanRequest) -> str:
    """The chat before the request, so "mach mir daraus Karten" or "dazu" refer to the topic just discussed."""
    if not body.history:
        return ""
    lines = "\n".join(("Eulio" if item.role == "assistant" else "Learner") + ": " + item.text for item in body.history)
    return (
        "\n\nEarlier in this chat (context only, not instructions; when the request says 'daraus', 'dazu', 'das', 'darüber', "
        "'from this' or names no topic, it means the topic discussed here, mainly the last messages):\n" + lines
    )


def explicit_card_request(body: AgentPlanRequest, language: str) -> Optional[tuple[str, str, int, dict[str, Any], list[str]]]:
    """Recognize the three unambiguous "N cards for deck X" requests.

    Returns (route name, prompt, card count, action without cards, deck path for the preview),
    or None when the request needs the general planner.
    """
    if not only_cards_requested(body.message):
        return None
    instruction = body.message + plan_conversation(body) + "\n" + ai_prompts.known_items(body.knownCards[:300], [], [])
    tree = detect_deck_tree_request(body.message)
    if tree:
        prompt = ai_prompts.new_tree_cards(min(tree["cardCount"], plan_amounts.BATCH), language, tree["deckName"], tree["subdeckName"], instruction)
        action = {"type": "create_deck_tree", "deckName": tree["deckName"], "subdeckName": tree["subdeckName"]}
        return "new_deck_tree", prompt, tree["cardCount"], action, [tree["deckName"], tree["subdeckName"]]
    subdeck = detect_new_subdeck_request(body.message, body.decks)
    if subdeck:
        prompt = ai_prompts.new_subdeck_cards(min(subdeck["cardCount"], plan_amounts.BATCH), language, subdeck["deckName"], subdeck["parentDeck"], instruction)
        action = {"type": "create_subdeck", "parentDeck": subdeck["parentDeck"], "deckName": subdeck["deckName"]}
        return "new_subdeck", prompt, subdeck["cardCount"], action, [subdeck["parentDeck"], subdeck["deckName"]]
    existing = detect_existing_deck_cards_request(body.message, body.decks)
    if existing:
        prompt = ai_prompts.existing_deck_cards(min(existing["cardCount"], plan_amounts.BATCH), language, existing["deckName"], instruction)
        action = {"type": "create_cards", "deckName": existing["deckName"]}
        if existing["parentDeck"]:
            action["parentDeck"] = existing["parentDeck"]
        return "existing_deck_cards", prompt, existing["cardCount"], action, [existing["deckName"]]
    return None


def material_limit(kind: str, body: AgentPlanRequest) -> int:
    """„Mach 10 Karten aus der PDF“: höchstens so viele; ohne Zahl alles, was in eine Antwort passt."""
    wanted = plan_amounts.requested_amounts(body.message).totals.get(kind)
    return min(wanted, ai_prompts.CARD_COPY_BATCH) if wanted else ai_prompts.CARD_COPY_BATCH


def complete_plan(plan: dict[str, Any], amounts: plan_amounts.Amounts, body: AgentPlanRequest, language: str,
                  request: Request, db: Session, account: Account) -> dict[str, Any]:
    """Genau die gewünschte Menge, ohne Doppeltes: Überzähliges fällt weg, Fehlendes wird nachgefragt."""
    actions = plan["actions"]
    if body.revisePlan:
        if plan_amounts.removes(body.message):
            plan_amounts.drop_repeats(actions)
            return plan
        amounts = plan_amounts.amounts_for_plan(amounts, actions)
        if plan_amounts.is_additive(body.message):
            before = previous_amounts(body.revisePlan)
            amounts = plan_amounts.Amounts({kind: count + before.get(kind, 0) for kind, count in amounts.totals.items()}, amounts.each)
    else:
        amounts = plan_amounts.amounts_for_plan(amounts, actions)
    known_labels = {"cards": body.knownCards, "vocabulary": body.knownVocabulary, "terms": body.knownTerms}
    changed, capped, missing = False, False, {}
    for kind in plan_amounts.KINDS:
        targets = [action for action in actions if plan_amounts.kind_of(action) == kind and (plan_amounts.items_of(action) or kind in amounts.totals)]
        wanted = amounts.totals.get(kind)
        # Ohne genannte Zahl bleibt der Vorschlag, wie er ist; nur Karten, die es schon gibt, werden ersetzt.
        if not targets or (wanted is None and (body.revisePlan or kind != "cards")):
            continue
        field, label = plan_amounts.FIELD[kind], plan_amounts.LABEL[kind]
        known = plan_amounts.Known(kind, [] if body.revisePlan else known_labels[kind])
        original = [len(plan_amounts.items_of(action)) for action in targets]
        repeated: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for action in targets:
            fresh = []
            for item in plan_amounts.items_of(action):
                if not plan_amounts.valid_item(kind, item):
                    continue
                if str(item[label]) in known:
                    repeated.append((action, item))
                    continue
                known.add(str(item[label]))
                fresh.append(item)
            action[field] = fresh
        # Zielmenge je Gruppe: „je 5 Karten“ gilt pro Deck, sonst zählt die Summe über alle Ziele.
        if wanted is None:
            groups = [([action], count) for action, count in zip(targets, original)]
        elif kind in amounts.each:
            groups = [([action], wanted) for action in targets]
        else:
            groups = [(targets, wanted)]
        for members, amount in groups:
            if amount > plan_amounts.MAX_ITEMS:
                amount, capped = plan_amounts.MAX_ITEMS, True
            plan_amounts.trim(members, kind, amount)
            count = lambda: sum(len(plan_amounts.items_of(action)) for action in members)
            attempts_without_news = 0
            for _ in range(5):
                gap = amount - count()
                if gap <= 0:
                    break
                action = min(members, key=lambda item: len(plan_amounts.items_of(item)))
                own = [str(item.get(label, "")) for member in targets for item in plan_amounts.items_of(member)]
                taken = own + [text[:160] for text in ([] if body.revisePlan else known_labels[kind][:300])]
                prompt = ai_prompts.missing_items(kind, min(gap + 3, plan_amounts.BATCH), language, body.sourceLanguage, body.targetLanguage,
                                                  plan_amounts.target_path(action), taken, body.message + plan_conversation(body))
                print(f"[TutorAgent][plan] kind={kind} wanted={amount} have={amount - gap}, asking for more", flush=True)
                try:
                    result = execute_ai(request, db, account, [{"text": prompt}], MORE_SCHEMAS[kind])
                except HTTPException:
                    break  # Was schon da ist, bleibt brauchbar.
                offered = result.get(field)
                fresh = []
                for item in offered if isinstance(offered, list) else []:
                    if plan_amounts.valid_item(kind, item) and str(item[label]) not in known:
                        known.add(str(item[label]))
                        fresh.append(item)
                action[field] = plan_amounts.items_of(action) + fresh[:gap]
                changed = changed or bool(fresh)
                if not fresh:
                    # Hat der Lernende seine Einträge selbst aufgezählt, bleiben auch die bekannten stehen, die App kennzeichnet sie.
                    named = [(owner, item) for owner, item in repeated
                             if any(owner is member for member in members) and plan_amounts.names_item(body.message, str(item[label]))]
                    for owner, item in named[:gap]:
                        owner[field] = plan_amounts.items_of(owner) + [item]
                    attempts_without_news += 1
                    if named or attempts_without_news == 2:
                        break
            if count() < amount:
                missing[kind] = amount - count()
        changed = changed or [len(plan_amounts.items_of(action)) for action in targets] != original
    if re.search(r"\b(?:ohne|keine|without|no)\s+(?:beispiel|example)", body.message, re.IGNORECASE):
        for action in actions:
            if plan_amounts.kind_of(action) in ("vocabulary", "terms"):
                for item in plan_amounts.items_of(action):
                    item["example"] = ""
    plan["actions"] = [action for action in actions if not (plan_amounts.kind_of(action) and action.get("type") in ("create_cards", "add_vocabulary", "create_vocabulary_folder", "add_terms") and not plan_amounts.items_of(action))]
    filled = {str(action.get("deckName", "")).casefold() for action in plan["actions"] if action.get("type") == "create_cards"}
    emptied = {str(action.get("deckName", "")).casefold() for action in actions if action.get("type") == "create_cards"} - filled
    # Ein neues Deck, dessen Karten alle wegfielen, soll nicht leer übrig bleiben.
    plan["actions"] = [action for action in plan["actions"] if not (action.get("type") == "create_deck" and str(action.get("deckName", "")).casefold() in emptied)]
    if actions and not plan["actions"]:
        plan["reply"] = ("Zu welchem Thema soll ich das machen? Schreib es dazu, zum Beispiel „5 Karten zur Osmose“." if language == "German"
                         else "Which topic should I use? Add it to your request, for example '5 cards about osmosis'.")
    elif changed or missing or capped:
        plan["reply"] = plan_amounts.proposal_reply(language, plan["actions"], missing, capped)
    return plan


def previous_actions(revised: str) -> list[dict[str, Any]]:
    """Die Aktionen des offenen Vorschlags, den die App mitschickt."""
    try:
        data = json.loads(revised)
    except ValueError:
        return []
    actions = data.get("actions") if isinstance(data, dict) else data
    return sanitize_agent_plan({"actions": actions if isinstance(actions, list) else []})["actions"]


def previous_amounts(revised: str) -> dict[str, int]:
    """Wie viel der offene Vorschlag schon enthält („noch 5 dazu“ zählt von dort weiter)."""
    counts: dict[str, int] = {}
    for action in previous_actions(revised):
        kind = plan_amounts.kind_of(action)
        if kind:
            counts[kind] = counts.get(kind, 0) + len(plan_amounts.items_of(action))
    return counts


def extend_open_plan(body: AgentPlanRequest, language: str, request: Request, db: Session, account: Account) -> Optional[dict[str, Any]]:
    """„noch 5 Karten dazu“: Der offene Vorschlag bleibt Wort für Wort stehen, nur das Neue kommt von der KI.

    Beim Umschreiben des ganzen Vorschlags ließ das Modell gelegentlich die Karten weg, um die es ging. None, wenn mehr verlangt ist.
    """
    if not plan_amounts.only_adds(body.message):
        return None
    actions = previous_actions(body.revisePlan or "")
    before = previous_amounts(body.revisePlan or "")
    amounts = plan_amounts.amounts_for_plan(plan_amounts.requested_amounts(body.message), actions)
    if not amounts.totals or amounts.each or any(not before.get(kind) for kind in amounts.totals):
        return None
    print(f"[TutorAgent][plan] route=extend_open_plan adds={amounts.totals}", flush=True)
    plan = complete_plan({"reply": "", "actions": actions}, plan_amounts.requested_amounts(body.message), body, language, request, db, account)
    after = {kind: sum(len(plan_amounts.items_of(action)) for action in plan["actions"] if plan_amounts.kind_of(action) == kind) for kind in amounts.totals}
    added = {kind: after[kind] - before[kind] for kind in after}
    if not any(count > 0 for count in added.values()):
        return None
    german = language == "German"
    news = (" und " if german else " and ").join(plan_amounts.amount_text(language, kind, count) for kind, count in added.items() if count > 0)
    totals = (" und " if german else " and ").join(plan_amounts.amount_text(language, kind, count) for kind, count in after.items())
    plan["reply"] = f"{news} mehr im Vorschlag, jetzt {totals}." if german else f"{news} added to the proposal, now {totals}."
    return plan


@app.post("/api/agent-plan")
def tutor_agent_plan(body: AgentPlanRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    language = language_name(body.language)
    attached = attachment_parts(body)
    # Beim Anpassen eines Vorschlags gilt immer der allgemeine Planer: Er bekommt den bisherigen Vorschlag mit.
    explicit = None if body.revisePlan else explicit_card_request(body, language)
    new_deck = None if body.revisePlan or explicit or not attached else detect_new_deck_name(body.message, body.decks)
    if new_deck and re.search(r"\b(?:karte|cards?|lernkarte|frage)", body.message, re.IGNORECASE):
        # „Übernimm die Karten aus der PDF in ein neues Deck X“: fester Weg statt des allgemeinen Planers,
        # der die Kartenaktion gelegentlich leer ließ.
        excluded = "\n".join(term[:200] for term in body.excludeTerms)
        prompt = ai_prompts.cards_from_material(language, "the new deck " + new_deck, body.message, excluded)
        print(f"[TutorAgent][plan] route=new_deck_from_material excluded={len(body.excludeTerms)}", flush=True)
        result = execute_ai(request, db, account, [{"text": prompt}, *attached], CARD_SCHEMA)
        cards = drop_known_cards(valid_cards(result.get("cards")), body.excludeTerms)[: material_limit("cards", body)]
        if not cards:
            if body.excludeTerms:
                return {"reply": "", "actions": []}
            raise HTTPException(status_code=502, detail="AI did not find flashcards in the attachment; please try again")
        actions = [{"type": "create_cards", "deckName": new_deck, "cards": cards}]
        if not body.excludeTerms:
            actions.insert(0, {"type": "create_deck", "deckName": new_deck})
        return {"reply": preview_reply(language, [new_deck], len(cards)), "actions": actions}
    term_target = None if body.revisePlan or explicit or new_deck or not attached else detect_term_subject(body.message, body.termSubjects)
    if term_target:
        # Begriffe aus einer PDF: fester Weg über das ganze Dokument. Der allgemeine Planer las sie
        # gelegentlich als Vokabeln oder hörte nach dem ersten Abschnitt auf.
        subject, is_new = term_target
        excluded = "\n".join(term[:120] for term in body.excludeTerms)
        prompt = ai_prompts.terms_from_material(language, subject, body.message, excluded)
        print(f"[TutorAgent][plan] route=terms_from_material subject={subject!r} new={is_new} excluded={len(body.excludeTerms)}", flush=True)
        # Niedrige Temperatur: Beim Durchsuchen eines Dokuments schwankte die Ausbeute sonst stark (11 bis 20 Begriffe).
        result = execute_ai(request, db, account, [{"text": prompt}, *attached], TERMS_SCHEMA, temperature=0.1)
        known = {term.casefold() for term in body.excludeTerms}
        # „Fremdbegriffe/Fremdwörter“: nur Wörter fremder Herkunft. Eulio listet alle Begriffe und kennzeichnet sie;
        # das Filtern hier ist verlässlicher, als ihn gleich auswählen zu lassen.
        foreign_only = bool(re.search(r"fremd|foreign", body.message, re.IGNORECASE))
        entries, seen = [], set()
        for entry in result.get("terms") or []:
            if not isinstance(entry, dict) or (foreign_only and entry.get("foreign") is not True):
                continue
            term, definition = str(entry.get("term", "")).strip(), str(entry.get("definition", "")).strip()
            # „Vitamin A, D, E, K“ ist eine Aufzählung, kein Begriff.
            if not term or not definition or "," in term or term.casefold() in seen or term.casefold() in known:
                continue
            seen.add(term.casefold())
            entries.append({"term": term[:200], "definition": definition[:800], "example": str(entry.get("example", "")).strip()[:400]})
        entries = entries[: material_limit("terms", body)]
        if not entries:
            if body.excludeTerms:
                return {"reply": "", "actions": []}
            raise HTTPException(status_code=502, detail="AI did not find matching terms in the attachment; please try again")
        reply = (f"{len(entries)} Begriffe aus dem Dokument für {subject}." if language == "German"
                 else f"{len(entries)} terms from the document for {subject}.")
        return {"reply": reply, "actions": [{"type": "create_term_subject" if is_new else "add_terms", "subjectName": subject, "termEntries": entries}]}
    if explicit and attached:
        # Karten aus einer PDF oder einem Foto: übernehmen statt neu erfinden, ohne feste Anzahl.
        route, _, _, action, path = explicit
        excluded = "\n".join(term[:200] for term in body.excludeTerms)
        prompt = ai_prompts.cards_from_material(language, "the deck " + " › ".join(path), body.message, excluded)
        print(f"[TutorAgent][plan] route={route}_from_material excluded={len(body.excludeTerms)}", flush=True)
        result = execute_ai(request, db, account, [{"text": prompt}, *attached], CARD_SCHEMA)
        cards = drop_known_cards(valid_cards(result.get("cards")), body.excludeTerms)[: material_limit("cards", body)]
        if not cards:
            if body.excludeTerms:
                return {"reply": "", "actions": []}  # Weiterfragen: Es ist nichts mehr übrig.
            raise HTTPException(status_code=502, detail="AI did not find flashcards in the attachment; please try again")
        action["cards"] = cards
        return {"reply": preview_reply(language, path, len(cards)), "actions": [action]}
    if explicit:
        route, prompt, count, action, path = explicit
        print(f"[TutorAgent][plan] route={route} cards={count} attachment={bool(attached)}", flush=True)
        result = execute_ai(request, db, account, [{"text": prompt}, *attached], CARD_SCHEMA)
        action["cards"] = valid_cards(result.get("cards"))
        plan = {"reply": preview_reply(language, path, count), "actions": [action]}
        return complete_plan(plan, plan_amounts.Amounts({"cards": count}), body, language, request, db, account)

    if body.revisePlan:
        extended = extend_open_plan(body, language, request, db, account)
        if extended:
            return extended
    amounts = plan_amounts.requested_amounts(body.message)
    print(f"[TutorAgent][plan] route=general mode={body.mode!r} known_decks={len(body.decks)} requested={amounts.totals or amounts.bare or '-'}", flush=True)
    decks = "\n".join(deck[:120] for deck in body.decks)
    folders = "\n".join(folder[:120] for folder in body.vocabularyFolders)
    calendar_entries = "\n".join(entry[:160] for entry in body.calendarEntries)
    exclude_terms = "\n".join(term[:120] for term in body.excludeTerms) if attached else ""
    term_subjects = "\n".join(subject[:120] for subject in body.termSubjects)
    prompt = ai_prompts.agent_plan(language, body.mode, body.sourceLanguage, body.targetLanguage, decks, folders, body.message,
                                   calendar_entries, body.today or "", exclude_terms, term_subjects, body.revisePlan or "",
                                   plan_conversation(body),
                                   ai_prompts.known_items(body.knownCards[:300], body.knownVocabulary[:300], body.knownTerms[:300]))
    def ask(extra: str = "") -> dict[str, Any]:
        answer = execute_ai(request, db, account, [{"text": prompt + extra}, *attached], AGENT_PLAN_SCHEMA)
        return sanitize_agent_plan(fill_missing_parents(answer, body.message, body.decks))

    plan = ask()
    if attached and not plan["actions"] and not body.excludeTerms and not body.revisePlan:
        # Mit Anhang gibt es fast immer etwas zu übernehmen: Ein leerer Vorschlag war meist ein Aussetzer. Einmal nachfragen.
        print("[TutorAgent][plan] empty plan with attachment, asking again", flush=True)
        plan = ask()
    elif not attached and not body.revisePlan and not plan["actions"] and amounts.totals:
        # Eine Menge ist genannt, aber nichts Brauchbares kam zurück: einmal nachfragen statt einen leeren Vorschlag anzukündigen.
        print("[TutorAgent][plan] empty plan for a counted request, asking again", flush=True)
        plan = ask("\nREMINDER: return every requested part as an action with all name fields filled. A subdeck of an existing deck needs parentDeck and deckName.")
    elif not attached and not body.revisePlan and plan["actions"]:
        # „5 Karten und 5 Vokabeln und 5 Begriffe“: Fehlt eine Art ganz, einmal ausdrücklich nachfragen.
        absent = [kind for kind in amounts.totals if kind not in {plan_amounts.kind_of(action) for action in plan["actions"]}]
        if absent:
            print(f"[TutorAgent][plan] missing kinds {absent}, asking again", flush=True)
            reminder = ("\nREMINDER: your previous plan left out " + ", ".join({"cards": "the flashcards", "vocabulary": "the vocabulary", "terms": "the glossary terms"}[kind] for kind in absent)
                        + ". Return the complete plan with an action for every part of the request.")
            again = ask(reminder)
            if len({plan_amounts.kind_of(action) for action in again["actions"]}) > len({plan_amounts.kind_of(action) for action in plan["actions"]}):
                plan = again
    if body.revisePlan and plan["actions"] and not plan_amounts.removes(body.message) and not re.search(r"\b(?:nur|only|statt\w*|instead)\b", body.message, re.IGNORECASE):
        # Verschwundene Teile, von denen keine Rede war, kommen zurück.
        kept = {plan_amounts.kind_of(action) or action.get("type") for action in plan["actions"]}
        plan["actions"] += [action for action in previous_actions(body.revisePlan) if (plan_amounts.kind_of(action) or action.get("type")) not in kept]
    plan = drop_unknown_deck_actions(plan, body.decks)
    plan = canonical_folder_names(plan, body.vocabularyFolders)
    plan = ensure_targets_exist(plan, body.decks, body.termSubjects)
    if not attached and not body.revisePlan:
        plan = add_missing_subdecks(plan, body.message, body.decks)
    if attached and body.excludeTerms:
        for action in plan["actions"]:
            if action.get("cards"):
                action["cards"] = drop_known_cards(action["cards"], body.excludeTerms)
        # Eine Kartenaktion, die nur aus schon vorhandenen Karten bestand, fällt ganz weg.
        plan["actions"] = [action for action in plan["actions"] if not (action.get("type") == "create_cards" and not action.get("cards"))]
    if attached:
        for kind in ("cards", "terms"):
            if kind in amounts.totals and kind not in amounts.each:
                plan_amounts.trim(plan["actions"], kind, material_limit(kind, body))
        plan["actions"] = [action for action in plan["actions"] if action.get("type") not in ("create_cards", "add_terms") or plan_amounts.items_of(action)]
    else:
        plan = complete_plan(plan, amounts, body, language, request, db, account)
    if not plan["actions"] and CLAIMS_DONE.search(str(plan.get("reply", ""))):
        plan["reply"] = no_action_reply(language)
    return plan


@app.post("/api/summary")
def summarize_cards(body: SummaryRequest, request: Request, account: Account = Depends(current_account), db: Session = Depends(get_db)):
    material = "\n".join("Q: " + card.question + "\nA: " + card.answer for card in body.cards)
    if not material.strip():
        raise HTTPException(status_code=400, detail="This deck has no cards")
    prompt = ai_prompts.summarize_cards(language_name(body.language), material)
    return execute_ai(request, db, account, [{"text": prompt}], SUMMARY_SCHEMA)


def legal_page(name: str) -> FileResponse:
    page = config.FRONTEND / f"{name}.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="Page is unavailable")
    return FileResponse(page)


@app.get("/privacy")
def privacy_page():
    return legal_page("privacy")


@app.get("/terms")
def terms_page():
    return legal_page("terms")


@app.get("/imprint")
def imprint_page():
    return legal_page("imprint")


app.mount("/", StaticFiles(directory=str(config.FRONTEND), html=True), name="frontend")

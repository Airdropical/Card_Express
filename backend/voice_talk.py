"""Spoken conversations with Eulio (Gemini Live API).

The app talks to Google directly, with a token that is valid for one conversation only. Model, voice, instructions and
study material are fixed inside that token, so the device can neither read the API key nor change Eulio's role.
Google closes the connection when the token expires; that is what enforces the time limit.
The audio never passes through this server and nothing that was said is stored.
"""

from __future__ import annotations

import json
import socket
import secrets
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from typing import Any, Literal, Optional
from uuid import UUID

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

import ai_prompts
import config
from ai_client import is_unlimited
from db import Account, VoiceTalk, utcnow
from rate_limit import fail_rate_limit

TOKEN_URL = "https://generativelanguage.googleapis.com/v1beta/auth_tokens"
SOCKET_URL = (
    "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta."
    "GenerativeService.BidiGenerateContentConstrained"
)
ADVISORY_LOCK_NAMESPACE = 74190322
# Too little time for a sensible conversation.
MIN_TALK_SECONDS = 30
# Connecting and saying goodbye may take a little longer than the counted time.
TOKEN_SLACK_SECONDS = 25


class VoiceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    front: str = Field(min_length=1, max_length=200)
    back: str = Field(min_length=1, max_length=500)


class VoiceTalkRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["vocabulary", "terms"]
    mode: Literal["quiz", "conversation", "explain"]
    title: str = Field(default="", max_length=120)
    language: str = Field(default="German", max_length=40)
    sourceLanguage: str = Field(default="", max_length=40)
    targetLanguage: str = Field(default="", max_length=40)
    # The app offers Leda (female) and Charon (male); the others are sent by older versions.
    voice: Literal["Achernar", "Leda", "Achird", "Charon"] = "Leda"
    items: list[VoiceItem] = Field(min_length=1, max_length=150)


class VoiceTalkEnd(BaseModel):
    """What the app measured. Token counts are those Google reported to the app."""

    model_config = ConfigDict(extra="forbid")
    seconds: int = Field(ge=0, le=86_400)
    textInputTokens: int = Field(default=0, ge=0, le=100_000_000)
    audioInputTokens: int = Field(default=0, ge=0, le=100_000_000)
    textOutputTokens: int = Field(default=0, ge=0, le=100_000_000)
    audioOutputTokens: int = Field(default=0, ge=0, le=100_000_000)


class VoiceLine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    text: str = Field(max_length=4_000)


class VoiceReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: str = Field(default="German", max_length=40)
    items: list[VoiceItem] = Field(min_length=1, max_length=150)
    lines: list[VoiceLine] = Field(min_length=1, max_length=400)


REVIEW_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "practiced": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
            "item": {"type": "INTEGER", "description": "Number of the item in the list"},
            "result": {"type": "STRING", "enum": ["known", "unsure", "unknown"]},
            "note": {"type": "STRING", "description": "What went wrong, at most 12 words. Empty when known."},
        }, "required": ["item", "result", "note"]}},
    },
    "required": ["summary", "practiced"],
}


def allowed(account: Account) -> bool:
    """While this is being tried out, only the operator accounts can use it."""
    return bool(config.GEMINI_API_KEY) and (config.VOICE_TALK_FOR_ALL or is_unlimited(account))


def _used_seconds(db: Session, account: Account) -> int:
    since = utcnow() - timedelta(hours=24)
    # A conversation whose end was never reported counts with everything it could have used.
    return int(db.scalar(
        select(func.coalesce(func.sum(func.coalesce(VoiceTalk.used_seconds, VoiceTalk.reserved_seconds)), 0))
        .where(VoiceTalk.account_id == account.id, VoiceTalk.created_at >= since)
    ) or 0)


def remaining_seconds(db: Session, account: Account) -> int:
    return max(0, config.VOICE_DAILY_SECONDS - _used_seconds(db, account))


def status_for(db: Session, account: Account) -> dict[str, Any]:
    enabled = allowed(account)
    return {"enabled": enabled, "remainingSeconds": remaining_seconds(db, account) if enabled else 0, "dailySeconds": config.VOICE_DAILY_SECONDS}


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def live_setup(body: VoiceTalkRequest) -> dict[str, Any]:
    instructions = ai_prompts.voice_talk(
        body.source, body.mode, body.title.strip(), body.language, body.sourceLanguage.strip(), body.targetLanguage.strip(),
        [(item.front, item.back) for item in body.items],
    )
    return {
        "model": "models/" + config.VOICE_TALK_MODEL,
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {
                "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": body.voice}},
                "languageCode": "en-US" if body.language == "English" else "de-DE",
            },
        },
        "systemInstruction": {"parts": [{"text": instructions}]},
        # Learners pause to think: wait longer than the default before answering.
        "realtimeInputConfig": {"automaticActivityDetection": {"silenceDurationMs": 800}},
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
    }


def create_token(setup: dict[str, Any], seconds: int) -> str:
    now = utcnow()
    body = {
        "uses": 1,
        "newSessionExpireTime": _iso(now + timedelta(seconds=60)),
        "expireTime": _iso(now + timedelta(seconds=seconds + TOKEN_SLACK_SECONDS)),
        "bidiGenerateContentSetup": setup,
    }
    request = urllib.request.Request(
        TOKEN_URL, data=json.dumps(body, ensure_ascii=False).encode(), method="POST",
        headers={"Content-Type": "application/json", "x-goog-api-key": config.GEMINI_API_KEY},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            token = json.loads(response.read()).get("name")
    except urllib.error.HTTPError as error:
        # Only the status: the body can repeat the learner's material.
        print(f"[voice] token request failed: HTTP {error.code}", flush=True)
        raise HTTPException(status_code=503, detail="Voice service is temporarily unavailable") from None
    except (urllib.error.URLError, socket.timeout, TimeoutError, ValueError):
        raise HTTPException(status_code=503, detail="Voice service could not be reached") from None
    if not isinstance(token, str) or not token:
        raise HTTPException(status_code=503, detail="Voice service is temporarily unavailable")
    return token


def start(request: Request, db: Session, account: Account, body: VoiceTalkRequest) -> dict[str, Any]:
    if not config.GEMINI_API_KEY:
        raise HTTPException(status_code=503, detail="Voice service is not configured")
    if not allowed(account):
        raise HTTPException(status_code=403, detail="Voice talks are not enabled for this account")
    fail_rate_limit(db, request, "voice-talk", limit=6, window_seconds=60, subject=str(account.id), by_ip=False)
    # One reservation at a time per account, so that parallel requests cannot exceed the daily time.
    db.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, hashtext(:account))"),
        {"namespace": ADVISORY_LOCK_NAMESPACE, "account": str(account.id)},
    )
    seconds = min(remaining_seconds(db, account), config.VOICE_MAX_TALK_SECONDS)
    if seconds < MIN_TALK_SECONDS:
        db.rollback()
        raise HTTPException(status_code=429, detail="Daily voice limit reached")
    talk = VoiceTalk(
        id=UUID(bytes=secrets.token_bytes(16), version=4), account_id=account.id, created_at=utcnow(),
        reserved_seconds=seconds, model=config.VOICE_TALK_MODEL,
    )
    db.add(talk)
    db.commit()
    try:
        token = create_token(live_setup(body), seconds)
    except HTTPException:
        talk.used_seconds = 0
        db.commit()
        raise
    return {"id": str(talk.id), "url": SOCKET_URL, "token": token, "model": "models/" + config.VOICE_TALK_MODEL, "seconds": seconds}


def cost(body: VoiceTalkEnd) -> float:
    return (
        body.textInputTokens * config.VOICE_TEXT_INPUT_USD_PER_MILLION
        + body.audioInputTokens * config.VOICE_AUDIO_INPUT_USD_PER_MILLION
        + body.textOutputTokens * config.VOICE_TEXT_OUTPUT_USD_PER_MILLION
        + body.audioOutputTokens * config.VOICE_AUDIO_OUTPUT_USD_PER_MILLION
    ) / 1_000_000


def finish(db: Session, account: Account, talk_id: UUID, body: VoiceTalkEnd) -> dict[str, Any]:
    talk: Optional[VoiceTalk] = db.scalar(
        select(VoiceTalk).where(VoiceTalk.id == talk_id, VoiceTalk.account_id == account.id).with_for_update()
    )
    if talk is None:
        raise HTTPException(status_code=404, detail="Unknown conversation")
    # Reported once; a repeated report changes nothing.
    if talk.used_seconds is None:
        talk.used_seconds = min(body.seconds, talk.reserved_seconds)
        talk.input_tokens = min(body.textInputTokens + body.audioInputTokens, 2_000_000_000)
        talk.output_tokens = min(body.textOutputTokens + body.audioOutputTokens, 2_000_000_000)
        talk.cost = cost(body)
    result = {"seconds": talk.used_seconds, "costUsd": round(float(talk.cost or 0), 4)}
    db.commit()
    return {**result, "remainingSeconds": remaining_seconds(db, account)}


def clean_review(result: dict[str, Any], count: int) -> dict[str, Any]:
    """Only items that exist, each once."""
    practiced, seen = [], set()
    for entry in result.get("practiced") or []:
        number = entry.get("item") if isinstance(entry, dict) else None
        if not isinstance(number, int) or not 1 <= number <= count or number in seen or entry.get("result") not in ("known", "unsure", "unknown"):
            continue
        seen.add(number)
        note = "" if entry["result"] == "known" else str(entry.get("note") or "").strip()[:200]
        practiced.append({"item": number - 1, "result": entry["result"], "note": note})
    return {"summary": str(result.get("summary") or "").strip()[:600], "practiced": practiced}

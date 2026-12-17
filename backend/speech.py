"""Natural read-aloud voices (Google Cloud Text-to-Speech, Chirp 3 HD) with a shared cache and character limits.

Every word is generated once per voice and language, stored without a link to the account that asked for it,
and served from the database afterwards.
"""

from __future__ import annotations

import base64
import hashlib
import json
import random
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, Optional
from uuid import UUID

import jwt
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

import config
from ai_client import is_unlimited
from db import Account, SpeechClip, SpeechUsage, utcnow
from rate_limit import fail_rate_limit

TOKEN_URL = "https://oauth2.googleapis.com/token"
SYNTHESIZE_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
TOKEN_LIFETIME_SECONDS = 50 * 60
# Part of the cache key: raise it when the voice model or the audio settings change.
CACHE_VERSION = "chirp3-hd-1"
MAX_TEXT_LENGTH = 300
CLEANUP_EVERY = 200

# What the app sends -> what Google calls it.
LANGUAGES = {
    "de-DE": "de-DE", "en-GB": "en-GB", "en-US": "en-US", "fr-FR": "fr-FR", "es-ES": "es-ES", "it-IT": "it-IT",
    "nl-NL": "nl-NL", "ja-JP": "ja-JP", "ko-KR": "ko-KR", "zh-CN": "cmn-CN", "tr-TR": "tr-TR", "ar-SA": "ar-XA",
    "pl-PL": "pl-PL", "sv-SE": "sv-SE", "da-DK": "da-DK", "nb-NO": "nb-NO",
    "ru-RU": "ru-RU", "pt-BR": "pt-BR", "fi-FI": "fi-FI", "uk-UA": "uk-UA", "el-GR": "el-GR", "cs-CZ": "cs-CZ",
    "hr-HR": "hr-HR", "hu-HU": "hu-HU", "ro-RO": "ro-RO",
}
# Google offers only eight voices in Russian: the closest match for a voice that is missing there.
SUBSTITUTES = {"ru-RU": {"Achernar": "Aoede", "Achird": "Puck"}}

_token: Optional[str] = None
_token_issued_at = 0.0
_token_lock = threading.Lock()


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    language: str = Field(max_length=12)
    voice: Literal["Achernar", "Leda", "Achird"] = "Leda"


def _unavailable() -> HTTPException:
    return HTTPException(status_code=502, detail="Speech is temporarily unavailable")


def credentials() -> dict[str, Any]:
    """The service account key: its JSON text (Railway) or, for local development, the path of the file."""
    value = config.GOOGLE_TTS_CREDENTIALS
    if not value:
        raise HTTPException(status_code=503, detail="Speech is not configured")
    try:
        if not value.startswith("{"):
            value = Path(value).expanduser().read_text()
        # strict=False: some dashboards turn the \n inside the private key into real line breaks.
        key = json.loads(value, strict=False)
        if not key["client_email"] or not key["private_key"]:
            raise ValueError
        return key
    except (OSError, ValueError, KeyError, TypeError):
        # Never log the value itself.
        print("[speech] GOOGLE_TTS_CREDENTIALS is not a valid service account key", flush=True)
        raise HTTPException(status_code=503, detail="Speech is not configured")


def _post(url: str, body: bytes, headers: dict[str, str]) -> dict[str, Any]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.load(response)


def _access_token() -> str:
    global _token, _token_issued_at
    with _token_lock:
        if _token is None or time.time() - _token_issued_at > TOKEN_LIFETIME_SECONDS:
            key = credentials()
            now = int(time.time())
            assertion = jwt.encode(
                {"iss": key["client_email"], "scope": "https://www.googleapis.com/auth/cloud-platform", "aud": TOKEN_URL, "iat": now, "exp": now + 3600},
                key["private_key"], algorithm="RS256",
            )
            form = urllib.parse.urlencode({"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion})
            _token = _post(TOKEN_URL, form.encode(), {"Content-Type": "application/x-www-form-urlencoded"})["access_token"]
            _token_issued_at = now
        return _token


def synthesize(text: str, language: str, voice: str) -> bytes:
    """MP3 audio from Google. Raises HTTPException; the text is never logged."""
    global _token
    body = json.dumps({
        "input": {"text": text},
        "voice": {"languageCode": language, "name": f"{language}-Chirp3-HD-{voice}"},
        "audioConfig": {"audioEncoding": "MP3", "sampleRateHertz": 24000},
    }).encode()
    try:
        result = _post(SYNTHESIZE_URL, body, {"Authorization": f"Bearer {_access_token()}", "Content-Type": "application/json"})
        audio = base64.b64decode(result["audioContent"])
    except HTTPException:
        raise
    except urllib.error.HTTPError as error:
        print(f"[speech] Google answered HTTP {error.code}", flush=True)
        if error.code == 401:
            _token = None
        raise _unavailable()
    except Exception as error:  # Network, key or response problems all mean the same to the app: use the device voice.
        print(f"[speech] request failed: {type(error).__name__}", flush=True)
        raise _unavailable()
    if not audio:
        raise _unavailable()
    return audio


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).split())


def cache_key(text: str, language: str, voice: str) -> str:
    return hashlib.sha256("\n".join((CACHE_VERSION, language, voice, text)).encode()).hexdigest()


def _periods(account: Account) -> list[tuple[str, str, int, str]]:
    """Counters to raise, always in this order so parallel requests cannot block each other."""
    now = utcnow()
    result = [("all", now.strftime("%Y-%m"), config.SPEECH_MONTHLY_CHARACTER_LIMIT, "Speech capacity reached")]
    if not is_unlimited(account):
        result.append((str(account.id), now.strftime("%Y-%m-%d"), config.SPEECH_DAILY_CHARACTER_LIMIT, "Daily speech limit reached"))
    return result


def _reserve(db: Session, periods: list[tuple[str, str, int, str]], characters: int) -> None:
    for subject, period, limit, message in periods:
        used = db.execute(
            insert(SpeechUsage).values(subject=subject, period=period, characters=characters)
            .on_conflict_do_update(
                index_elements=[SpeechUsage.subject, SpeechUsage.period],
                set_={"characters": SpeechUsage.characters + characters, "updated_at": utcnow()},
            ).returning(SpeechUsage.characters)
        ).scalar_one()
        if used > limit:
            db.rollback()
            raise HTTPException(status_code=429, detail=message)
    db.commit()


def _release(db: Session, periods: list[tuple[str, str, int, str]], characters: int) -> None:
    for subject, period, _, _ in periods:
        db.execute(
            update(SpeechUsage).where(SpeechUsage.subject == subject, SpeechUsage.period == period)
            .values(characters=SpeechUsage.characters - characters)
        )
    db.commit()


def forget_account(db: Session, account_id: UUID) -> None:
    db.execute(delete(SpeechUsage).where(SpeechUsage.subject == str(account_id)))


def _clean_up(db: Session) -> None:
    db.execute(delete(SpeechClip).where(SpeechClip.created_at < utcnow() - timedelta(days=365)))
    db.execute(delete(SpeechUsage).where(SpeechUsage.updated_at < utcnow() - timedelta(days=62)))
    db.commit()


def audio_for(request: Request, db: Session, account: Account, body: SpeechRequest) -> bytes:
    language = LANGUAGES.get(body.language)
    text = normalized(body.text)
    if language is None:
        raise HTTPException(status_code=400, detail="Unsupported speech language")
    if not any(character.isalnum() for character in text):
        raise HTTPException(status_code=400, detail="Nothing to read aloud")
    fail_rate_limit(db, request, "speech", limit=config.SPEECH_RATE_LIMIT_PER_MINUTE, window_seconds=60, subject=str(account.id), by_ip=False)

    voice = SUBSTITUTES.get(language, {}).get(body.voice, body.voice)
    key = cache_key(text, language, voice)
    stored = db.execute(select(SpeechClip.audio).where(SpeechClip.key == key)).scalar_one_or_none()
    if stored is not None:
        return stored
    if not config.GOOGLE_TTS_CREDENTIALS:
        raise HTTPException(status_code=503, detail="Speech is not configured")

    periods = _periods(account)
    # Commits, so no database connection or lock is held while Google answers.
    _reserve(db, periods, len(text))
    try:
        audio = synthesize(text, language, voice)
    except Exception:
        _release(db, periods, len(text))
        raise
    db.execute(insert(SpeechClip).values(key=key, audio=audio).on_conflict_do_nothing(index_elements=[SpeechClip.key]))
    db.commit()
    if random.randrange(CLEANUP_EVERY) == 0:
        _clean_up(db)
    return audio

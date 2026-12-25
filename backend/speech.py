"""Natural read-aloud voices (Google Cloud Text-to-Speech, Chirp 3 HD) with a shared cache and character limits.

Every word is generated once per voice and language, stored without a link to the account that asked for it,
and served from the database afterwards.

Chirp is unreliable with single words: now and then a clip is empty, misses a sound, ends in a breath or continues
with invented speech. Short texts are therefore spoken three times in one request. Only if all three takes agree
is one of them cut out and used; otherwise the request is repeated and finally a plainer, stable voice steps in.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import random
import socket
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import wave
from array import array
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
CACHE_VERSION = "chirp3-hd-2"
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

# Short texts (words, phrases) are repeated and checked; longer ones give Chirp enough context.
REPEATED_TEXT_LENGTH = 40
ATTEMPTS = 3
# The app waits five seconds. An attempt that takes long is inventing speech anyway, and after the deadline none is started.
ATTEMPT_TIMEOUT_SECONDS = 2
ATTEMPTS_DEADLINE_SECONDS = 2
SAMPLE_RATE = 24000
FRAME = SAMPLE_RATE // 100  # 10 ms
# WaveNet voices (female, male) for words Chirp does not get right. Some languages have only a female one; Croatian has none.
STABLE_VOICES = {
    "ar-XA": "AB", "cmn-CN": "AB", "cs-CZ": "BB", "da-DK": "FG", "de-DE": "GH", "el-GR": "BB", "en-GB": "CB", "en-US": "CD",
    "es-ES": "FG", "fi-FI": "BB", "fr-FR": "FG", "hu-HU": "BB", "it-IT": "EF", "ja-JP": "AC", "ko-KR": "AC", "nb-NO": "FG",
    "nl-NL": "FG", "pl-PL": "FG", "pt-BR": "AB", "ro-RO": "BB", "ru-RU": "CD", "sv-SE": "AC", "tr-TR": "AB", "uk-UA": "BB",
}
MALE_VOICES = {"Achird", "Charon", "Puck"}

_token: Optional[str] = None
_token_issued_at = 0.0
_token_lock = threading.Lock()


class SpeechRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    language: str = Field(max_length=12)
    # Charon only speaks in conversations; the settings play a sample of it.
    voice: Literal["Achernar", "Leda", "Achird", "Charon"] = "Leda"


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


def _post(url: str, body: bytes, headers: dict[str, str], timeout: float = 12) -> dict[str, Any]:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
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


def _request_audio(text: str, language: str, voice: str, encoding: str, timeout: float = 12) -> bytes:
    """Audio from Google. Raises HTTPException, or socket.timeout; the text is never logged."""
    global _token
    body = json.dumps({
        "input": {"text": text},
        "voice": {"languageCode": language, "name": f"{language}-{voice}"},
        "audioConfig": {"audioEncoding": encoding, "sampleRateHertz": SAMPLE_RATE},
    }).encode()
    try:
        result = _post(SYNTHESIZE_URL, body, {"Authorization": f"Bearer {_access_token()}", "Content-Type": "application/json"}, timeout)
        audio = base64.b64decode(result["audioContent"])
    except (HTTPException, socket.timeout):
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


def _samples(audio: bytes) -> array:
    with wave.open(io.BytesIO(audio)) as file:
        samples = array("h", file.readframes(file.getnframes()))
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _loud_frames(samples: array) -> list[int]:
    """The 10 ms frames that contain speech, not silence or breathing."""
    levels = [10 * math.log10(sum(x * x for x in samples[i:i + FRAME]) / FRAME + 1) for i in range(0, len(samples) - FRAME + 1, FRAME)]
    peak = max(levels, default=0)
    return [i for i, level in enumerate(levels) if level > peak - 26] if peak >= 55 else []


def _cut(samples: array, first: int, last: int) -> bytes:
    """The frames first...last as WAV, with a short margin for soft sounds that fades out before the next breath."""
    clip = samples[max(0, first - 6) * FRAME:(last + 19) * FRAME]
    fade_in, fade_out = min(2 * FRAME, len(clip)), min(12 * FRAME, len(clip))
    for i in range(fade_in):
        clip[i] = int(clip[i] * i / fade_in)
    for i in range(fade_out):
        clip[-1 - i] = int(clip[-1 - i] * i / fade_out)
    if sys.byteorder == "big":
        clip.byteswap()
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(SAMPLE_RATE)
        file.writeframes(clip.tobytes())
    return output.getvalue()


def best_take(audio: bytes, text: str) -> Optional[bytes]:
    """One of the three takes in the recording, or None unless all three sound equally long and plausible."""
    samples = _samples(audio)
    loud = _loud_frames(samples)
    # The two longest pauses separate the takes; pauses inside a phrase are shorter.
    pauses = sorted(sorted(range(1, len(loud)), key=lambda i: loud[i] - loud[i - 1])[-2:])
    if len(pauses) < 2 or any(loud[i] - loud[i - 1] < 25 for i in pauses):
        return None
    first, second = pauses
    takes = [(loud[0], loud[first - 1]), (loud[first], loud[second - 1]), (loud[second], loud[-1])]
    takes.sort(key=lambda take: take[1] - take[0])
    shortest, middle, longest = (last - start + 1 for start, last in takes)
    tolerance = max(8, middle // 4)
    if not 12 <= middle <= 60 + 35 * len(text) or middle - shortest > tolerance or longest - middle > tolerance:
        return None
    return _cut(samples, *takes[1])


def _final_audio(text: str, language: str, voice: str, encoding: str) -> bytes:
    try:
        return _request_audio(text, language, voice, encoding)
    except socket.timeout:
        print("[speech] Google did not answer in time", flush=True)
        raise _unavailable()


def synthesize(text: str, language: str, voice: str) -> tuple[bytes, int]:
    """The audio and the number of characters sent to Google for it."""
    if len(text) > REPEATED_TEXT_LENGTH:
        return _final_audio(text, language, f"Chirp3-HD-{voice}", "MP3"), len(text)
    source, stable = repeated(text), STABLE_VOICES.get(language)
    started, characters = time.monotonic(), 0
    for attempt in range(0 if stable and is_tiny(text) else ATTEMPTS):
        if attempt and time.monotonic() - started > ATTEMPTS_DEADLINE_SECONDS:
            break
        characters += len(source)
        try:
            audio = _request_audio(source, language, f"Chirp3-HD-{voice}", "LINEAR16", ATTEMPT_TIMEOUT_SECONDS)
        except socket.timeout:
            continue
        take = best_take(audio, text)
        if take is not None:
            return take, characters
    if stable is None:
        # 422 concerns only this text: the app uses the device voice for it and keeps asking for others.
        raise HTTPException(status_code=422, detail="No reliable recording for this text")
    samples = _samples(_final_audio(text, language, f"Wavenet-{stable[voice in MALE_VOICES]}", "LINEAR16"))
    loud = _loud_frames(samples)
    if not loud:
        raise _unavailable()
    return _cut(samples, loud[0], loud[-1]), characters + len(text)


def is_tiny(text: str) -> bool:
    """One or two letters ("Ei", "Я") or a single Asian character: Chirp gets these wrong most often."""
    letters = [character for character in text if character.isalnum()]
    return len(letters) <= (1 if any(character >= "\u3000" for character in letters) else 2)


def repeated(text: str) -> str:
    # Paragraphs instead of Google's pause commands, which ten of the languages do not support.
    return "\n\n".join([text if text[-1] in ".!?。！？…" else text + "."] * 3)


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
    reserved = len(text) if len(text) > REPEATED_TEXT_LENGTH else len(repeated(text))
    # Commits, so no database connection or lock is held while Google answers.
    _reserve(db, periods, reserved)
    try:
        audio, used = synthesize(text, language, voice)
    except Exception:
        _release(db, periods, reserved)
        raise
    if used != reserved:  # Further attempts count as well.
        _release(db, periods, reserved - used)
    db.execute(insert(SpeechClip).values(key=key, audio=audio).on_conflict_do_nothing(index_elements=[SpeechClip.key]))
    db.commit()
    if random.randrange(CLEANUP_EVERY) == 0:
        _clean_up(db)
    return audio

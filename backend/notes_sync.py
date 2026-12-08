"""Sync of notes and note folders between the Notizen app on several devices.

One request does both directions: the app sends what changed locally, the server answers with everything
that changed since the app's last cursor. When two devices edited the same note, the newer edit wins
(by the note's own `updatedAt`). Notes deleted for good stay as tombstones so other devices remove them too.
Locked notes never reach the server: the app does not send them.
"""

from __future__ import annotations

import base64
import binascii
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from db import Account, SavedTerm, SyncedNote, SyncedNoteFolder, utcnow

MAX_RICH_DATA_CHARS = 2_000_000  # base64; about 1.5 MB per note document


class NoteIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    title: str = Field(default="", max_length=500)
    richData: str = Field(default="", max_length=MAX_RICH_DATA_CHARS)
    plainText: str = Field(default="", max_length=400_000)
    colorIndex: int = Field(default=0, ge=0, le=50)
    isPinned: bool = False
    createdAt: datetime
    updatedAt: datetime
    deletedAt: Optional[datetime] = None
    folderID: Optional[UUID] = None


class FolderIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    name: str = Field(default="", max_length=200)
    parentID: Optional[UUID] = None
    kind: Optional[str] = Field(default=None, max_length=16)
    createdAt: datetime


class NotesSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cursor: Optional[str] = Field(default=None, max_length=64)
    notes: list[NoteIn] = Field(default_factory=list, max_length=200)
    folders: list[FolderIn] = Field(default_factory=list, max_length=200)
    removedNotes: list[UUID] = Field(default_factory=list, max_length=2_000)
    removedFolders: list[UUID] = Field(default_factory=list, max_length=500)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _stamp(value: Optional[datetime]) -> Optional[str]:
    """ISO 8601 without fractions: the app decodes dates with Swift's plain `.iso8601` strategy."""
    if value is None:
        return None
    return _aware(value).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_cursor(cursor: Optional[str]) -> Optional[datetime]:
    if not cursor:
        return None
    try:
        return _aware(datetime.fromisoformat(cursor))
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid sync cursor")


def _check_base64(value: str) -> None:
    if not value:
        return
    try:
        base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=400, detail="Invalid note content")


def apply_changes(db: Session, account: Account, body: NotesSyncRequest, now: datetime) -> None:
    for item in body.notes:
        _check_base64(item.richData)
        row = db.get(SyncedNote, (account.id, item.id))
        incoming = _aware(item.updatedAt)
        if row is not None and not row.removed and _aware(row.updated_at) > incoming:
            continue  # the server has a newer edit from another device
        if row is not None and row.removed:
            continue  # deleted for good elsewhere; the tombstone wins
        if row is None:
            row = SyncedNote(account_id=account.id, id=item.id)
            db.add(row)
        row.title = item.title
        row.rich_data = item.richData
        row.plain_text = item.plainText
        row.color_index = item.colorIndex
        row.is_pinned = item.isPinned
        row.created_at = _aware(item.createdAt)
        row.updated_at = incoming
        row.deleted_at = _aware(item.deletedAt) if item.deletedAt else None
        row.folder_id = item.folderID
        row.removed = False
        row.changed_at = now
    for note_id in body.removedNotes:
        row = db.get(SyncedNote, (account.id, note_id))
        if row is None:
            row = SyncedNote(account_id=account.id, id=note_id, created_at=now, updated_at=now)
            db.add(row)
        row.removed = True
        row.title = row.rich_data = row.plain_text = ""
        row.changed_at = now
    for item in body.folders:
        row = db.get(SyncedNoteFolder, (account.id, item.id))
        if row is not None and row.removed:
            continue
        if row is None:
            row = SyncedNoteFolder(account_id=account.id, id=item.id)
            db.add(row)
        row.name = item.name
        # Ein Ordner kann nicht in sich selbst liegen.
        row.parent_id = item.parentID if item.parentID != item.id else None
        # Ältere App-Versionen kennen das Feld nicht; sie sollen ein Notizbuch nicht zum Ordner machen.
        if "kind" in item.model_fields_set:
            row.kind = item.kind
        row.created_at = _aware(item.createdAt)
        row.removed = False
        row.changed_at = now
    for folder_id in body.removedFolders:
        row = db.get(SyncedNoteFolder, (account.id, folder_id))
        if row is None:
            row = SyncedNoteFolder(account_id=account.id, id=folder_id, created_at=now)
            db.add(row)
        row.removed = True
        row.name = ""
        row.parent_id = None
        row.kind = None
        row.changed_at = now


def changes_since(db: Session, account: Account, since: Optional[datetime]) -> dict[str, Any]:
    notes = select(SyncedNote).where(SyncedNote.account_id == account.id)
    folders = select(SyncedNoteFolder).where(SyncedNoteFolder.account_id == account.id)
    if since is not None:
        notes = notes.where(SyncedNote.changed_at > since)
        folders = folders.where(SyncedNoteFolder.changed_at > since)
    else:
        # First sync of a device: tombstones are of no use to it.
        notes = notes.where(SyncedNote.removed.is_(False))
        folders = folders.where(SyncedNoteFolder.removed.is_(False))
    note_rows = db.scalars(notes.order_by(SyncedNote.changed_at)).all()
    folder_rows = db.scalars(folders.order_by(SyncedNoteFolder.changed_at)).all()
    return {
        "notes": [
            {"id": str(row.id), "removed": True} if row.removed else {
                "id": str(row.id), "title": row.title, "richData": row.rich_data, "plainText": row.plain_text,
                "colorIndex": row.color_index, "isPinned": row.is_pinned, "isLocked": False,
                "createdAt": _stamp(row.created_at), "updatedAt": _stamp(row.updated_at),
                "deletedAt": _stamp(row.deleted_at), "folderID": str(row.folder_id) if row.folder_id else None,
            }
            for row in note_rows
        ],
        "folders": [
            {"id": str(row.id), "removed": True} if row.removed else
            {"id": str(row.id), "name": row.name, "createdAt": _stamp(row.created_at),
             "parentID": str(row.parent_id) if row.parent_id else None, "kind": row.kind}
            for row in folder_rows
        ],
    }


def sync(db: Session, account: Account, body: NotesSyncRequest) -> dict[str, Any]:
    since = _parse_cursor(body.cursor)
    now = utcnow()
    apply_changes(db, account, body, now)
    db.commit()
    result = changes_since(db, account, since)
    result["cursor"] = now.isoformat()
    return result


# --- Gespeicherte Begriffe ("Teilen → Als Begriff speichern") ---------------------------------------------
# Eigener Abgleich mit eigenem Cursor: Eine App, die ihn noch nicht kennt, gleicht ihre Notizen unverändert ab.


class TermIn(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    word: str = Field(min_length=1, max_length=300)
    source: Optional[str] = Field(default=None, max_length=300)
    createdAt: datetime
    updatedAt: datetime


class TermsSyncRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cursor: Optional[str] = Field(default=None, max_length=64)
    terms: list[TermIn] = Field(default_factory=list, max_length=500)
    removedTerms: list[UUID] = Field(default_factory=list, max_length=2_000)


def sync_terms(db: Session, account: Account, body: TermsSyncRequest) -> dict[str, Any]:
    since = _parse_cursor(body.cursor)
    now = utcnow()
    for item in body.terms:
        row = db.get(SavedTerm, (account.id, item.id))
        incoming = _aware(item.updatedAt)
        if row is not None and (row.removed or _aware(row.updated_at) > incoming):
            continue  # deleted elsewhere, or a newer edit from another device
        if row is None:
            row = SavedTerm(account_id=account.id, id=item.id)
            db.add(row)
        row.word = item.word.strip()
        row.source = (item.source or "").strip() or None
        row.created_at = _aware(item.createdAt)
        row.updated_at = incoming
        row.removed = False
        row.changed_at = now
    for term_id in body.removedTerms:
        row = db.get(SavedTerm, (account.id, term_id))
        if row is None:
            row = SavedTerm(account_id=account.id, id=term_id, created_at=now, updated_at=now)
            db.add(row)
        row.removed = True
        row.word = ""
        row.source = None
        row.changed_at = now
    db.commit()

    query = select(SavedTerm).where(SavedTerm.account_id == account.id)
    query = query.where(SavedTerm.changed_at > since) if since is not None else query.where(SavedTerm.removed.is_(False))
    rows = db.scalars(query.order_by(SavedTerm.changed_at)).all()
    return {
        "terms": [
            {"id": str(row.id), "removed": True} if row.removed else
            {"id": str(row.id), "word": row.word, "source": row.source,
             "createdAt": _stamp(row.created_at), "updatedAt": _stamp(row.updated_at)}
            for row in rows
        ],
        "cursor": now.isoformat(),
    }

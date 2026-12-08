"""Setzt das Passwort eines bestehenden Kontos neu (Notfall, wenn die Anmeldung nicht mehr klappt).

Aufruf mit der Datenbank von Railway, aus dem Projektordner:

    railway run python backend/set_password.py deine@adresse.de

Das neue Passwort wird verdeckt abgefragt und nirgends angezeigt oder protokolliert.
Alle bestehenden Sitzungen werden dabei beendet; danach meldest du dich auf jedem Gerät neu an.
"""

from __future__ import annotations

import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlalchemy import select  # noqa: E402

from auth import hash_password  # noqa: E402
from db import Account, SessionLocal  # noqa: E402

MIN_LENGTH = 12


def main() -> int:
    if len(sys.argv) != 2:
        print("Aufruf: python backend/set_password.py <e-mail>")
        return 2
    if SessionLocal is None:
        print("Keine Datenbank: DATABASE_URL fehlt. Mit „railway run …“ starten.")
        return 1
    import os
    if ".railway.internal" in os.environ.get("DATABASE_URL", ""):
        print("Das ist die interne Railway-Adresse; sie geht nur innerhalb von Railway.\n"
              "Nimm im Postgres-Dienst unter „Variables“ den Wert von DATABASE_PUBLIC_URL (…proxy.rlwy.net:…).")
        return 1
    email = sys.argv[1].strip().lower()
    with SessionLocal() as db:
        account = db.scalar(select(Account).where(Account.email == email))
        if account is None:
            print("Zu dieser E-Mail gibt es kein Konto.")
            return 1
        print("Konto gefunden.", "Es hatte bisher ein Passwort." if account.password_hash else "Es hatte bisher KEIN Passwort (nur Apple).")
        password = getpass.getpass("Neues Passwort (mind. 12 Zeichen): ")
        if len(password) < MIN_LENGTH:
            print("Zu kurz, nichts geändert.")
            return 1
        if getpass.getpass("Noch einmal: ") != password:
            print("Die Eingaben stimmen nicht überein, nichts geändert.")
            return 1
        account.password_hash = hash_password(password)
        account.token_version += 1
        db.commit()
    print("Passwort gesetzt. Melde dich jetzt in Lernkarten mit dieser E-Mail und dem neuen Passwort an.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

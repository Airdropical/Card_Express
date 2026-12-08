"""Prüft auf deinem Rechner, ob ein Passwort zu PILOT_PASSWORD_HASH passt. Nichts wird gesendet oder gespeichert.

    .venv/bin/python backend/check_pilot_hash.py

Den Hash aus Railway (Variables → PILOT_PASSWORD_HASH) und das Passwort verdeckt einfügen.
Mit --neu wird stattdessen ein neuer Hash für ein neues Passwort erzeugt, den du in Railway einträgst.
"""

from __future__ import annotations

import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from auth import describe_pilot_hash, hash_password, pilot_hash_matches  # noqa: E402


def main() -> int:
    if "--neu" in sys.argv:
        password = getpass.getpass("Neues Passwort (mind. 12 Zeichen): ")
        if len(password) < 12 or getpass.getpass("Noch einmal: ") != password:
            print("Zu kurz oder nicht gleich, nichts erzeugt.")
            return 1
        print("\nTrage diesen Wert in Railway als PILOT_PASSWORD_HASH ein (ohne Anführungszeichen):\n")
        print(hash_password(password))
        return 0
    configured = getpass.getpass("PILOT_PASSWORD_HASH aus Railway (verdeckt einfügen): ")
    print("Format:", describe_pilot_hash(configured))
    password = getpass.getpass("Passwort: ")
    if pilot_hash_matches(configured, password):
        print("PASST. Das Passwort gehört zu diesem Hash.")
        return 0
    print("PASST NICHT. Dieses Passwort gehört nicht zu diesem Hash.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

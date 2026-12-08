"""Prüft auf deinem Rechner, ob ein Passwort zu PILOT_PASSWORD_HASH passt. Nichts wird gesendet oder gespeichert.

    .venv/bin/python backend/check_pilot_hash.py

Den Hash aus Railway (Variables → PILOT_PASSWORD_HASH) und das Passwort verdeckt einfügen.
Mit --neu wird stattdessen ein neuer Hash für ein neues Passwort erzeugt, den du in Railway einträgst.
"""

from __future__ import annotations

import getpass
import subprocess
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
        value = hash_password(password)
        assert pilot_hash_matches(value, password)
        try:
            subprocess.run(["pbcopy"], input=value.encode(), check=True)
        except (OSError, subprocess.CalledProcessError):
            print("\nKopiere diese eine Zeile vollständig nach Railway als PILOT_PASSWORD_HASH:\n")
            print(value)
            return 0
        print(f"\nDer Hash ({len(value)} Zeichen) liegt in der Zwischenablage.")
        print("In Railway den alten Wert von PILOT_PASSWORD_HASH ganz löschen, mit ⌘V einfügen, speichern.")
        print("Danach zur Kontrolle: Wert in Railway kopieren und dieses Skript ohne --neu starten.")
        return 0
    configured = getpass.getpass("PILOT_PASSWORD_HASH aus Railway (verdeckt einfügen): ")
    print("Format:", describe_pilot_hash(configured))
    if "DAMAGED" in describe_pilot_hash(configured) or "unknown" in describe_pilot_hash(configured):
        print("Der Wert ist unvollständig oder beschädigt. Mit --neu einen neuen erzeugen.")
        return 1
    password = getpass.getpass("Passwort: ")
    if pilot_hash_matches(configured, password):
        print("PASST. Das Passwort gehört zu diesem Hash.")
        return 0
    print("PASST NICHT. Dieses Passwort gehört nicht zu diesem Hash.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

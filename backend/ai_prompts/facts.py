"""What Eulio must know about "now": today's date and a few facts that changed after most models were trained."""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Stand der Liste. Beim Aktualisieren bitte Quellen prüfen und das Datum mit ändern.
FACTS_AS_OF = "December 2026"

_CURRENT_FACTS = (
    "Germany: Friedrich Merz (CDU) has been Federal Chancellor since 6 May 2025 (before him Olaf Scholz); the government is a coalition of CDU/CSU and SPD. "
    "The Bundestag has had 630 seats by law since the 2023 electoral reform; there are no Überhangmandate or Ausgleichsmandate any more, "
    "seats follow the second votes alone (Zweitstimmendeckung), so a constituency winner can miss out. "
    "Minimum wage: 13.90 € per hour in 2026, 14.60 € from 1 January 2027. "
    "USA: Donald Trump has been President again since 20 January 2025 (before him Joe Biden). "
)


def german_today() -> date:
    try:
        return datetime.now(ZoneInfo("Europe/Berlin")).date()
    except ZoneInfoNotFoundError:  # Ohne Zeitzonendaten auf dem Server
        return datetime.now(timezone.utc).date()


def brief_facts() -> str:
    """Nur die geprüften Fakten, für kurze Aufgaben wie das Bewerten: hält die Anfrage klein."""
    return f"Checked facts as of {FACTS_AS_OF}; they override what you remember, and anything you mention must agree with them: " + _CURRENT_FACTS


def current_knowledge(today: date | None = None) -> str:
    day = today or german_today()
    return (
        f"Today is {day.strftime('%A')}, {day.isoformat()}. Your training knowledge is older than that. "
        f"Checked facts as of {FACTS_AS_OF}; they override what you remember: " + _CURRENT_FACTS
        + "For anything else that changes over time (office holders, laws, amounts, statistics, records, prices, recent events) name the year your information is from "
        "and suggest checking it, in half a sentence and only where it matters; never present it as certainly current. "
        "Historical questions are answered for their own time. The learner's own material wins over this list for questions about that material; "
        "if it is outdated, say so briefly. "
    )

"""Prompts for deck summaries."""

from .guard import MATERIAL_IS_DATA


def summarize_cards(language: str, material: str) -> str:
    return (
        "Write a study sheet in " + language + " that summarizes these study cards. Do not invent facts beyond the cards. "
        "Structure it for a phone screen: group related cards into 2 to 6 topics; start each topic with its name in bold on its own line "
        "(for example '**Zellatmung**'), followed by short bullet lines starting with '• ', one fact per line, key terms in **bold**. "
        "Separate topics with an empty line. No headings with #, no tables, no introduction or closing sentence. "
        "Write chemical formulas with Unicode subscripts (CO₂, FADH₂). " + MATERIAL_IS_DATA + "\n" + material
    )

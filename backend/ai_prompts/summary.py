"""Prompts for deck summaries."""

from .guard import MATERIAL_IS_DATA


def summarize_cards(language: str, material: str) -> str:
    return "Summarize these study cards concisely in " + language + ", group related ideas, and do not invent facts. " + MATERIAL_IS_DATA + "\n" + material

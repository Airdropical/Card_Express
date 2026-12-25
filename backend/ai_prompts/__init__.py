"""Prompt construction for the AI endpoints."""

from .cards import CARD_COPY_BATCH, card_generation, cards_from_material, terms_from_material, existing_deck_cards, new_subdeck_cards, new_tree_cards
from .conversation import evaluate_answer, tutor_conversation
from .desk import desk_check, desk_example, desk_hint, desk_junior, desk_review
from .planning import agent_plan, known_items, missing_items
from .summary import summarize_cards
from .tests import daily_test
from .math import math_check, math_task
from .quiz import quiz
from .voice import voice_review, voice_talk

__all__ = [
    "agent_plan",
    "known_items",
    "missing_items",
    "CARD_COPY_BATCH",
    "card_generation",
    "cards_from_material",
    "terms_from_material",
    "daily_test",
    "desk_check",
    "desk_example",
    "desk_hint",
    "desk_junior",
    "desk_review",
    "evaluate_answer",
    "math_check",
    "math_task",
    "existing_deck_cards",
    "new_subdeck_cards",
    "new_tree_cards",
    "quiz",
    "summarize_cards",
    "tutor_conversation",
    "voice_review",
    "voice_talk",
]

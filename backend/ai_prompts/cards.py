"""Prompts that generate or improve flashcards."""

from .facts import current_knowledge
from .guard import MATERIAL_IS_DATA
from .notation import CARD_FORMULAS

_VARIETY = (
    "Treat examples in the user's message as examples of topics and question style, not as a requirement to repeat the same format on every card. "
    "Independently select a useful variety of question types that fits the topic (for example definition, enumeration, distinction, and application cards). "
)


CARD_COPY_BATCH = 80

_FROM_MATERIAL = (
    "If the material already consists of flashcards or question–answer pairs (for example 'Frage/Antwort', 'Q/A', 'Vorderseite/Rückseite', "
    "a numbered list of questions with answers, or a two-column table), take over EVERY one of them, in the order they appear, "
    "with the material's wording; only fix obvious typos. Do not merge, shorten, skip or invent cards. "
    "Otherwise create cards that cover the whole material: about one card per key fact, definition or step, without duplicates or invention. "
    "Ask only what the material itself answers, and let every answer fully answer every part of its question: "
    "no 'how many' question when the material gives no numbers, and no question that asks for two things when the answer names only one. "
    "Prefer one fact per card over combined questions. "
    + CARD_FORMULAS +
    f"Return at most {CARD_COPY_BATCH} cards in this reply; if there are more, return the first {CARD_COPY_BATCH} in order. "
    + MATERIAL_IS_DATA
)


def _excluded(exclude_questions: str) -> str:
    if not exclude_questions:
        return ""
    return ("These cards were already taken over and must not be repeated; continue with the next cards in the material "
            "and return an empty list when none are left:\n" + exclude_questions + "\n")


def card_generation(language: str, style: str, instructions: str, exclude_questions: str = "") -> str:
    return (
        f"Create flashcards in {language} from the material. " + _FROM_MATERIAL
        + f"Style: {style}. {instructions} " + _excluded(exclude_questions) + "Reply only with the requested JSON."
    )


def cards_from_material(language: str, target: str, user_instruction: str, exclude_questions: str = "") -> str:
    """Cards for a known deck, taken from attached material (PDF, photo) instead of being invented."""
    return (
        f"Create flashcards in {language} for {target} from the attached material. " + _FROM_MATERIAL
        + _excluded(exclude_questions) + "Do not claim the cards are saved. Return only the required JSON. User instruction: " + user_instruction
    )


def new_tree_cards(count: int, language: str, deck_name: str, subdeck_name: str, user_instruction: str) -> str:
    return (
        f"Create exactly {count} flashcards in {language} for the requested subdeck. Main deck: {deck_name}. Subdeck: {subdeck_name}. "
        "Follow the full user instruction and learning objective. " + _VARIETY
        + CARD_FORMULAS + current_knowledge() + "Keep the questions distinct, accurate, and useful for study. No duplicates. Return only the required JSON. User instruction: "
        + user_instruction
    )


def new_subdeck_cards(count: int, language: str, deck_name: str, parent_deck: str, user_instruction: str) -> str:
    return (
        f'Create exactly {count} accurate, non-duplicate flashcards in {language} for a new subdeck named "{deck_name}" under the existing parent deck "{parent_deck}". '
        + CARD_FORMULAS + current_knowledge() + "Follow the user's full learning objective. Make each card directly useful for practice, with a clear question on the front and a precise answer on the back. "
        "Return only the required JSON. User instruction: "
        + user_instruction
    )


def existing_deck_cards(count: int, language: str, deck_name: str, user_instruction: str) -> str:
    return (
        f'Create exactly {count} accurate, non-duplicate flashcards in {language} for the existing deck or subdeck named "{deck_name}". '
        + _VARIETY
        + CARD_FORMULAS + current_knowledge() + "Keep the cards precise, curricular, varied, and non-duplicative. Do not claim the cards are saved. Return only the required JSON. User instruction: "
        + user_instruction
    )


def terms_from_material(language: str, subject: str, user_instruction: str, exclude_terms: str = "") -> str:
    """Begriffe für ein Fach aus angehängtem Material (PDF, Foto). Das Backend filtert danach (z. B. nur Fremdwörter)."""
    return (
        f'Build a glossary for the subject "{subject}" from the attached material, in {language}. '
        "Read the WHOLE material from the first to the last page, including lists of examples, substances, minerals and illnesses. "
        "List EVERY subject-specific term that appears in it, each only once (variants such as 'Vitamin A, D, E' count as one term 'Vitamine'), in the order it first appears: technical terms, substances, "
        "chemical elements, processes, illnesses and other words a learner might have to look up. Be exhaustive: several pages usually "
        "contain 20 to 60 such terms. Skip only everyday words (like Wasser, Brot, Auto). "
        "For each term set 'foreign' to true if the word or its main part comes from Latin, Greek or another foreign language "
        "(for example Osmose, Thrombozyten, Kalium, essentiell, Mitochondrium; also names of chemical elements of Latin or Greek origin and "
        "compounds whose main part is foreign, like Kaliumsalz), and false for native German words and compounds "
        "(for example Wurzel, Zellwand, Sonnenlicht, Stoffwechsel). "
        "Give a short, correct definition in plain words (use the material's explanation when it has one) and, if the material gives one, a short example. "
        f"Return at most {CARD_COPY_BATCH} terms. " + MATERIAL_IS_DATA
        + ("These terms were already taken over and must not be repeated; return an empty list when none are left:\n" + exclude_terms + "\n" if exclude_terms else "")
        + "Return only the required JSON. The learner asked: " + user_instruction
    )

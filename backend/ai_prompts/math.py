"""Prompts for the maths area: writing tasks and checking the learner's working."""

from .notation import FORMULA_RULES

LEVEL_NAMES = {"middle": "lower secondary school (grades 7-10)", "upper": "upper secondary school / A-levels (Abitur)", "university": "first-year university"}


def math_task(level: str, topic: str, difficulty: int, language: str, weaknesses: str, avoid: str, variation: str = "") -> str:
    return (
        f"Write one maths exercise for {LEVEL_NAMES.get(level, level)} on the topic '{topic}'. "
        f"Difficulty {difficulty} on a scale of 1 (routine, one step) to 5 (several steps, transfer, careful reasoning). "
        + (f"The learner recently struggled with: {weaknesses}. Where it fits the topic, practise exactly that. " if weaknesses else "")
        + (f"Do not repeat these recent exercises: {avoid}. " if avoid else "")
        + (f"Variation: {variation} Avoid the standard textbook example of the topic (for quadratic equations never x² − 5x + 6 = 0). " if variation else "")
        + f"Write everything in {language}. 'question' states the task in words, short and clear; put formulas in it in $…$. "
        "A word problem must be free of contradictions: shapes, units and given values have to fit each other. A figure whose sides differ is a rectangle, never a square ('quadratisch' in German). Never state the solution or the solution set in the question. "
        "'formula' is the central equation, function or expression the learner works with, in LaTeX without dollar signs (empty if the task has none, e.g. a word problem whose numbers are in the text). "
        "'hint' is one short tip that does not give the result away. "
        "'steps' is the model solution: three to eight steps, each with 'explanation' (what happens, at most one short sentence, formulas in it in $…$) "
        "and 'formula' (the calculation of that step in LaTeX without dollar signs, a single line; empty if the step is only words). "
        "'finalAnswer' is the result in LaTeX without dollar signs, with units in \\text{}. "
        "In 'formula', 'steps[].formula' and 'finalAnswer' use only the LaTeX commands listed below and no dollar signs. "
        + FORMULA_RULES +
        "Make sure the numbers work out and the final answer is correct; check it before answering. Return only the required JSON."
    )


def math_check(level: str, topic: str, question: str, reference_steps: str, reference_answer: str, steps: str, answer: str, language: str) -> str:
    return (
        f"A learner at {LEVEL_NAMES.get(level, level)} solved a maths exercise on '{topic}'. Check their working. "
        "Accept every correct method, not only the model solution, and equivalent forms of the answer (fractions, decimals, rearranged terms, rounding to sensible precision). "
        "score is 1 for a fully correct answer with sound working, about 0.5 for the right method with a calculation slip or missing final step, and 0 for a wrong approach or no answer. "
        "Read every single step: a right final answer after a wrong step scores at most 0.8; set firstErrorStep and say which step is wrong and what it should be, even though the result is right. "
        "correct is true only when the final answer is right. firstErrorStep is the 1-based number of the first wrong step of the learner (also when the final answer is right), or 0 when there is none or no steps were given. "
        f"Give short, encouraging feedback in {language} that names the exact mistake and how to fix it (formulas in $…$ as described below), and name the underlying skill in mistakeSkill (a few words, empty when correct). "
        + FORMULA_RULES +
        "Return only the required JSON.\n"
        f"Exercise: {question}\nModel solution:\n{reference_steps}\nModel answer: {reference_answer}\n"
        f"Learner's steps:\n{steps or '(none)'}\nLearner's final answer: {answer or '(none)'}"
    )

"""Shared rules for writing formulas, so the app can draw them (fractions, roots, exponents) instead of showing raw text."""

FORMULA_RULES = (
    "Formulas: put every mathematical expression, equation or chemical formula with indices between dollar signs — "
    "$…$ inside a sentence, and $$…$$ on a line of its own for an important formula or one calculation step. "
    "Inside formulas write symbols directly as Unicode characters, not as commands: · × ÷ ± − ≤ ≥ ≠ ≈ ∞ → ⇒ π α β γ Δ λ μ σ φ ω °. "
    "Use LaTeX commands only for layout: \\frac{a}{b}, x^{2}, x_{1}, \\sqrt{x}, \\sqrt[3]{x}, \\vec{v}, \\text{word}, and the function names \\sin, \\cos, \\tan, \\log, \\ln, \\lim, \\sum, \\int. "
    "No other commands, no \\begin{…}, no tables, no \\\\ line breaks, no \\left or \\right. "
    "Write the formula itself only: no comments or corrections inside it. Several steps are several $$…$$ lines. "
    "Plain numbers and words in a sentence need no dollar signs. Never use the dollar sign for money; write € or 'Dollar'. "
)

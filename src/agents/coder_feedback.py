"""
Rendu du feedback de retry envoyé au Coder après un échec de l'Applier — ADR-4.

Fonction pure : prend l'erreur typée de l'Applier (src/core/applier.py) et produit
le texte à réinjecter dans le prochain tour du Coder. Rend visibles les espaces et
tabulations en DÉBUT de ligne uniquement (· / →) — l'indentation est le point de
défaillance identifié en session, pas le reste du texte, qu'on ne touche pas pour
ne pas noyer le signal utile sous du bruit visuel.
"""

from __future__ import annotations

from src.core.applier import AmbiguousMatchError, StaleContextError

_SPACE_MARK = "·"
_TAB_MARK = "→"


def render_patch_failure(error: StaleContextError | AmbiguousMatchError) -> str:
    """Construit le message de retry pour un StaleContextError ou AmbiguousMatchError."""
    filepath = error.change.path
    search_rendered = _render_visible_indent_block(error.change.search_block)
    current_rendered = _render_visible_indent_block(error.current_content)

    if isinstance(error, AmbiguousMatchError):
        lines = _find_occurrence_lines(error.current_content, error.change.search_block)
        reason = (
            f"trouvé {error.occurrences} fois (lignes {', '.join(str(n) for n in lines)}) — "
            "un fragment plus long ou plus spécifique est nécessaire pour être unique."
        )
    else:
        reason = (
            "introuvable dans le fichier — soit une erreur de recopie, "
            "soit le fichier a changé depuis ta lecture."
        )

    return (
        f"Échec du patch sur `{filepath}`.\n\n"
        f"RAISON : {reason}\n\n"
        "TON BLOC SEARCH ENVOYÉ (· = espace, → = tabulation, rendus en début de ligne uniquement) :\n"
        "---\n"
        f"{search_rendered}\n"
        "---\n\n"
        "CONTENU RÉEL ACTUEL DU FICHIER (même convention) :\n"
        "---\n"
        f"{current_rendered}\n"
        "---\n\n"
        "Recopie ton prochain bloc SEARCH caractère pour caractère depuis le CONTENU RÉEL "
        "ci-dessus — pas depuis ta version envoyée. Compare précisément l'indentation en "
        "début de ligne entre les deux blocs ci-dessus. Choisis un fragment aussi court que "
        "possible mais strictement unique dans le fichier."
    )


def _render_visible_indent_block(text: str) -> str:
    return "\n".join(_render_visible_indent_line(line) for line in text.split("\n"))


def _render_visible_indent_line(line: str) -> str:
    i = 0
    marks: list[str] = []
    while i < len(line) and line[i] in (" ", "\t"):
        marks.append(_TAB_MARK if line[i] == "\t" else _SPACE_MARK)
        i += 1
    return "".join(marks) + line[i:]


def _find_occurrence_lines(content: str, search_block: str) -> list[int]:
    lines: list[int] = []
    start = 0
    while True:
        idx = content.find(search_block, start)
        if idx == -1:
            break
        lines.append(content.count("\n", 0, idx) + 1)
        start = idx + 1
    return lines

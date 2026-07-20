"""
Parser lexical de la sortie du Coder — ADR-3.

Rôle strictement lexical : lire le texte brut produit par l'agent et en extraire
une liste de CodeChange. N'écrit jamais sur disque (c'est le rôle de l'Applier,
src/core/applier.py) et ne fait aucune interprétation sémantique du contenu —
tout ce qui n'est pas strictement compris dans un bloc reconnu est ignoré.

Grammaire, par occurrence de "### <filepath>" :
    suivi de ``` (fence)          -> CodeChange(op="create", content=...)
    suivi de <<<<<<< SEARCH       -> CodeChange(op="patch", search_block=..., replace_block=...)
    suivi de <<<<<<< DELETE       -> CodeChange(op="delete")  (auto-porté, pas de payload)

Une balise ouvrante sans fermeture correspondante avant la fin du bloc de ce
fichier (bornée par le header suivant, ou la fin du texte) lève IncompleteOutputError
plutôt que de produire un CodeChange corrompu ou de tronquer en silence.
"""

from __future__ import annotations

import re

from src.domain.code_change import CodeChange, RelPath

_HEADER_RE = re.compile(r"^###[ \t]+(?P<filepath>[^\n]+?)[ \t]*$", re.MULTILINE)
_FENCE_OPEN_RE = re.compile(r"```[^\n]*\n")
_FENCE_CLOSE = "```"
_SEARCH_OPEN = "<<<<<<< SEARCH"
_SEARCH_SEP = "======="
_REPLACE_CLOSE = ">>>>>>> REPLACE"
_DELETE_MARK = "<<<<<<< DELETE"


class IncompleteOutputError(Exception):
    """Une balise ouvrante n'a pas trouvé sa fermeture avant la fin du bloc du fichier.

    Signale une sortie tronquée (limite de tokens atteinte en plein milieu d'un
    bloc) — jamais ignorée en silence, jamais recollée par approximation.
    """

    def __init__(self, message: str, *, filepath: str) -> None:
        super().__init__(message)
        self.filepath = filepath


def parse_coder_output(text: str) -> list[CodeChange]:
    """Extrait tous les CodeChange reconnus dans la sortie brute du Coder.

    Tout texte hors des blocs reconnus (préambule, transitions entre fichiers,
    conclusion) est ignoré structurellement : on ne retourne que ce qu'un
    marqueur délimite explicitement, on ne tente jamais de deviner ce qui est
    du code au milieu de prose non balisée.
    """
    headers = list(_HEADER_RE.finditer(text))
    changes: list[CodeChange] = []

    for i, match in enumerate(headers):
        filepath = match.group("filepath").strip()
        body_start = match.end()
        body_end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        body = text[body_start:body_end]

        change = _parse_block(filepath, body)
        if change is not None:
            changes.append(change)

    return changes


def _parse_block(filepath: str, body: str) -> CodeChange | None:
    candidates: list[tuple[int, str]] = []

    fence_match = _FENCE_OPEN_RE.search(body)
    if fence_match:
        candidates.append((fence_match.start(), "create"))

    idx = body.find(_SEARCH_OPEN)
    if idx != -1:
        candidates.append((idx, "patch"))

    idx = body.find(_DELETE_MARK)
    if idx != -1:
        candidates.append((idx, "delete"))

    if not candidates:
        # Aucun marqueur reconnu pour ce header : soit un faux positif (un titre
        # markdown qui matche accidentellement "### ..."), soit du bruit — dans
        # les deux cas on ignore plutôt que de deviner une intention.
        return None

    candidates.sort(key=lambda c: c[0])
    _, kind = candidates[0]

    if kind == "create":
        return _parse_create(filepath, body, fence_match)
    if kind == "delete":
        return CodeChange(op="delete", path=RelPath(filepath))
    return _parse_patch(filepath, body)


def _parse_create(filepath: str, body: str, fence_match: re.Match[str]) -> CodeChange:
    rest = body[fence_match.end():]  # la regex consomme déjà le \n d'ouverture
    close_idx = rest.find(_FENCE_CLOSE)
    if close_idx == -1:
        raise IncompleteOutputError(
            f"{filepath} : bloc de création tronqué (fence ``` non refermée).", filepath=filepath
        )

    content = rest[:close_idx]
    content = _strip_one_trailing_newline(content)
    return CodeChange(op="create", path=RelPath(filepath), content=content)


def _parse_patch(filepath: str, body: str) -> CodeChange:
    open_idx = body.find(_SEARCH_OPEN)
    after_open = body[open_idx + len(_SEARCH_OPEN):]

    sep_idx = after_open.find(_SEARCH_SEP)
    if sep_idx == -1:
        raise IncompleteOutputError(
            f"{filepath} : bloc SEARCH tronqué (séparateur ======= manquant).", filepath=filepath
        )
    search_block = after_open[:sep_idx]

    after_sep = after_open[sep_idx + len(_SEARCH_SEP):]
    close_idx = after_sep.find(_REPLACE_CLOSE)
    if close_idx == -1:
        raise IncompleteOutputError(
            f"{filepath} : bloc REPLACE tronqué (marqueur >>>>>>> REPLACE manquant).", filepath=filepath
        )
    replace_block = after_sep[:close_idx]

    # On ne retire QUE les deux retours à la ligne structurels introduits par le
    # format (celui qui suit "<<<<<<< SEARCH", celui qui précède "=======" / le
    # marqueur de fermeture) — jamais un espace ou une indentation à l'intérieur
    # du contenu : c'est le grammaire du marqueur qu'on nettoie, pas le texte
    # que l'Applier doit ensuite retrouver caractère pour caractère (ADR-4).
    search_block = _strip_frame_newlines(search_block)
    replace_block = _strip_frame_newlines(replace_block)

    return CodeChange(op="patch", path=RelPath(filepath), search_block=search_block, replace_block=replace_block)


def _strip_frame_newlines(s: str) -> str:
    if s.startswith("\n"):
        s = s[1:]
    return _strip_one_trailing_newline(s)


def _strip_one_trailing_newline(s: str) -> str:
    return s[:-1] if s.endswith("\n") else s

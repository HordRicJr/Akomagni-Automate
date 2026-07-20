"""
Domaine — writes par capacité.

Un agent ne détient jamais de handle d'écriture sur le disque. Il construit un
CodeChange, que seul l'Applier (adaptateur, hors de ce module) est habilité à
valider contre la racine réelle du workspace puis à écrire. Un CodeChange mal
formé ne peut pas être instancié : la sûreté est structurelle, pas conventionnelle.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Literal


class CodeChangeError(ValueError):
    """Un CodeChange ne peut pas être construit tel que fourni."""


class UnsafeRelPathError(CodeChangeError):
    """Un chemin fourni par un agent ne peut pas devenir un RelPath sûr."""


@dataclass(frozen=True, slots=True)
class RelPath:
    """Chemin relatif validé lexicalement.

    Ne connaît pas la racine du workspace : garantit seulement qu'aucune forme
    textuelle (absolu, drive letter, UNC, `..`) ne peut faire échapper le chemin
    à quelque racine que ce soit. La résolution contre la racine réelle (et la
    neutralisation des symlinks) reste la responsabilité de l'Applier.
    """

    value: str

    def __post_init__(self) -> None:
        if not self.value or not self.value.strip():
            raise UnsafeRelPathError("Chemin vide.")

        candidate = self.value.replace("\\", "/").strip()

        if candidate.startswith("//"):
            raise UnsafeRelPathError(f"Chemin UNC interdit : {self.value!r}")

        win = PureWindowsPath(candidate)
        if win.drive or win.root:
            raise UnsafeRelPathError(f"Chemin absolu ou drive-relative interdit : {self.value!r}")

        posix = PurePosixPath(candidate)
        if posix.is_absolute():
            raise UnsafeRelPathError(f"Chemin absolu interdit : {self.value!r}")

        parts = posix.parts
        if not parts or any(part in ("..", "") for part in parts):
            raise UnsafeRelPathError(f"Chemin vide ou évasion '..' interdite : {self.value!r}")

        object.__setattr__(self, "value", posix.as_posix())

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True)
class CodeChange:
    """Une modification atomique proposée par un agent — jamais une écriture directe.

    'patch' adresse par bloc de texte exact (search_block/replace_block), jamais
    par numéro de ligne : l'Applier travaille en count()/replace() sur du texte
    brut, un adressage par ligne n'a aucune réalité mécanique dans ce système.
    """

    op: Literal["create", "patch", "delete"]
    path: RelPath
    content: str | None = None
    search_block: str | None = None
    replace_block: str | None = None

    def __post_init__(self) -> None:
        if self.op == "create":
            if not self.content:
                raise CodeChangeError("op='create' exige un contenu non vide.")
            if self.search_block is not None or self.replace_block is not None:
                raise CodeChangeError("op='create' ne doit porter ni search_block ni replace_block.")
        elif self.op == "patch":
            if not self.search_block:
                raise CodeChangeError("op='patch' exige un search_block non vide.")
            if self.replace_block is None:
                raise CodeChangeError("op='patch' exige un replace_block (chaîne vide autorisée, None interdit).")
            if self.content is not None:
                raise CodeChangeError("op='patch' ne doit pas porter content.")
        elif self.op == "delete":
            if self.content is not None or self.search_block is not None or self.replace_block is not None:
                raise CodeChangeError("op='delete' ne doit porter ni content, ni search_block, ni replace_block.")

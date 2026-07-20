"""
Applier — seul point d'écriture sur le disque (writes par capacité, ADR-2).

Dumb et déterministe : jamais d'appel LLM, jamais de fuzzy matching. Le lot de
CodeChange est validé en entier, en lecture seule, avant la moindre écriture ;
si un seul changement échoue, rien n'est écrit. Voir
docs/adr/writes-by-capability-architecture.md (ADR-2).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from src.domain.code_change import CodeChange, RelPath


class ApplierError(Exception):
    """Erreur de base — porte toujours l'index et le CodeChange responsables."""

    def __init__(self, message: str, *, index: int, change: CodeChange) -> None:
        super().__init__(message)
        self.index = index
        self.change = change


class WorkspaceEscapeError(ApplierError):
    """Le chemin résolu (symlinks compris) sort de la racine réelle du workspace."""


class TargetAlreadyExistsError(ApplierError):
    """op='create' mais le fichier cible existe déjà — jamais d'écrasement silencieux."""


class TargetMissingError(ApplierError):
    """op='patch' ou 'delete' mais le fichier cible n'existe pas."""


class StaleContextError(ApplierError):
    """Bloc SEARCH introuvable (count == 0) — le fichier a changé depuis la lecture par l'agent."""

    def __init__(self, message: str, *, index: int, change: CodeChange, current_content: str) -> None:
        super().__init__(message, index=index, change=change)
        self.current_content = current_content


class AmbiguousMatchError(ApplierError):
    """Bloc SEARCH trouvé plus d'une fois (count > 1) — jamais de remplacement au hasard."""

    def __init__(
        self, message: str, *, index: int, change: CodeChange, current_content: str, occurrences: int
    ) -> None:
        super().__init__(message, index=index, change=change)
        self.current_content = current_content
        self.occurrences = occurrences


class ConflictingBatchError(ApplierError):
    """Plusieurs CodeChange du lot ciblent le même fichier avec des opérations incompatibles.

    Seule une séquence de plusieurs 'patch' sur un même fichier est prise en charge
    (appliqués en mémoire dans l'ordre de soumission). Mélanger create/delete/patch
    sur un même chemin dans un lot n'a pas de sémantique définie — on échoue plutôt
    que de deviner un ordre.
    """


class StagingIOError(ApplierError):
    """Échec d'écriture pendant le staging (disque plein, permissions, ...)."""


def resolve_safe_path(root: Path, rel: RelPath) -> Path:
    """Résout un RelPath contre une racine réelle, symlinks compris.

    RelPath (ADR-1) ne garantit que l'absence de forme dangereuse au niveau
    lexical — cette fonction couvre la résolution filesystem réelle, seule
    façon de détecter un symlink qui pointe hors de la racine. Réutilisée par
    l'Applier et par toute autre lecture qui doit respecter le même sandbox.

    Lève ValueError si le chemin résolu sort de la racine.
    """
    root_resolved = root.resolve()
    candidate = (root_resolved / rel.value).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        raise ValueError(f"{rel} résout hors de {root} (symlink ou évasion) : {candidate}") from None
    return candidate


@dataclass(frozen=True)
class _PlannedWrite:
    index: int
    change: CodeChange
    real_path: Path
    kind: str  # "write" | "delete"
    new_content: str | None  # None pour "delete"


class Applier:
    """Le seul composant habilité à écrire dans un workspace donné."""

    def __init__(self, workspace_root: Path) -> None:
        self._root = workspace_root.resolve()

    def apply_batch(self, changes: list[CodeChange]) -> list[Path]:
        """Applique un lot de CodeChange en tout-ou-rien. Retourne les chemins touchés, dans l'ordre.

        Phase 1 : pré-validation totale en lecture seule.
        Phase 2 : staging — chaque nouveau contenu écrit dans un fichier .tmp.
        Phase 3 : rafale de renommages/suppressions atomiques.

        Si la Phase 1 échoue : rien n'est écrit.
        Si la Phase 2 échoue en cours de route : les .tmp déjà écrits pour CE lot
        sont nettoyés avant que l'exception ne remonte — jamais de résidu orphelin.
        """
        plan = self._plan(changes)

        staged: list[tuple[Path, Path]] = []  # (tmp_path, real_path)
        try:
            for item in plan:
                if item.kind != "write":
                    continue
                tmp_path = self._tmp_path_for(item.real_path)
                self._write_tmp(tmp_path, item.new_content)
                staged.append((tmp_path, item.real_path))
        except OSError as exc:
            self._cleanup_orphans(staged)
            raise StagingIOError(
                f"Échec du staging pour {item.real_path} : {exc}",
                index=item.index,
                change=item.change,
            ) from exc

        tmp_by_real: dict[Path, Path] = {real: tmp for tmp, real in staged}
        applied: list[Path] = []
        for item in plan:
            if item.kind == "write":
                os.replace(tmp_by_real[item.real_path], item.real_path)
            else:
                os.remove(item.real_path)
            applied.append(item.real_path)
        return applied

    # -------------------------------------------------------------------
    # Phase 1 — pré-validation
    # -------------------------------------------------------------------

    def _plan(self, changes: list[CodeChange]) -> list[_PlannedWrite]:
        if not changes:
            return []

        by_path: dict[Path, list[tuple[int, CodeChange]]] = {}
        for index, change in enumerate(changes):
            real_path = self._resolve_safe(change.path, index=index, change=change)
            by_path.setdefault(real_path, []).append((index, change))

        plan: list[_PlannedWrite] = []
        for real_path, entries in by_path.items():
            ops = {change.op for _, change in entries}

            if ops == {"patch"}:
                plan.append(self._plan_patch_sequence(entries, real_path))
            elif len(entries) == 1:
                plan.append(self._plan_create_or_delete(entries[0], real_path))
            else:
                first_index, first_change = entries[0]
                raise ConflictingBatchError(
                    f"{real_path} : {len(entries)} CodeChange dans le même lot avec des "
                    f"opérations incompatibles ({sorted(ops)}).",
                    index=first_index,
                    change=first_change,
                )

        plan.sort(key=lambda item: item.index)
        return plan

    def _plan_create_or_delete(self, entry: tuple[int, CodeChange], real_path: Path) -> _PlannedWrite:
        index, change = entry

        if change.op == "create":
            if real_path.exists():
                raise TargetAlreadyExistsError(
                    f"{real_path} existe déjà — 'create' n'écrase jamais silencieusement.",
                    index=index,
                    change=change,
                )
            return _PlannedWrite(index=index, change=change, real_path=real_path, kind="write", new_content=change.content)

        # op == "delete"
        if not real_path.exists():
            raise TargetMissingError(f"{real_path} introuvable pour 'delete'.", index=index, change=change)
        return _PlannedWrite(index=index, change=change, real_path=real_path, kind="delete", new_content=None)

    def _plan_patch_sequence(self, entries: list[tuple[int, CodeChange]], real_path: Path) -> _PlannedWrite:
        """Applique en mémoire une séquence de patchs visant le même fichier, dans l'ordre.

        Nécessaire dès qu'un lot contient plus d'un SEARCH/REPLACE pour le même fichier :
        le 2e patch doit chercher son bloc dans le résultat du 1er, pas dans le fichier
        original — sinon il échoue à tort, ou pire, écrase silencieusement le 1er.
        """
        first_index, first_change = entries[0]
        if not real_path.exists():
            raise TargetMissingError(f"{real_path} introuvable pour 'patch'.", index=first_index, change=first_change)

        # newline="" : lecture brute, Python ne doit PAS traduire \r\n en \n tout seul,
        # sinon la convention de fin de ligne d'origine est perdue avant qu'on ait pu
        # la détecter — et notre règle "uniquement \r\n -> \n, rien d'autre" serait
        # violée par la plateforme plutôt que par notre code.
        raw = real_path.read_text(encoding="utf-8", newline="")
        used_crlf = "\r\n" in raw
        current_norm = raw.replace("\r\n", "\n")

        for index, change in entries:
            search_norm = change.search_block.replace("\r\n", "\n")
            replace_norm = change.replace_block.replace("\r\n", "\n")
            count = current_norm.count(search_norm)

            if count == 0:
                raise StaleContextError(
                    f"{real_path} : bloc SEARCH introuvable.",
                    index=index,
                    change=change,
                    current_content=self._restore_eol(current_norm, used_crlf),
                )
            if count > 1:
                raise AmbiguousMatchError(
                    f"{real_path} : bloc SEARCH trouvé {count} fois, attendu 1.",
                    index=index,
                    change=change,
                    current_content=self._restore_eol(current_norm, used_crlf),
                    occurrences=count,
                )

            current_norm = current_norm.replace(search_norm, replace_norm, 1)

        final_content = self._restore_eol(current_norm, used_crlf)
        return _PlannedWrite(
            index=first_index, change=first_change, real_path=real_path, kind="write", new_content=final_content
        )

    @staticmethod
    def _restore_eol(text_norm: str, used_crlf: bool) -> str:
        return text_norm.replace("\n", "\r\n") if used_crlf else text_norm

    def _resolve_safe(self, rel: RelPath, *, index: int, change: CodeChange) -> Path:
        try:
            return resolve_safe_path(self._root, rel)
        except ValueError as exc:
            raise WorkspaceEscapeError(str(exc), index=index, change=change) from None

    # -------------------------------------------------------------------
    # Phase 2 — staging
    # -------------------------------------------------------------------

    @staticmethod
    def _tmp_path_for(real_path: Path) -> Path:
        # Même dossier que la cible : garantit le même volume, condition requise
        # pour que os.replace() soit atomique (pas un simple copy+delete implicite).
        return real_path.with_name(real_path.name + ".applier.tmp")

    @staticmethod
    def _write_tmp(tmp_path: Path, content: str) -> None:
        tmp_path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8", newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())

    @staticmethod
    def _cleanup_orphans(staged: list[tuple[Path, Path]]) -> None:
        """Balaie les .tmp déjà écrits par CETTE tentative avant de laisser l'exception remonter."""
        for tmp_path, _ in staged:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(f"[Applier] Nettoyage résidu échoué : {tmp_path} ({exc})")

# Writes par capacité — décisions et contrats d'implémentation

**Statut** : design décidé, implémentation partielle (voir clôture).
**Source unique** : `_bmad-output/brainstorming/brainstorm-refonte-ide-multi-agent-2026-07-20/.memlog.md`
**Contexte de session** : refonte architecturale d'Akomagni Automate en IDE multi-agent local. La session a d'abord divergé sur 3 tiers d'isolation possibles (in-process, sidecar+file de tâches, conteneurisé) autour d'un même noyau Clean Architecture (Ports : `LLMPort`, `VectorStorePort`, `StateRepoPort`, `TaskQueuePort`, `WorkspacePort`, `SandboxPort`, `ProgressBusPort`). Ce document ne couvre pas ce choix de tier — il couvre uniquement le dialogue Creative Partner qui a suivi, où une seule idée (les agents n'ont jamais de handle d'écriture) a été creusée jusqu'au niveau de la signature de fonction et de la formulation de prompt.

## Fil rouge

La synthèse finale de la session nomme explicitement le principe qui traverse les cinq décisions ci-dessous :

> une seule discipline appliquée cinq fois — **déterministe avant probabiliste, primitive OS avant bricolage applicatif**.

Concrètement : un `RelPath` qui ne peut pas exister sous une forme dangereuse (validation structurelle, pas conventionnelle) ; `os.replace()` plutôt qu'un `.bak` applicatif ; le rejet de `git stash` parce qu'il introduit un état global mutable ; le refus de canoniser les espaces parce que ça romprait le contrat « Dumb » de l'Applier ; un routage à 3 couches qui épuise les vérifications gratuites avant d'invoquer un LLM. Chaque entrée ci-dessous est une instance de ce même principe appliquée à un problème différent.

---

## ADR-1 — RelPath / CodeChange : les writes par capacité

### Contexte

`orchestrator.py` viole aujourd'hui Clean Architecture en important directement Pydantic API, `llama_cpp` et `chromadb` — pas de Ports, pas d'injection au composition root. Plus grave sur le plan de la sûreté : dans le design initial, un agent de codage pouvait détenir un handle d'écriture direct sur le disque, rendant « un agent modifie tout `src/` » possible par construction plutôt qu'accidentellement.

### Décision

Renversement retenu : **les agents ne détiennent aucun handle d'écriture**. Ils émettent des objets `CodeChange` (diff structuré) qu'un seul `Applier` de confiance valide contre la racine réelle du workspace puis écrit. Le workspace lui-même devient une entité `Project` de première classe (root, git, manifest) — les agents reçoivent un handle `Workspace`, jamais une string de chemin.

Cette esquisse n'est pas restée en pure idéation : elle a été implémentée et testée directement dans `src/domain/code_change.py`.

### Alternatives rejetées et pourquoi

- **Chemin sous forme de string libre passé à l'agent** — rejeté : aucune garantie structurelle n'empêche un agent (ou un bug de prompt) de produire un chemin absolu, une lettre de lecteur, un UNC ou une évasion `..`. La sûreté doit être portée par le type, pas par une convention de nommage vérifiée ailleurs.
- **`resolve_safe_path` existant tel quel** — jugé insuffisant : ne couvre pas les chemins absolus Windows, drive-relative, les symlinks, ni le préfixe `\\?\`. D'où la scission en deux responsabilités : `RelPath` garantit lexicalement l'absence de forme dangereuse (aucune connaissance de la racine réelle), et l'Applier reste seul responsable de la résolution contre la racine et de la neutralisation des symlinks.

### Conséquences

- `CodeChange` mal formé ne peut pas être instancié — la sûreté est structurelle, pas une vérification a posteriori.
- Validé par script contre 6 cas d'évasion (absolu, drive-letter, UNC, `..`, vide, etc.) et le contrat par opération (voir Addendum ci-dessous pour la version finale post-ADR-3).

### Contrat d'implémentation (déjà codé — `src/domain/code_change.py`)

```python
class CodeChangeError(ValueError): ...
class UnsafeRelPathError(CodeChangeError): ...

@dataclass(frozen=True, slots=True)
class RelPath:
    value: str
    # __post_init__ rejette : vide, UNC ("//"), drive/root Windows,
    # absolu POSIX, et toute part == ".." ou "".
    # Normalise \ -> / et stocke la forme posix.

@dataclass(frozen=True, slots=True)
class CodeChange:
    op: Literal["create", "patch", "delete"]
    path: RelPath
    content: str | None = None
    search_block: str | None = None
    replace_block: str | None = None
    # __post_init__ impose le contrat par op :
    #   create -> content non vide requis ; search_block/replace_block interdits
    #   patch  -> search_block non vide requis ; replace_block requis (chaîne
    #             vide autorisée — suppression de fragment — mais pas None) ;
    #             content interdit
    #   delete -> ni content, ni search_block, ni replace_block
```

`RelPath` ne connaît pas la racine du workspace ; la résolution contre la racine réelle et la neutralisation des symlinks restent la responsabilité de l'Applier (ADR-2), qui n'existe pas encore en tant que module séparé.

**Addendum (réconciliation post-ADR-3)** — l'opération `replace_range` et son champ `anchor: tuple[int, int]` (adressage par numéro de ligne) ont été **supprimés**, pas seulement dépréciés : une fois l'Applier défini en ADR-2 comme travaillant exclusivement en `count()`/`replace()` sur texte brut, l'adressage par ligne n'a plus aucune réalité mécanique dans ce système — le garder aurait été un contrat mort dans le domaine. `replace_range` devient `patch`, adressé par `search_block`/`replace_block` — le domaine est désormais le reflet exact de la transaction que l'Applier exécute, sans couche de traduction. `content` reste un champ dédié à `create` (fichier entier) plutôt que fusionné avec `replace_block` (fragment de patch) : ce sont deux opérations sémantiquement différentes, distinguées par le type plutôt que par une lecture attentive de `op`. Testé contre les 8 cas de contrat (par opération × présence/absence/vacuité de chaque champ).

---

## ADR-2 — L'Applier : contrat Fail-Fast, pas de rollback bricolé

### Contexte

Le point d'application actuel des diffs, `src/tools/diff_parser.py`, fait exactement ce que ce redesign interdit : `apply_diffs()` sauvegarde un `.bak` applicatif (bricolage) au lieu d'utiliser une primitive OS atomique, et ne fait aucune validation préalable — il écrit au fur et à mesure qu'il trouve des correspondances.

### Décision

L'Applier est **Dumb et déterministe : jamais d'appel LLM, jamais de fuzzy matching**. Pour chaque bloc SEARCH (ADR-3), le compte d'occurrences décide : `count == 1` → écrit ; sinon lève une erreur typée. La boucle officielle de l'Applier est :

```
pré-validation totale de tous les CodeChange du lot
  -> staging de chaque nouveau contenu dans <path>.tmp
  -> rafale de os.replace(tmp, path) pour chaque fichier
```

Aucune écriture disque définitive n'a lieu tant que la validation de **l'ensemble du lot** n'a pas réussi. Le retry sur échec de patch (`StaleContextError` / `AmbiguousMatchError`) est une micro-boucle dédiée dans l'Orchestrateur, `max_patch_retries = 2`, visible dans l'UI PySide6, avec feedback riche au Coder (fichier à jour + raison précise). Si les retries s'épuisent : fallback en régénération du fichier entier.

### Alternatives rejetées et pourquoi

- **Journal WAL (`.applier_plan.json`)** — rejeté comme YAGNI. La fenêtre de crash qu'il protégerait est microscopique, et coder la récupération associée (fichier modifié à la main par l'utilisateur entre-temps, `.tmp` orphelin nettoyé par l'OS) est un gouffre de complexité disproportionné au risque réel.
- **`git stash` / `git checkout` comme mécanisme de rollback** — rejeté : introduit un état global mutable (le stash git est partagé, hors du contrôle strict de l'Applier), alors que le principe directeur de toute la session est d'éviter le bricolage applicatif au profit de primitives locales et déterministes.
- **Rollback en mémoire après écriture partielle** — rendu inutile par construction plutôt que résolu après coup : puisque la validation de **tout** le lot précède **toute** écriture disque, il n'existe jamais d'état partiel à annuler. Le `os.replace()` en rafale n'intervient qu'après un succès de validation intégral — il n'y a rien à « rollback ».
- **Réutiliser la boucle `max_corrections = 3` du Reviewer pour le retry de patch** — proposé initialement, puis rejeté : le Reviewer consomme ce budget pour de la logique métier (qualité du code), et une erreur mécanique de patch (bloc SEARCH introuvable) n'a rien à voir avec ça. Gaspiller ce budget dessus punirait l'agent pour une cause purement technique. D'où une micro-boucle séparée et dédiée, `max_patch_retries = 2`, dans `Orchestrator._run_agent_pipeline`.

### Conséquences

- Aucune corruption silencieuse possible : un match ambigu (N>1) échoue exactement comme une absence de match (0), jamais un remplacement partiel ou multiple.
- `os.replace()` est atomique côté OS (NTFS/POSIX) : pas de fenêtre où un fichier est à moitié écrit.
- Implémenté et testé dans `src/core/applier.py` (25 vérifications, voir Addendum).

### Contrat d'implémentation

```python
class StaleContextError(Exception):
    """Bloc SEARCH introuvable dans le fichier courant (count == 0)."""

class AmbiguousMatchError(Exception):
    """Bloc SEARCH trouvé plus d'une fois (count > 1)."""
```

Algorithme :

1. Pour chaque `CodeChange` du lot : localiser le bloc SEARCH dans le contenu courant du fichier (comparaison texte brut, après normalisation `\r\n` → `\n` uniquement — ADR-4).
   - `count == 0` → `StaleContextError(path, search_block)`
   - `count > 1` → `AmbiguousMatchError(path, search_block, count)`
   - `count == 1` → contenu de remplacement calculé, en mémoire uniquement.
2. Si **un seul** changement du lot échoue → tout le lot est abandonné, rien n'est écrit sur disque (pré-validation totale, pas d'écriture partielle du lot).
3. Si tous les changements valident : écrire chaque nouveau contenu dans `<path>.tmp` (staging).
4. Une fois **tous** les staging réussis : `os.replace(tmp_path, real_path)` en rafale pour chaque fichier du lot.
5. Pas de journal, pas de log de rollback, pas de fichier `.bak`.

Orchestrateur (branchement retry) :

- Compteur dédié `max_patch_retries = 2`, indépendant de `max_corrections = 3` (`orchestrator.py:680-681`, boucle du Reviewer).
- Échec de patch → feedback au Coder = contenu à jour du fichier + raison précise (`StaleContextError` vs `AmbiguousMatchError`), état visible dans l'UI PySide6.
- Retries épuisés → fallback : régénération du fichier entier (abandon du diff ciblé).

**Addendum (implémentation — `src/core/applier.py`)** — trois écarts par rapport au texte ci-dessus, tous nécessaires pour que le contrat promis tienne réellement en code, aucun n'était explicitement discuté en session :

- **Deux erreurs symétriques ajoutées** : `TargetAlreadyExistsError` (`create` sur un fichier déjà présent — jamais d'écrasement silencieux) et `TargetMissingError` (`patch`/`delete` sur un fichier absent). Le contrat Fail-Fast de l'ADR ne couvrait explicitement que le cas `patch` ambigu/introuvable ; laisser `create`/`delete` sans garde équivalente aurait été un angle mort du même principe, pas une exception à la règle.
- **Séquence de patchs sur un même fichier.** Un lot peut contenir plusieurs SEARCH/REPLACE visant le même chemin (le Coder édite deux endroits d'`app.py` en une réponse). Ils sont regroupés par chemin et appliqués **en mémoire, dans l'ordre de soumission**, chacun contre le résultat du précédent — sinon le 2e patch cherche à tort dans le fichier original inchangé. Mélanger `create`/`delete`/`patch` sur un même chemin dans un lot lève `ConflictingBatchError` : aucune sémantique n'a été décidée pour ce cas, donc on échoue plutôt que de deviner un ordre.
- **Piège CRLF spécifique à la plateforme.** `Path.read_text()`/`write_text()` traduisent silencieusement les fins de ligne par défaut sur Windows, sauf `newline=""` explicite. Sans ce paramètre sur *toutes* les lectures/écritures de l'Applier, la règle « uniquement `\r\n` → `\n`, rien d'autre » (ADR-4) serait violée par la plateforme elle-même : un fichier LF pourrait ressortir en CRLF sans qu'aucune ligne de logique métier ne le décide. L'Applier détecte la convention d'origine (`used_crlf`), travaille en `\n` normalisé pour le matching, puis restaure la convention d'origine sur l'intégralité du contenu avant écriture.
- **Résidu connu, accepté** : un dossier parent nouvellement créé pour un `create` (ex: `src/new/`) n'est pas nettoyé si le lot échoue ensuite. Risque jugé mineur (dossier vide, pas de contenu) — même raisonnement YAGNI que le rejet du journal WAL plus haut, pas re-tranché séparément.

Vérifié par script contre 25 cas : succès simple, `create`-si-existe, `patch`/`delete`-si-absent, `count==0`, `count>1` (avec `current_content` exposé), lot tout-ou-rien (aucune écriture si un seul changement échoue), séquence de patchs même fichier, conflit `create`+`patch` même fichier, préservation CRLF sur tout le fichier, nettoyage effectif des `.tmp` orphelins sur échec de staging simulé (avec index du changement fautif correctement rapporté), et évasion par symlink bloquée.

---

## ADR-3 — Format de diff du Coder : `SEARCH`/`REPLACE` remplace `<<<<====>>>>`

### Contexte

`src/tools/diff_parser.py` contient le bug concret que ce redesign cible directement :

- `extract_diff_blocks()` (ligne 6-24) parse un format `### filepath` / `<<<<` / `====` / `>>>>` propriétaire.
- `apply_diffs()` ligne 59 : `content_clean = content_clean.replace(old_code_clean, new_code)` — **sans `count=1`**, donc remplace **toutes** les occurrences en silence si le bloc `old_code` apparaît plusieurs fois. C'est exactement le risque d'écrasement que le contrat Fail-Fast (ADR-2) interdit.
- Lignes 52-54 : en cas d'échec de la recherche stricte, un fallback fuzzy tente `old_code_clean.strip() in content_clean` puis remplace sur la version strippée — c'est exactement le fuzzy matching que l'Applier « Dumb » (ADR-2) proscrit.

Ce fichier est la cible concrète du redesign, pas une nouveauté à bâtir à côté.

### Décision

Le format retenu pour les blocs produits par le Coder est le format Aider-style :

```
<<<<<<< SEARCH
<texte original, exact>
=======
<texte de remplacement>
>>>>>>> REPLACE
```

en remplacement du format `<<<<====>>>>` existant. La seule normalisation admise avant comparaison est `\r\n` → `\n` des deux côtés (voir raison mécanique en ADR-4).

### Alternatives rejetées et pourquoi

- **Adressage par numéro de ligne (`anchor`)** — rejeté : les LLM comptent mal les lignes. Un anchor `(start, end)` généré par le modèle dérive facilement d'une ligne ou deux dès que le fichier a été modifié entre la lecture et la génération, ce qui produit un remplacement au mauvais endroit sans qu'aucune erreur ne soit levée.
- **Format structuré (JSON) pour transporter `old_code`/`new_code`** — non retenu au profit du texte brut délimité par marqueurs : le modèle ciblé est un LLM local quantifié (llama.cpp, servi en interne), nettement plus sujet aux erreurs d'échappement (guillemets, retours ligne, antislash) dans une chaîne JSON que dans un bloc de texte brut copié tel quel. Le format SEARCH/REPLACE en texte brut est la norme éprouvée des agents de codage (référence explicite à Aider) précisément pour cette raison.
- **`.replace()` sans borne d'occurrence (comportement actuel, ligne 59)** — rejeté : remplace silencieusement toutes les occurrences au lieu d'échouer sur ambiguïté (ADR-2).
- **Fallback fuzzy sur `.strip()` (comportement actuel, lignes 52-54)** — rejeté : viole directement le contrat Fail-Fast de l'Applier (« jamais de fuzzy matching »).

### Conséquences

- Implémenté dans un nouveau module, `src/tools/code_parser.py` (pas une réécriture de `diff_parser.py` en place) — `diff_parser.py` reste tel quel pour l'instant, non câblé, jusqu'à ce que l'Orchestrateur (ADR-5) soit prêt à basculer dessus ; aucune régression sur le pipeline actuellement fonctionnel.
- Le bloc SEARCH extrait n'est **jamais** trimmé/normalisé au-delà des deux retours à la ligne strictement structurels introduits par le marqueur lui-même (voir Addendum) — un `.strip()` du parser romprait la garantie de correspondance caractère pour caractère que tout le reste de la chaîne (ADR-2, ADR-4) suppose acquise.
- `create` reste sur son format existant (`### filepath` + fence ` ``` ` classique, déjà utilisé par `extract_code_blocks()` dans `orchestrator.py`, jamais signalé comme buggé) plutôt que d'être unifié sous SEARCH/REPLACE avec un `search_block` vide — voir Alternative rejetée ci-dessous, ajoutée après la décision initiale du format.
- La suppression d'un fichier entier (`op="delete"`) nécessite un marqueur dédié, `<<<<<<< DELETE`, absent de la première formulation du format SEARCH/REPLACE — distinct d'un `patch` avec `replace_block=""`, qui vide une portion d'un fichier sans le supprimer.

### Alternative rejetée (ajout post-décision) — `create` unifié sous SEARCH/REPLACE

Envisagé : exprimer `create` comme un `SEARCH` vide + `REPLACE` plein, pour n'avoir qu'une seule grammaire. Rejeté pour deux raisons :

- **Conflit direct avec le contrat déjà posé** : le domaine (ADR-1) interdit explicitement `search_block=""` (`str.count("")` est pathologique — testé). Unifier aurait exigé soit violer cet invariant, soit un cas spécial de toute façon — l'unification n'aurait été qu'apparente.
- **Continuité avec l'existant** : `create` a déjà un chemin qui fonctionne (`extract_code_blocks()`), jamais mis en cause. Le garder évite une régression sur un mécanisme qui n'a jamais été le problème — seul `extract_diff_blocks()`/`apply_diffs()` (le patch) l'était.
- **Dispatch plus sûr** : distinguer `create`/`patch`/`delete` par **quel marqueur suit le header** (fence vs `<<<<<<< SEARCH` vs `<<<<<<< DELETE`) est un signal structurel sans ambiguïté — plus robuste qu'un signal déduit de la vacuité d'un champ, qu'un modèle pourrait produire par accident.

### Contrat d'implémentation (implémenté et testé — `src/tools/code_parser.py`)

Grammaire par occurrence de `### <filepath>` — dispatch sur le marqueur qui suit :

```
### <filepath>
```<lang optionnel>              ->  op="create", content = tout jusqu'à la fence fermante ```
<code...>
```

### <filepath>
<<<<<<< SEARCH                   ->  op="patch"
<bloc exact, byte-for-byte>
=======
<bloc de remplacement>
>>>>>>> REPLACE

### <filepath>
<<<<<<< DELETE                   ->  op="delete"  (auto-porté, pas de fermeture nécessaire)
```

- `parse_coder_output(text: str) -> list[CodeChange]` : une passe par header (`finditer` sur `^###\s+...$`), le corps de chaque bloc est borné par le header suivant (ou la fin du texte) — élimine structurellement tout le bruit conversationnel (préambule, transitions entre fichiers) sans logique de détection dédiée : seul ce qu'un marqueur délimite est retourné.
- Dispatch par proximité : dans le corps d'un header, on cherche laquelle des trois balises ouvrantes (fence, `<<<<<<< SEARCH`, `<<<<<<< DELETE`) apparaît en premier ; aucune trouvée → header ignoré (faux positif de type titre markdown, ou bruit).
- Retrait strict de deux retours à la ligne **structurels** seulement (celui qui suit immédiatement un marqueur ouvrant, celui qui précède immédiatement un marqueur fermant) — jamais un `.strip()` général : l'indentation et les espaces internes ressortent identiques à l'octet près (testé avec tabulations).
- `IncompleteOutputError(filepath=...)` : levée si une balise ouvrante (fence, `SEARCH`, séparateur `=======`) n'a pas trouvé sa fermeture correspondante avant la fin du bloc de ce fichier — jamais de bloc corrompu produit en silence, jamais de recollage approximatif de sortie tronquée.
- Aucune validation de chemin dans le parser : `RelPath(filepath)` (ADR-1) rejette déjà nativement une évasion (`../`, absolu, UNC) au moment de construire le `CodeChange` — pas de logique dupliquée.
- `diff_parser.py:59` (le `.replace()` sans `count=1`) n'est plus dans le chemin de ce nouveau format : le comptage/remplacement borné revient à l'Applier (ADR-2), pas au parser, qui reste strictement lexical.

Testé contre 22 cas : création simple, patch simple, delete, lot de 3 fichiers noyé dans du bruit conversationnel (préambule + transitions + conclusion), troncature sur chacune des 3 balises fermantes, évasion de chemin propagée depuis le domaine, faux header ignoré sans casser le reste du texte, tabulations et indentation profonde préservées à l'octet près.

---

## ADR-4 — Discipline du prompt système du Coder

### Contexte

Question posée en session : comment formuler la consigne d'indentation pour forcer un LLM local à copier un bloc SEARCH caractère pour caractère, sachant que l'indentation et les espaces invisibles sont le piège principal pour ce type de modèle ?

### Décision

Le prompt système du Coder repose sur quatre piliers :

1. **Cadrage copie-littérale** : la consigne demande explicitement de copier le bloc SEARCH depuis le fichier fourni, jamais de le régénérer de mémoire.
2. **Fragment le plus court possible** : le bloc SEARCH doit être le plus court fragment qui identifie sans ambiguïté le point d'édition (limite aussi le risque de faute de recopie sur un long bloc).
3. **Fichier brut injecté** : le contenu réel et complet du fichier cible est fourni dans le contexte du prompt — pas un résumé, pas une version reformatée — pour que le modèle ait une source à copier plutôt qu'à halluciner.
4. **Feedback whitespace visible au retry** : en cas d'échec (`StaleContextError`/`AmbiguousMatchError`), le message renvoyé au Coder rend les espaces/tabulations visibles pour que le modèle puisse s'auto-corriger sur ce point précis.

Une seule exception de normalisation est admise avant comparaison : `\r\n` → `\n`. Ce n'est pas du fuzzy matching, c'est un alignement d'encodage OS.

La canonisation des espaces/tabulations en tête de ligne est explicitement **refusée**.

### Alternatives rejetées et pourquoi

- **Canoniser les espaces/tabs (indentation) avant comparaison** — rejeté pour deux raisons mécaniques distinctes :
  - ça casserait le `.replace()` sur texte brut : les offsets entre le bloc SEARCH canonisé et le fichier réel (non canonisé) se désynchronisent, donc le remplacement final écrit une version altérée du fichier, pas le texte original modifié.
  - c'est sémantiquement dangereux : un Makefile distingue tabulation et espaces avec une signification différente (échec de build silencieux si confondus), et l'indentation en Python **est** la syntaxe. Canoniser reviendrait à modifier silencieusement le sens du code sous couvert de tolérance de formatage.

### Conséquences

- La seule pré-normalisation sûre, partout dans la chaîne (parser ADR-3, Applier ADR-2, prompt ici), est `\r\n` → `\n`.
- Le rendu « whitespace visible » du feedback de retry est un composant à concevoir (pas encore spécifié plus finement dans la session) : doit distinguer visuellement tabulation et espace dans les messages d'erreur renvoyés au modèle.

### Contrat d'implémentation

Fragments de formulation à intégrer au prompt système du Coder :

- Consigne de copie : *« Copie le bloc SEARCH caractère pour caractère depuis le fichier fourni ci-dessous — ne le régénère jamais de mémoire. »*
- Règle de sélection : choisir le fragment SEARCH le plus court qui identifie de façon unique l'emplacement à modifier.
- Injection de contexte : le contenu intégral et brut du fichier cible est inclus dans le prompt à chaque tentative (pas de résumé).
- Frontière de normalisation : uniquement `\r\n` → `\n`, appliquée symétriquement au fichier et au bloc SEARCH avant toute comparaison — aucune autre transformation (pas de `.strip()`, pas de collapse d'espaces, pas de retab).
- Feedback de retry (sur `StaleContextError` / `AmbiguousMatchError`) : inclut le contenu à jour du fichier et rend visibles les caractères d'espacement (tabulation vs espace) dans la zone concernée, plus la raison précise de l'échec.

### Addendum — prompt final, règle d'injection, feedback de retry (implémenté et testé)

**Règle d'injection retenue.** Ni tout le workspace (budget de tokens intenable), ni rien. Le plan JSON du Planner porte déjà un champ `arborescence` (liste des fichiers concernés par la tâche) avant que le Coder ne s'exécute — mécanisme existant dans `orchestrator.py`, pas une invention. Règle : injecter le contenu brut intégral de chaque fichier de `arborescence` qui **existe déjà sur disque** (rien à injecter pour un `create`, il n'y a rien à chercher dedans), **relu à chaque appel** — jamais un cache d'un tour précédent, sinon une correction réinjecterait un état périmé. Un Coder qui veut toucher un fichier hors de cette liste signale un trou de planification à corriger par une replanification, pas un patch à l'aveugle sans contenu de référence.

**Prompt système final** (à intégrer dans `CoderAgent._BASE_SYSTEM_PROMPT`, `src/agents/orchestrator.py`, au moment du câblage ADR-5 — voir note ci-dessous) :

```
Tu es un agent d'ingénierie logicielle d'élite. Ta mission est de modifier les
fichiers du projet selon la demande de l'utilisateur.
Tu ne rédiges pas de documentation, tu ne donnes pas d'explications superflues.
Tu produis uniquement des modifications de code au format strict spécifié ci-dessous.

⚠️ RÈGLES ABSOLUES POUR LA MODIFICATION DE FICHIERS EXISTANTS ⚠️
Pour modifier un fichier existant, tu DOIS utiliser le format SEARCH/REPLACE.

- Le bloc SEARCH doit être une COPIE EXACTE, CARACTÈRE POUR CARACTÈRE, du code
  affiché dans CONTENU RÉEL DES FICHIERS CIBLES ci-dessous. Ne le régénère
  JAMAIS de mémoire.
- Ne modifie JAMAIS l'indentation (espaces ou tabulations) du bloc SEARCH. Un
  seul espace de différence fait échouer le patch.
- Choisis le fragment le PLUS COURT possible qui reste unique dans le fichier
  — souvent 1 à 3 lignes suffisent. Ne recopie pas une fonction entière si ce
  n'est pas nécessaire.

SYNTAXE REQUISE (respecte scrupuleusement ces balises) :

Pour MODIFIER un fichier existant :
### chemin/vers/fichier.ext
<<<<<<< SEARCH
[texte original exact à remplacer]
=======
[nouveau texte]
>>>>>>> REPLACE

Pour CRÉER un nouveau fichier :
### chemin/vers/nouveau_fichier.ext
```langage
[contenu intégral du nouveau fichier]
```
(la balise ``` d'ouverture doit être refermée — un bloc non refermé sera rejeté)

Pour SUPPRIMER un fichier entier :
### chemin/vers/fichier_a_supprimer.ext
<<<<<<< DELETE

Chemins : toujours relatifs à la racine du projet. Jamais de chemin absolu, de
lettre de lecteur, ni de "..".

CONTEXTE ACTUEL DU PROJET :
{arborescence résumée — injectée par l'Orchestrateur}

CONTENU RÉEL DES FICHIERS CIBLES (source de vérité pour tes blocs SEARCH —
copie depuis ICI, jamais de mémoire) :
{contenu brut intégral de chaque fichier existant de l'arborescence du plan}
```

**Feedback de retry** — implémenté et testé dans `src/agents/coder_feedback.py`, `render_patch_failure(error: StaleContextError | AmbiguousMatchError) -> str` :

- Rend visibles espaces (`·`) et tabulations (`→`) **en début de ligne uniquement** — l'indentation est le point de défaillance identifié, pas le reste du texte ; noyer tout le message sous des points médians aurait ajouté du bruit sans ajouter de signal.
- Affiche côte à côte le `search_block` réellement envoyé par le Coder et le contenu réel actuel du fichier, tous deux avec l'indentation rendue visible — pour une comparaison directe plutôt qu'une description abstraite de l'écart.
- Pour `AmbiguousMatchError` : ajoute les numéros de ligne de chaque occurrence trouvée (aide concrètement à choisir un fragment plus spécifique).
- Testé (9 vérifications) : rendu correct pour les deux types d'erreur, tabulations et espaces distingués, et — vérification critique — les espaces internes ou de fin de ligne (ex. dans un commentaire) restent **intactes**, seule l'indentation de tête est transformée.

**Note d'implémentation délibérée.** `CoderAgent._BASE_SYSTEM_PROMPT` (`orchestrator.py`) n'est **pas encore modifié** pour pointer vers ce nouveau prompt. Le faire maintenant, sans câbler en même temps `code_parser.py`/`Applier` à la place de `extract_code_blocks()`/`diff_parser.py` (ADR-5), ferait produire au Coder un format que le pipeline actuel ne sait pas lire — cassant silencieusement le pipeline qui fonctionne aujourd'hui. Le nouveau prompt et le nouveau câblage doivent basculer **ensemble, atomiquement**, lors d'ADR-5 — jamais l'un sans l'autre.

---

## ADR-5 — Routage de l'Orchestrateur : triage 3 couches vers `AWAITING_VALIDATION`

### Contexte

Question posée en session : comment l'Orchestrateur décide-t-il qu'une tâche nécessite de passer par le Planner (découpage architecture complet) plutôt que d'aller directement au Coder pour une modification ciblée ?

### Décision

Triage à 3 couches, qui épuise les signaux gratuits avant de solliciter un LLM :

1. **Workspace vide** — signal gratuit, décide seul (workspace vide → Planner, pas de code existant à cibler).
2. **Symbole nommé existe** — signal gratuit (recherche du symbole cité dans la demande) : s'il existe déjà dans le code, la tâche est probablement une modification ciblée → Coder direct.
3. **Zone grise → triage LLM bon marché** — uniquement si les deux signaux précédents n'ont pas tranché, un appel LLM léger classe la tâche.

Le verdict du triage s'injecte **directement dans l'état existant `AWAITING_VALIDATION`** de la FSM de l'Orchestrateur (`CONVERSATION → AWAITING_VALIDATION → CODING → REVIEWING → AWAITING_USER_DECISION`, `src/agents/orchestrator.py`), plutôt que de créer un nouveau pipeline ou de nouveaux états. Une échappatoire manuelle est prévue, symétrique aux commandes existantes `redo`/`correct`.

### Alternatives rejetées et pourquoi

- **Construire un nouveau pipeline/état dédié au triage** — rejeté implicitement au profit de l'injection dans l'état `AWAITING_VALIDATION` déjà présent dans la FSM : cohérent avec le principe directeur de la session (réutiliser l'existant plutôt que multiplier les mécanismes ad hoc — le même raisonnement qui a fait rejeter, puis reconsidérer séparément, la réutilisation d'une boucle existante pour le retry de patch en ADR-2).

La session ne détaille pas d'autres routages alternatifs explicitement écartés (par ex. « toujours passer par le Planner » ou « toujours router au LLM ») — le triage à 3 couches est directement la conception retenue, motivée par le principe général d'épuiser le déterministe et le gratuit avant le probabiliste et le coûteux.

### Conséquences

- Le coût moyen de routage reste nul pour la majorité des tâches (couches 1 et 2 suffisent la plupart du temps) ; seul le cas ambigu paie le coût d'un appel LLM.
- Le routage ne modifie pas la FSM de l'Orchestrateur ; il ne fait que décider quelle branche alimente l'état `AWAITING_VALIDATION` existant.
- L'échappatoire manuelle doit être conçue en cohérence avec les commandes `redo`/`correct` déjà présentes côté utilisateur.

### Contrat d'implémentation

Arbre de décision :

```
si workspace_vide:
    -> Planner
sinon si symbole_nomme_existe(tache):
    -> Coder (direct)
sinon:
    verdict = classification_LLM_bon_marche(tache)   # zone grise uniquement
    -> Planner | Coder  selon verdict

# Dans tous les cas, le résultat du routage alimente
# PipelineState.AWAITING_VALIDATION (src/agents/orchestrator.py)
# — pas de nouvel état créé.

# Échappatoire manuelle : symétrique à redo / correct,
# permet à l'utilisateur d'imposer Planner ou Coder
# indépendamment du verdict du triage.
```

### Addendum — câblage réel (implémenté et testé)

Les quatre changements sont basculés **ensemble**, dans `src/agents/orchestrator.py`, exactement comme prévu par la note d'implémentation délibérée d'ADR-4 :

- `CoderAgent._BASE_SYSTEM_PROMPT` pointe désormais vers le prompt final ADR-4 (format SEARCH/REPLACE/DELETE).
- `Orchestrator._phase_coding` : boucle de retry dédiée (`_MAX_PATCH_RETRIES = 2`, constante de classe — distincte de `max_corrections` du Reviewer) autour de `parse_coder_output` (ADR-3) → `Applier.apply_batch` (ADR-2, exécuté via `asyncio.to_thread` pour ne jamais bloquer la boucle événementielle — c'est l'exigence non-bloquante posée au tout début de la session). Sur `IncompleteOutputError`/`StaleContextError`/`AmbiguousMatchError` : feedback construit (`render_patch_failure` pour les deux derniers), événement `patch_retry` émis vers l'UI, nouvelle tentative ; épuisement → échec propre, jamais de correction devinée. Le bookkeeping fichier par fichier (`file_start`/`file_done`, stats pour le Reviewer) est reconstruit à partir des chemins réellement retournés par l'Applier — plus depuis un dict de lignes que l'ancien mécanisme construisait lui-même.
- Injection de contenu (ADR-4) : `build_target_files_context(workspace_dir, arborescence)` — filtre par l'`arborescence` du plan, ignore silencieusement tout chemin qui échappe au sandbox (réutilise `resolve_safe_path`, extrait d'`applier.py` en fonction publique pour éviter une deuxième implémentation de la résolution symlink-safe) ou ne correspond à aucun fichier existant. Exécuté hors boucle événementielle (`asyncio.to_thread`).
- `Orchestrator._route_task` : couches 1 (`_workspace_has_files`) et 2 (`_prompt_references_existing_symbol`, régime sans LLM) déterministes ; couche 3 (`_cheap_triage`) un seul appel `_call_llm` avec `max_tokens=8`, `temperature=0.0`, réponse à un mot. Un routage direct appelle `PlannerAgent.generate_plan()` une seule fois (sans conversation) et injecte le résultat dans `AWAITING_VALIDATION` — zéro nouvel état dans la FSM. `_phase_conversation` est gardée en entrée (`if state != PLANNING_CONVERSATION: return`) pour rester un no-op silencieux quand le routage a déjà avancé l'état.
- Échappatoire manuelle : `TaskSubmission.force_planning: bool = False` — quand vrai, `_route_task` retourne immédiatement sans triage, forçant la conversation complète. Câblage UI (bouton/case à cocher dans `src/ui/`) non fait dans cette passe — c'est un ajout d'interface séparé, pas une décision d'architecture restante.
- `extract_code_blocks`/`save_code_files`/`diff_parser.py` restent inchangés et continuent d'alimenter `_process_task_legacy` (modes Ask/Edit) — hors du périmètre de ce redesign, qui ne couvre que le mode Agent.

Testé (22 vérifications, LLM entièrement stubbé — aucun modèle réel requis pour valider la mécanique) : les 3 fonctions de triage pures ; le prompt Coder se formate sans erreur ; la boucle de retry sur `_phase_coding` — succès après un `AmbiguousMatchError` (2 appels), échec propre après épuisement (`_MAX_PATCH_RETRIES + 1` appels, fichier original jamais corrompu), succès après un `IncompleteOutputError` ; le routage — workspace vide reste en conversation, symbole existant saute direct à `AWAITING_VALIDATION` avec le plan minimal correctement stocké, `force_planning` court-circuite le triage même quand un symbole existe.

---

## Validation d'intégration — Parser → Applier, banc d'essai sans LLM

Avant de brancher le prompt Coder (ADR-4) ou le routage Orchestrateur (ADR-5), le
"Moteur d'Écriture" (`code_parser.py` → `Applier`) a été validé isolément, texte
brut jusqu'au disque, sans dépendre du LLM ni de la FSM de l'Orchestrateur. Objectif
explicite : si un problème apparaît plus tard une fois le LLM branché, on sait par
élimination que ce n'est pas un défaut de cette chaîne.

`Applier(workspace).apply_batch(parse_coder_output(text))` fonctionne sans aucun
code de liaison — les deux modules communiquent uniquement via `CodeChange`/`RelPath`
(ADR-1), preuve que le contrat de domaine tient réellement la jonction. Vérifié sur
5 scénarios bout en bout (20 vérifications) :

1. Lot réaliste (`create` + `patch` + `delete`) noyé dans du bruit conversationnel → les 3 fichiers corrects sur disque, aucun résidu `.tmp`.
2. Deux blocs SEARCH/REPLACE distincts pour le même fichier dans un seul texte → le parser ne les fusionne pas, l'Applier les séquence correctement en mémoire (résultat des deux patchs appliqués).
3. `SEARCH` ciblant un contenu périmé → `StaleContextError` remonte jusqu'à l'appelant avec `current_content` exploitable, fichier intact.
4. Sortie tronquée → `IncompleteOutputError` lève avant que l'Applier ne soit jamais appelé ; aucune écriture possible par construction.
5. Lot de 3 fichiers réels dont un ambigu → **aucun** des 3 n'est touché, pas seulement le fautif — le tout-ou-rien traverse la frontière parser/Applier intact.

## Clôture

Le design décrit dans ce document est **arrêté et entièrement implémenté** — les cinq décisions, leurs alternatives rejetées et leurs raisons ont été validées en session le 2026-07-20, et chacune a un contrat de code testé qui lui correspond.

État d'implémentation : **fait, de bout en bout — 106 vérifications au total** (`src/domain/code_change.py`, `src/core/applier.py`, `src/tools/code_parser.py`, banc d'essai d'intégration parser→Applier, `src/agents/coder_feedback.py`, câblage `src/agents/orchestrator.py`), sans qu'un seul test n'ait nécessité un LLM réel — chaque couche a été validée par ses propres frontières (fonctions pures, stubs, monkeypatchs), jamais par un test bout-en-bout dépendant du modèle. C'est la garantie posée dès le banc d'essai Parser→Applier : si un problème apparaît une fois un vrai modèle branché, ce sera par élimination un problème de génération (prompt, sortie du LLM), jamais un défaut de cette chaîne.

Ce qui reste, explicitement hors du périmètre de cet ADR :

- **Câblage UI** de l'échappatoire manuelle `force_planning` (bouton/case à cocher côté PySide6) — le champ backend existe et est respecté par `_route_task`, mais rien ne l'expose encore à l'utilisateur.
- **Validation avec un LLM réel** — tous les tests utilisent des réponses stubbées ; le comportement effectif dépend de la fidélité du modèle local aux règles du prompt (ADR-4), qui ne peut se vérifier qu'à l'usage.
- Le **Reviewer** (comment il s'articule avec ce nouveau pipeline au-delà de la lecture de `_last_code_output`) n'a pas été revisité — son contrat d'entrée n'a pas changé, mais son rôle exact face à des échecs mécaniques déjà filtrés par l'Applier reste une question ouverte, mise de côté au profit de la cimentation des quatre fondations.

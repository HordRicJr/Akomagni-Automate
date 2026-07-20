"""
Outil de recherche web headless via Playwright.

Permet aux agents de rechercher des informations sur le web de manière
automatique et d'extraire le contenu textuel des pages, sans interface
graphique. Utilisé pour la documentation, les solutions à des erreurs, etc.
"""

from __future__ import annotations

import asyncio
from typing import Any

from loguru import logger
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Modèles de données
# ---------------------------------------------------------------------------


class WebSearchResult(BaseModel):
    """Résultat d'une recherche web."""

    title: str = Field(default="", description="Titre de la page")
    url: str = Field(default="", description="URL de la page")
    content: str = Field(default="", description="Contenu textuel extrait")
    snippet: str = Field(default="", description="Extrait court du contenu")


# ---------------------------------------------------------------------------
# Moteur de recherche web
# ---------------------------------------------------------------------------


class WebSearchTool:
    """Outil de recherche web utilisant Playwright (headless).

    Fonctionne en mode headless Chromium pour extraire le contenu
    textuel des pages web sans interface graphique.
    """

    def __init__(self) -> None:
        """Initialise l'outil de recherche web."""
        self._browser: Any = None
        self._playwright: Any = None

    async def _ensure_browser(self) -> Any:
        """S'assure que le navigateur headless est lancé.

        Returns:
            Instance du navigateur Playwright.

        Raises:
            RuntimeError: Si Playwright n'est pas installé ou configuré.
        """
        if self._browser is not None:
            return self._browser

        try:
            from playwright.async_api import async_playwright

            self._playwright = await async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-gpu"],
            )
            logger.info("Playwright Chromium lancé (headless)")
            return self._browser
        except ImportError:
            logger.error(
                "Playwright n'est pas installé. Exécutez :\n"
                "  pip install playwright\n"
                "  playwright install chromium"
            )
            raise RuntimeError("Playwright non disponible")
        except Exception as exc:
            logger.error(f"Erreur lors du lancement de Playwright : {exc}")
            raise RuntimeError(f"Impossible de lancer le navigateur : {exc}")

    async def fetch_page(self, url: str, timeout_ms: int = 15000) -> WebSearchResult:
        """Récupère et extrait le contenu textuel d'une page web.

        Args:
            url: L'URL de la page à extraire.
            timeout_ms: Timeout en millisecondes.

        Returns:
            Résultat contenant le titre et le contenu de la page.
        """
        logger.info(f"🌐 Fetch page : {url}")

        try:
            browser = await self._ensure_browser()
            page = await browser.new_page()

            try:
                await page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")

                title = await page.title()

                # Extraire le texte principal (en excluant les scripts, styles, nav, etc.)
                content = await page.evaluate(
                    """
                    () => {
                        // Supprimer les éléments non pertinents
                        const remove = ['script', 'style', 'nav', 'footer', 'header',
                                        'aside', 'iframe', 'noscript'];
                        remove.forEach(tag => {
                            document.querySelectorAll(tag).forEach(el => el.remove());
                        });
                        // Récupérer le contenu principal
                        const main = document.querySelector('main, article, .content, #content');
                        return (main || document.body).innerText.trim();
                    }
                    """
                )

                # Limiter la taille du contenu
                content = content[:5000] if content else ""
                snippet = content[:300] if content else ""

                result = WebSearchResult(
                    title=title or "",
                    url=url,
                    content=content,
                    snippet=snippet,
                )
                logger.success(f"  ✓ Page récupérée : {title[:60]}")
                return result

            finally:
                await page.close()

        except Exception as exc:
            logger.error(f"Erreur lors du fetch de {url} : {exc}")
            return WebSearchResult(
                url=url,
                content=f"Erreur lors de la récupération : {exc}",
            )

    async def search_duckduckgo(
        self, query: str, max_results: int = 3
    ) -> list[WebSearchResult]:
        """Effectue une recherche DuckDuckGo et extrait les résultats.

        Utilise DuckDuckGo HTML (lite) pour une recherche sans JavaScript
        complexe, respectant la vie privée.

        Args:
            query: Requête de recherche.
            max_results: Nombre maximum de résultats à retourner.

        Returns:
            Liste de résultats de recherche.
        """
        logger.info(f"🔍 Recherche web : '{query}'")

        try:
            browser = await self._ensure_browser()
            page = await browser.new_page()

            try:
                # Utiliser DuckDuckGo HTML lite
                search_url = f"https://html.duckduckgo.com/html/?q={query}"
                await page.goto(search_url, timeout=15000, wait_until="domcontentloaded")

                # Extraire les liens de résultats
                results_data = await page.evaluate(
                    f"""
                    () => {{
                        const results = [];
                        const links = document.querySelectorAll('.result__a');
                        for (let i = 0; i < Math.min(links.length, {max_results}); i++) {{
                            const link = links[i];
                            const snippet_el = link.closest('.result')?.querySelector('.result__snippet');
                            results.push({{
                                title: link.textContent.trim(),
                                url: link.href,
                                snippet: snippet_el ? snippet_el.textContent.trim() : ''
                            }});
                        }}
                        return results;
                    }}
                    """
                )

                results: list[WebSearchResult] = []
                for item in results_data:
                    results.append(
                        WebSearchResult(
                            title=item.get("title", ""),
                            url=item.get("url", ""),
                            snippet=item.get("snippet", ""),
                            content=item.get("snippet", ""),
                        )
                    )

                logger.success(f"  ✓ {len(results)} résultat(s) trouvé(s)")
                return results

            finally:
                await page.close()

        except Exception as exc:
            logger.error(f"Erreur de recherche web : {exc}")
            return []

    async def close(self) -> None:
        """Ferme le navigateur headless et libère les ressources."""
        try:
            if self._browser:
                await self._browser.close()
                self._browser = None
            if self._playwright:
                await self._playwright.stop()
                self._playwright = None
            logger.info("Playwright fermé.")
        except Exception as exc:
            logger.error(f"Erreur lors de la fermeture de Playwright : {exc}")


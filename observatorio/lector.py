"""Lector: abre cada página en un navegador real (Playwright) y extrae el texto principal.

El buscador lee un índice que puede estar desfasado; las decisiones se toman con la página en vivo.
"""

import asyncio
import io
import time
from typing import Protocol, Self
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx
import trafilatura
from playwright.async_api import Browser, Playwright, Route, async_playwright
from playwright.async_api import Error as ErrorPlaywright

from .modelos import Pagina
from .red import AGENTE, Filtro, URLNoPermitida, descargar

DESCARTAR_RECURSOS = {"image", "media", "font", "websocket"}
MIN_TEXTO = 200


class LectorPaginas(Protocol):
    async def leer(self, url: str) -> Pagina: ...


class Lector:
    def __init__(self, filtro: Filtro, http: httpx.AsyncClient, paralelo: int = 3, pausa: float = 1.0):
        self._filtro, self._http, self._pausa = filtro, http, pausa
        self._turno = asyncio.Semaphore(paralelo)
        self._arranque = asyncio.Lock()
        self._por_host: dict[str, asyncio.Lock] = {}
        self._ultima: dict[str, float] = {}
        self._robots: dict[str, RobotFileParser] = {}
        self._pw: Playwright | None = None
        self._navegador: Browser | None = None

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._navegador:
            await self._navegador.close()
        if self._pw:
            await self._pw.stop()

    async def _abrir(self) -> Browser:
        async with self._arranque:
            if self._navegador is None:
                self._pw = await async_playwright().start()
                self._navegador = await self._pw.chromium.launch()
            return self._navegador

    async def leer(self, url: str) -> Pagina:
        host = urlsplit(url).netloc
        async with self._turno, self._por_host.setdefault(host, asyncio.Lock()):
            espera = self._pausa - (time.monotonic() - self._ultima.get(host, -1e9))
            if espera > 0:
                await asyncio.sleep(espera)
            try:
                await self._filtro.comprobar(url)
                if not await self._permitida(url):
                    return Pagina(url=url, ok=False, motivo="robots.txt no permite leerla")
                if urlsplit(url).path.lower().endswith(".pdf"):
                    return await self._leer_pdf(url)
                return await self._navegar(await self._destino(url))
            except URLNoPermitida as e:
                return Pagina(url=url, ok=False, motivo=str(e))
            except (ErrorPlaywright, httpx.HTTPError) as e:
                return Pagina(url=url, ok=False, motivo=f"No se pudo abrir ({type(e).__name__})")
            finally:
                self._ultima[host] = time.monotonic()

    async def _permitida(self, url: str) -> bool:
        p = urlsplit(url)
        base = f"{p.scheme}://{p.netloc}"
        if base not in self._robots:
            robot = RobotFileParser()
            try:
                r = await descargar(self._http, base + "/robots.txt")
                robot.parse(r.text.splitlines() if r.status_code == 200 else [])
            except (httpx.HTTPError, URLNoPermitida):
                robot.parse([])
            self._robots[base] = robot
        return self._robots[base].can_fetch(AGENTE, url)

    async def _destino(self, url: str) -> str:
        """Sigue las redirecciones con el cliente protegido: Playwright no deja interceptarlas."""
        async with self._http.stream("GET", url) as r:
            return str(r.url)

    async def _navegar(self, url: str) -> Pagina:
        navegador = await self._abrir()
        contexto = await navegador.new_context(
            user_agent=None, locale="en-US", accept_downloads=False, service_workers="block"
        )
        try:

            async def filtrar(ruta: Route) -> None:
                if ruta.request.resource_type in DESCARTAR_RECURSOS:
                    return await ruta.abort()
                try:
                    await self._filtro.comprobar(ruta.request.url)
                except URLNoPermitida:
                    return await ruta.abort("blockedbyclient")
                await ruta.continue_()

            await contexto.route("**/*", filtrar)
            pagina = await contexto.new_page()
            respuesta = await pagina.goto(url, wait_until="domcontentloaded", timeout=30_000)
            await self._filtro.comprobar(pagina.url)
            estado = respuesta.status if respuesta else 0
            if estado >= 400:
                return Pagina(url=pagina.url, ok=False, motivo=f"La web respondió {estado}")
            try:
                await pagina.wait_for_load_state("networkidle", timeout=5_000)
            except ErrorPlaywright:
                pass  # Muchas webs mantienen conexiones abiertas; basta con lo que ya se ha cargado.
            html, titulo = await pagina.content(), await pagina.title()
            texto = trafilatura.extract(html, include_tables=True, include_comments=False, favor_recall=True) or ""
            if len(texto) < MIN_TEXTO:
                texto = (await pagina.inner_text("body")).strip()
            if len(texto) < MIN_TEXTO:
                return Pagina(url=pagina.url, titulo=titulo, ok=False, motivo="Página sin texto legible")
            return Pagina(url=pagina.url, titulo=titulo, texto=texto[:200_000])
        finally:
            await contexto.close()

    async def _leer_pdf(self, url: str) -> Pagina:
        from pypdf import PdfReader
        from pypdf.errors import PyPdfError

        r = await descargar(self._http, url)
        if r.status_code >= 400:
            return Pagina(url=url, ok=False, motivo=f"La web respondió {r.status_code}")
        try:
            lector = PdfReader(io.BytesIO(r.content))
            texto = "\n".join(p.extract_text() for p in lector.pages[:60])
        except (PyPdfError, ValueError):
            return Pagina(url=url, ok=False, motivo="PDF ilegible")
        if len(texto) < MIN_TEXTO:
            return Pagina(url=url, ok=False, motivo="PDF sin texto")
        return Pagina(url=str(r.url), titulo=url.rsplit("/", 1)[-1], texto=texto[:200_000])

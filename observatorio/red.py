"""Acceso HTTP a Internet con protección SSRF.

Las URL proceden de buscadores y de páginas de terceros: no pueden llevar al punto de metadatos de Azure,
al servicio de identidad del contenedor ni a la red interna.
"""

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit

import httpx

AGENTE = "ObservatorioTecnologico/0.1 (+vigilancia tecnologica)"
MAX_BYTES = 8_000_000


class URLNoPermitida(Exception):
    pass


class Filtro:
    def __init__(self, locales: str = "", bloqueados: list[str] | None = None):
        self._locales = {h.strip().lower() for h in locales.split(",") if h.strip()}
        self._bloqueados = [d.lower() for d in bloqueados or []]
        self._cache: dict[str, bool] = {}

    async def comprobar(self, url: str) -> None:
        p = urlsplit(url)
        host = (p.hostname or "").lower()
        if p.netloc.lower() in self._locales:
            return
        try:
            puerto = p.port
        except ValueError as e:
            raise URLNoPermitida("Puerto no válido") from e
        if p.scheme not in ("http", "https") or not host or p.username or puerto not in (None, 80, 443):
            raise URLNoPermitida("Solo se admiten URL http(s) públicas")
        if any(en_dominio(host, d) for d in self._bloqueados):
            raise URLNoPermitida("Dominio bloqueado en los parámetros")
        if host not in self._cache:
            self._cache[host] = await self._es_publico(host)
        if not self._cache[host]:
            raise URLNoPermitida("El host no resuelve a una dirección pública")

    @staticmethod
    async def _es_publico(host: str) -> bool:
        try:
            infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
        except (socket.gaierror, UnicodeError):
            return False
        direcciones = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
        return bool(direcciones) and all(d.is_global and not d.is_multicast for d in direcciones)


def en_dominio(host: str, dominio: str) -> bool:
    host, dominio = host.lower().removeprefix("www."), dominio.lower().strip().removeprefix("www.")
    return bool(dominio) and (host == dominio or host.endswith("." + dominio))


def normalizar_url(url: str) -> str:
    """Quita fragmento y parámetros de seguimiento para no leer dos veces la misma página."""
    p = urlsplit(url.strip())
    consulta = "&".join(
        q for q in p.query.split("&") if q and not q.lower().startswith(("utm_", "gclid", "fbclid", "ocid", "wt."))
    )
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/") or "/", consulta, ""))


def cliente(filtro: Filtro, transporte: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    async def antes(peticion: httpx.Request) -> None:
        # httpx lo invoca también en cada redirección.
        await filtro.comprobar(str(peticion.url))

    return httpx.AsyncClient(
        follow_redirects=True,
        max_redirects=5,
        timeout=30,
        headers={"User-Agent": AGENTE},
        event_hooks={"request": [antes]},
        transport=transporte,
    )


async def descargar(http: httpx.AsyncClient, url: str, **kw) -> httpx.Response:
    """GET con límite de tamaño."""
    async with http.stream("GET", url, **kw) as r:
        trozos, total = [], 0
        async for t in r.aiter_bytes():
            total += len(t)
            if total > MAX_BYTES:
                raise URLNoPermitida("Respuesta demasiado grande")
            trozos.append(t)
        # Los bytes ya vienen descomprimidos: se retira la cabecera para no descomprimir dos veces.
        cab = [(k, v) for k, v in r.headers.items() if k.lower() not in ("content-encoding", "content-length")]
        return httpx.Response(r.status_code, headers=cab, content=b"".join(trozos), request=r.request)

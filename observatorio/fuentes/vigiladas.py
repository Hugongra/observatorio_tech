"""Fuentes que el equipo decide vigilar: RSS/Atom y páginas concretas (notas de versión, retiradas...)."""

import calendar
from datetime import UTC, date, datetime, timedelta

import feedparser
import httpx

from ..almacen import Almacen
from ..lector import LectorPaginas
from ..modelos import Candidato, Tecnologia, huella
from ..red import URLNoPermitida, descargar
from .estructuradas import ErrorFuente


async def feed(http: httpx.AsyncClient, t: Tecnologia, url: str, ventana: int) -> list[Candidato]:
    try:
        r = await descargar(http, url)
        r.raise_for_status()
    except (httpx.HTTPError, URLNoPermitida) as e:
        raise ErrorFuente(f"No se pudo leer el feed {url} ({type(e).__name__})") from e
    desde = date.today() - timedelta(days=ventana)
    salida = []
    for e in feedparser.parse(r.content).entries[:60]:
        momento = e.get("published_parsed") or e.get("updated_parsed")
        fecha = datetime.fromtimestamp(calendar.timegm(momento), UTC).date() if momento else None
        if not e.get("link") or (fecha and fecha < desde):
            continue
        salida.append(
            Candidato(
                clave_tecnologia=t.clave,
                url=e["link"],
                titulo=e.get("title", "")[:200],
                resumen=e.get("summary", "")[:1500],
                fecha=fecha,
                origen="feed",
            )
        )
    return salida


async def pagina(lector: LectorPaginas, almacen: Almacen, t: Tecnologia, url: str) -> list[Candidato]:
    """Compara la página con la última lectura y devuelve solo lo añadido. La primera vez, entera."""
    p = await lector.leer(url)
    if not p.ok:
        raise ErrorFuente(f"No se pudo leer {url}: {p.motivo}")
    lineas = [ln.strip() for ln in p.texto.splitlines() if ln.strip()]
    marcas = [huella(ln) for ln in lineas]
    id = huella(url)
    antes = almacen.visto("pagina_vigilada", id)
    conocidas = set(antes["lineas"]) if antes else set()
    nuevas = [ln for ln, m in zip(lineas, marcas, strict=True) if m not in conocidas]
    almacen.marcar("pagina_vigilada", id, url=url, lineas=marcas[:5000])
    if not nuevas or sum(map(len, nuevas)) < 40:
        return []
    return [
        Candidato(
            clave_tecnologia=t.clave,
            url=url,
            titulo=p.titulo or t.nombre_publico,
            resumen="\n".join(nuevas)[:3000],
            origen="pagina",
        )
    ]

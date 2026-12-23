"""Fuentes con datos estructurados: endoflife.date, OSV y GitHub Releases.

Responden sin buscador ni modelos, así que son baratas, exactas y se consultan a diario.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import httpx

from ..modelos import Candidato, Tecnologia
from ..red import URLNoPermitida, descargar
from ..versiones import ciclo, en_intervalo, leer_fecha, leer_version, salto

EOL = "https://endoflife.date/api/v1/products/"
OSV = "https://api.osv.dev/v1/query"
GITHUB = "https://api.github.com/repos/"


class ErrorFuente(Exception):
    pass


@dataclass
class FinSoporte:
    ciclo: str
    fecha: date | None
    terminado: bool
    destino: str | None
    url: str


@dataclass
class Vulnerabilidades:
    ids: list[str]
    graves: list[str]
    dudosas: list[str]
    destino: str | None
    detalles: list[tuple[str, str]] = field(default_factory=list)


async def _json(http: httpx.AsyncClient, metodo: str, url: str, **kw) -> Any:
    try:
        r = await descargar(http, url, **kw) if metodo == "GET" else await http.request(metodo, url, **kw)
        if r.status_code == 404:
            raise ErrorFuente(f"No existe en la fuente: {url}")
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError, URLNoPermitida) as e:
        raise ErrorFuente(f"{httpx.URL(url).host} no responde ({type(e).__name__})") from e


async def fin_soporte(http: httpx.AsyncClient, t: Tecnologia) -> FinSoporte | None:
    """Ciclo de vida de la versión en uso. La versión no se envía: se descarga el producto entero."""
    datos = (await _json(http, "GET", EOL + str(t.endoflife)))["result"]
    lanzamientos = datos.get("releases") or []
    nombre = ciclo(t.version, [r["name"] for r in lanzamientos])
    actual = next((r for r in lanzamientos if r["name"] == nombre), None)
    if not actual:
        return None
    fecha = leer_fecha(actual.get("eolFrom"))
    if not actual.get("isEol") and fecha is None:
        return None
    vigentes = [r["name"] for r in lanzamientos if r.get("isMaintained") and leer_version(r["name"])]
    vigentes.sort(key=lambda n: leer_version(n), reverse=True)  # type: ignore[arg-type, return-value]
    return FinSoporte(
        ciclo=str(nombre),
        fecha=fecha,
        terminado=bool(actual.get("isEol")),
        destino=vigentes[0] if vigentes and vigentes[0] != nombre else None,
        url=f"https://endoflife.date/{t.endoflife}",
    )


def _grave(v: dict[str, Any]) -> bool:
    nivel = str((v.get("database_specific") or {}).get("severity", "")).upper()
    if nivel:
        return nivel in ("HIGH", "CRITICAL")
    vector = " ".join(str(s.get("score", "")) for s in v.get("severity") or [])
    # Sin etiqueta de severidad: vector de red, sin privilegios ni interacción, e impacto alto.
    return "AV:N" in vector and "PR:N" in vector and "UI:N" in vector and bool(re.search(r"[CIA]:H", vector))


async def vulnerabilidades(http: httpx.AsyncClient, t: Tecnologia) -> Vulnerabilidades | None:
    """Avisos que afectan a la versión en uso. Se pide el paquete completo y se compara en local."""
    if not t.osv or not leer_version(t.version):
        return None
    cuerpo: dict[str, Any] = {"package": {"name": t.osv.paquete, "ecosystem": t.osv.ecosistema}}
    lista: list[dict[str, Any]] = []
    for _ in range(20):
        datos = await _json(http, "POST", OSV, json=cuerpo)
        lista += datos.get("vulns") or []
        if not datos.get("next_page_token"):
            break
        cuerpo["page_token"] = datos["next_page_token"]

    res = Vulnerabilidades([], [], [], None)
    correcciones: list[str] = []
    vistos: set[str] = set()
    for v in lista:
        nombres = {v["id"], *(v.get("aliases") or [])}
        if v.get("withdrawn") or nombres & vistos:
            continue
        afecta, corregida = _afectada(v, t)
        if afecta is False:
            continue
        vistos |= nombres
        id = next((n for n in sorted(nombres) if n.startswith("CVE-")), v["id"])
        if afecta is None:
            res.dudosas.append(id)
            continue
        res.ids.append(id)
        if _grave(v):
            res.graves.append(id)
        res.detalles.append((f"https://osv.dev/vulnerability/{v['id']}", str(v.get("summary") or id)[:200]))
        if corregida:
            correcciones.append(corregida)
    if correcciones:
        res.destino = max(correcciones, key=lambda c: leer_version(c) or leer_version("0"))  # type: ignore
    return res if res.ids or res.dudosas else None


def _afectada(v: dict[str, Any], t: Tecnologia) -> tuple[bool | None, str | None]:
    dudosa = False
    for a in v.get("affected") or []:
        if (a.get("package") or {}).get("name", "").lower() != t.osv.paquete.lower():  # type: ignore[union-attr]
            continue
        if t.version in (a.get("versions") or []) and not a.get("ranges"):
            return True, None
        for r in a.get("ranges") or []:
            if r.get("type") == "GIT":
                continue
            for ini, fin, ultima in _tramos(r.get("events") or []):
                estado = en_intervalo(t.version, ini, fin, ultima)
                if estado:
                    return True, fin
                dudosa |= estado is None
    return (None if dudosa else False), None


def _tramos(eventos: Iterable[dict[str, str]]) -> list[tuple[str, str | None, str | None]]:
    tramos, inicio = [], None
    for e in eventos:
        if "introduced" in e:
            inicio = e["introduced"]
        elif inicio is not None and ("fixed" in e or "last_affected" in e):
            tramos.append((inicio, e.get("fixed"), e.get("last_affected")))
            inicio = None
    if inicio is not None:
        tramos.append((inicio, None, None))
    return tramos


AVISO = re.compile(r"breaking|deprecat|removed?\b|end of (?:life|support)|migration|security|CVE-", re.I)


async def lanzamientos(http: httpx.AsyncClient, t: Tecnologia, ventana: int, token: str = "") -> list[Candidato]:
    """Versiones publicadas que merece la pena leer: salto mayor o avisos de ruptura."""
    cab = {"Accept": "application/vnd.github+json"} | ({"Authorization": f"Bearer {token}"} if token else {})
    datos = await _json(http, "GET", f"{GITHUB}{t.github}/releases?per_page=20", headers=cab)
    desde = date.today() - timedelta(days=ventana)
    salida = []
    for r in datos:
        fecha = leer_fecha(r.get("published_at"))
        if r.get("draft") or r.get("prerelease") or not fecha or fecha < desde:
            continue
        nueva, notas = r.get("tag_name") or "", r.get("body") or ""
        dif = salto(t.version, nueva)
        if t.version and leer_version(nueva) and dif is None:
            continue  # Ya se usa esa versión o una posterior.
        if dif == "mayor" or AVISO.search(notas):
            titulo = f"{t.nombre_publico} {nueva}"
            salida.append(
                Candidato(
                    clave_tecnologia=t.clave,
                    url=r["html_url"],
                    titulo=titulo,
                    resumen=notas[:1500],
                    fecha=fecha,
                    origen="github",
                )
            )
    return salida[:4]

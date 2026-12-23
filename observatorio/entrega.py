"""Informe HTML y avisos."""

import logging
from datetime import date

import httpx
from jinja2 import Environment, PackageLoader, select_autoescape

from .flujo import Servicios
from .modelos import Ejecucion, Hallazgo, ahora

log = logging.getLogger("observatorio")

ETIQUETAS = {
    "obsoleto": "Obsoleto",
    "cambio_necesario": "Cambio necesario",
    "conviene_evaluar": "Conviene evaluar",
    "informativo": "Informativo",
    "descartar": "Descartado",
    "confirmado": "Confirmado",
    "probable": "Fuente secundaria",
    "por_verificar": "Por verificar",
    "fin_de_soporte": "Fin de soporte",
    "vulnerabilidad": "Vulnerabilidad",
    "cambio_incompatible": "Cambio incompatible",
    "licencia_o_precio": "Licencia o precio",
    "nueva_version": "Nueva versión",
    "capacidad_nueva": "Capacidad nueva",
    "alternativa": "Alternativa",
    "ninguno": "Sin clasificar",
}

entorno = Environment(
    loader=PackageLoader("observatorio", "plantillas"),
    autoescape=select_autoescape(["html", "j2"]),
    trim_blocks=True,
    lstrip_blocks=True,
)
entorno.filters["etiqueta"] = lambda v: ETIQUETAS.get(str(v), str(v))
entorno.filters["fecha"] = lambda d: f"{d:%d/%m/%Y}" if d else ""


def http_seguro(url: str) -> str:
    return url if url.startswith(("https://", "http://")) else "#"


entorno.filters["enlace"] = http_seguro


def plazo(h: Hallazgo) -> str:
    if not h.fecha_efecto:
        return ""
    d = (h.fecha_efecto - date.today()).days
    if d == 0:
        return "hoy"
    return f"dentro de {d} días" if d > 0 else f"hace {-d} días"


entorno.filters["plazo"] = plazo


def componer(s: Servicios, e: Ejecucion) -> str:
    abiertos = [h for h in s.almacen.hallazgos() if h.estado not in ("resuelto", "no_aplica")]
    nuevos, cambiados = set(e.nuevos), set(e.actualizados)
    return entorno.get_template("informe.html.j2").render(
        e=e,
        url_panel=s.ajustes.url_panel,
        generado=ahora(),
        novedades=[h for h in abiertos if h.id in nuevos],
        cambios=[h for h in abiertos if h.id in cambiados],
        resto=[h for h in abiertos if h.id not in nuevos | cambiados and h.decision.veredicto.peso >= 2],
        urgentes=sum(h.decision.veredicto.peso >= 3 for h in abiertos),
        aplicaciones=[a for a in s.almacen.aplicaciones() if a.estado == "aprobado"],
    )


async def entregar(s: Servicios, e: Ejecucion) -> None:
    html = componer(s, e)
    e.informe = f"informes/{e.id}.html"
    s.archivos.guardar(e.informe, html.encode(), "text/html; charset=utf-8")
    tocados = [h for h in s.almacen.hallazgos() if h.id in {*e.nuevos, *e.actualizados}]
    avisos = [h for h in tocados if h.avisa and h.estado not in ("no_aplica", "resuelto")]
    # A diario solo se interrumpe si algo obliga a actuar. El informe completo se envía siempre.
    if not s.ajustes.webhook_avisos or (e.modo == "diario" and not avisos):
        return
    if avisos:
        asunto = f"Observatorio: {len(avisos)} " + ("cambio obliga" if len(avisos) == 1 else "cambios obligan")
        asunto += " a actuar"
    else:
        asunto = "Observatorio: informe semanal, sin cambios que obliguen a actuar"
    cuerpo = entorno.get_template("correo.html.j2").render(
        e=e, avisos=avisos, otros=len(tocados) - len(avisos), url_panel=s.ajustes.url_panel
    )
    datos = {
        "asunto": asunto,
        "cuerpo_html": cuerpo,
        "informe_html": html,
        "informe_nombre": f"observatorio-{e.id}.html",
        "modo": e.modo,
        "avisos": len(avisos),
        "url_panel": s.ajustes.url_panel,
    }
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(s.ajustes.webhook_avisos, json=datos)
            r.raise_for_status()
    except httpx.HTTPError as ex:
        # Sin la URL: lleva una firma secreta.
        e.errores.append(f"No se pudo enviar el aviso ({type(ex).__name__})")
        e.estado = "con_errores"
        log.error("No se pudo enviar el aviso (%s)", type(ex).__name__)

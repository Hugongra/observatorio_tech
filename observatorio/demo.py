"""Demostración sin credenciales ni red: recorre el flujo real con productos, webs y respuestas ficticias."""

import json
import re
from datetime import date, timedelta
from importlib.resources import files
from typing import Any

import httpx
import yaml

from .ajustes import Ajustes
from .almacen import abrir
from .flujo import Servicios, lanzar
from .jev import Jev
from .llm import Extraccion, Recomendacion, ResultadoBusqueda
from .modelos import Aplicacion, Ejecucion, Pagina, Tipo, ahora


def _con_fechas(texto: str) -> str:
    """{hoy+90} -> fecha real, para que la demostración no caduque."""
    return re.sub(r"\{hoy([+-]\d+)\}", lambda m: (date.today() + timedelta(days=int(m[1]))).isoformat(), texto)


class LLMDemo:
    tokens_entrada, tokens_salida, busquedas = 0, 0, 0

    def __init__(self, paginas: list[dict[str, Any]], redacciones: dict[str, dict[str, str]]):
        self._p, self._r = paginas, redacciones

    async def buscar(self, consulta: str, limite: int, dominios: list[str] | None = None) -> list[ResultadoBusqueda]:
        return [
            ResultadoBusqueda(url=p["url"], titulo=p["titulo"], resumen=p["resumen"], fecha_publicacion=p["fecha"])
            for p in self._p
            if p["producto"] in consulta and bool(dominios) == bool(p.get("oficial_de"))
        ]

    async def extraer(self, producto: str, titulo: str, texto: str) -> Extraccion:
        return Extraccion(**next(p for p in self._p if p["texto"] == texto)["extraccion"])

    async def redactar(self, contexto: str) -> Recomendacion:
        propias = (p["redaccion"] for p in self._p if p["extraccion"]["que_ha_pasado"] in contexto)
        fijas = (r for producto, r in self._r.items() if producto in contexto)
        return Recomendacion(**next(propias, None) or next(fijas))


class LectorDemo:
    def __init__(self, paginas: list[dict[str, Any]]):
        self._p = {p["url"]: p for p in paginas}

    async def leer(self, url: str) -> Pagina:
        p = self._p[url]
        return Pagina(url=url, titulo=p["titulo"], texto=p["texto"])


def jev_demo(paginas: list[dict[str, Any]]) -> httpx.MockTransport:
    """Responde con el formato de la API real, así que ejercita también el cliente."""

    def responder(peticion: httpx.Request) -> httpx.Response:
        cuerpo = json.loads(peticion.content)
        estado = cuerpo["state"]
        titulo = estado.get("page_title") or estado.get("title")
        juicio = next((p["jev"] for p in paginas if p["titulo"] == titulo), {})
        salida: dict[str, Any] = {}
        for id, q in cuerpo["questions"].items():
            if q["type"] == "noul":
                por_defecto = 0.02 if id.startswith("o") else 0.96
                if id == "manipulacion":
                    por_defecto = 0.01
                salida[id] = {"type": "noul", "noul": juicio.get(id, por_defecto)}
            elif q["type"] == "score":
                salida[id] = {"type": "score", "score": juicio.get(id, 1.0), "confidence": 0.8}
            else:
                clave = "tipo" if id.startswith("tipo") else id
                elegido = juicio.get(clave, "no_indicado" if clave == "madurez" else Tipo.NINGUNO.value)
                resto = 0.1 / (len(q["criteria"]) - 1)
                prob = {k: 0.9 if k == elegido else resto for k in q["criteria"]}
                salida[id] = {"type": "choice", "choice": elegido, "confidence": 0.9, "probabilities": prob}
        return httpx.Response(200, json={"model": "demo", "answers": salida, "usage": {"input_tokens": 0}})

    return httpx.MockTransport(responder)


async def correr(a: Ajustes) -> Ejecucion:
    if a.cosmos_endpoint:
        raise RuntimeError("La demostración solo funciona con almacenamiento local")
    datos = yaml.safe_load(_con_fechas(files("observatorio").joinpath("demo_datos.yaml").read_text("utf-8")))
    almacen, archivos = abrir(a)
    app = Aplicacion(**datos["aplicacion"])
    app.estado, app.aprobado_por, app.aprobado_en = "aprobado", "demo", ahora()
    almacen.guardar_aplicacion(app)

    def api_publica(peticion: httpx.Request) -> httpx.Response:
        if peticion.url.host == "endoflife.date":
            producto = peticion.url.path.rsplit("/", 1)[-1]
            return httpx.Response(200, json={"result": {"releases": datos["endoflife"][producto]}})
        return httpx.Response(200, json={"vulns": datos["osv"]})

    jev = Jev("demo", "https://jev.example", "demo", jev_demo(datos["paginas"]))
    s = Servicios(
        a.model_copy(update={"webhook_avisos": ""}),
        almacen,
        archivos,
        httpx.AsyncClient(transport=httpx.MockTransport(api_publica)),
        LectorDemo(datos["paginas"]),
        LLMDemo(datos["paginas"], datos["redacciones"]),
        jev,  # type: ignore[arg-type]
    )
    return await lanzar(s, "completo", "demostración")

"""API del panel. En Azure va detrás de Static Web Apps, que autentica con Entra ID."""

import asyncio
import base64
import json
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import PurePath
from typing import Annotated, Any

import httpx
from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .ajustes import Ajustes, Parametros, ajustes
from .almacen import abrir
from .flujo import EnCurso, consulta_busqueda, lanzar
from .guardian import EnvioBloqueado, Guardian
from .ingesta import MAX_DOCUMENTO, DocumentoNoValido, extraer, incorporar, texto_de
from .llm import ErrorLLM
from .modelos import (
    Aplicacion,
    Cambio,
    Documento,
    Ejecucion,
    Estado,
    Hallazgo,
    Modo,
    Tecnologia,
    ahora,
    huella,
    slug,
)
from .servicios import crear_llm, servicios

log = logging.getLogger("observatorio")
CSP = (
    "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; "
    "base-uri 'none'; form-action 'self'"
)


class Usuario(BaseModel):
    nombre: str
    editor: bool


class NuevaAplicacion(BaseModel):
    nombre: str = Field(min_length=1, max_length=120)
    descripcion: str = Field("", max_length=2000)


class EdicionAplicacion(NuevaAplicacion):
    terminos_confidenciales: list[str] = Field(default_factory=list, max_length=200)
    tecnologias: list[Tecnologia] = Field(default_factory=list, max_length=500)


class Valoracion(BaseModel):
    estado: Estado
    comentario: str = Field("", max_length=2000)


class Peticion(BaseModel):
    modo: Modo


def crear_app(a: Ajustes | None = None) -> FastAPI:
    conf = a or ajustes()
    almacen, archivos = abrir(conf)
    tareas: set[asyncio.Task[Any]] = set()

    @asynccontextmanager
    async def vida(_: FastAPI):
        yield
        for t in tareas:
            t.cancel()

    app = FastAPI(
        title="Observatorio tecnológico",
        version=__version__,
        lifespan=vida,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if conf.auth == "ninguna" else None,
    )

    @app.middleware("http")
    async def cabeceras(peticion: Request, siguiente):
        # Las escrituras exigen una cabecera que un formulario de otra web no puede poner (CSRF).
        escribe = peticion.method not in ("GET", "HEAD", "OPTIONS")
        if escribe and peticion.headers.get("x-observatorio") != "1":
            return JSONResponse({"detail": "Falta la cabecera X-Observatorio"}, 403)
        r = await siguiente(peticion)
        r.headers.setdefault("Content-Security-Policy", CSP)
        r.headers["X-Content-Type-Options"] = "nosniff"
        r.headers["Referrer-Policy"] = "no-referrer"
        return r

    def usuario(x_ms_client_principal: Annotated[str | None, Header()] = None) -> Usuario:
        if conf.auth == "ninguna":
            return Usuario(nombre="local", editor=True)
        try:
            datos = json.loads(base64.b64decode(x_ms_client_principal or ""))
            roles, nombre = set(datos["userRoles"]), str(datos["userDetails"])
        except (ValueError, KeyError, TypeError) as e:
            raise HTTPException(401, "Hay que iniciar sesión") from e
        if not roles & {"lector", "editor"}:
            raise HTTPException(403, "Tu usuario no tiene invitación al panel")
        return Usuario(nombre=nombre, editor="editor" in roles)

    def editor(u: Annotated[Usuario, Depends(usuario)]) -> Usuario:
        if not u.editor:
            raise HTTPException(403, "Hace falta el rol de editor")
        return u

    Lee, Edita = Annotated[Usuario, Depends(usuario)], Annotated[Usuario, Depends(editor)]

    def buscar_app(id: str) -> Aplicacion:
        encontrada = almacen.aplicacion(id)
        if not encontrada:
            raise HTTPException(404, "No existe esa arquitectura")
        return encontrada

    @app.get("/api/salud")
    def salud() -> dict[str, str]:
        return {"estado": "ok", "version": __version__}

    @app.get("/api/yo")
    def yo(u: Lee) -> dict[str, Any]:
        puede = conf.auth == "ninguna" or bool(conf.job_diario_id and conf.job_completo_id)
        return {
            **u.model_dump(),
            "entorno": conf.entorno,
            "puede_ejecutar": puede,
            "llm": bool(conf.azure_openai_endpoint),
            "jev": bool(conf.typesafe_api_key) or conf.auth == "swa",  # En Azure solo tiene la clave el job
        }

    # ---------- Arquitecturas ----------

    @app.get("/api/aplicaciones")
    def listar_aplicaciones(_: Lee) -> list[Aplicacion]:
        return almacen.aplicaciones()

    @app.post("/api/aplicaciones", status_code=201)
    def crear_aplicacion(n: NuevaAplicacion, _: Edita) -> Aplicacion:
        base = slug(n.nombre)
        id = base if not almacen.aplicacion(base) else f"{base[:70]}-{uuid.uuid4().hex[:6]}"
        nueva = Aplicacion(id=id, nombre=n.nombre, descripcion=n.descripcion)
        almacen.guardar_aplicacion(nueva)
        return nueva

    @app.put("/api/aplicaciones/{id}")
    def editar_aplicacion(id: str, x: EdicionAplicacion, _: Edita) -> Aplicacion:
        actual = buscar_app(id)
        try:
            nueva = Aplicacion(**(actual.model_dump() | x.model_dump()))
        except ValueError as e:
            raise HTTPException(422, "Hay componentes con el mismo id") from e
        if (
            x.model_dump()
            != EdicionAplicacion(**actual.model_dump(include=set(EdicionAplicacion.model_fields))).model_dump()
        ):
            nueva.estado, nueva.aprobado_por, nueva.aprobado_en = "borrador", "", None
        almacen.guardar_aplicacion(nueva)
        return nueva

    @app.delete("/api/aplicaciones/{id}", status_code=204)
    def borrar_aplicacion(id: str, _: Edita) -> None:
        buscar_app(id)
        almacen.motor.borrar("aplicacion", id)

    @app.post("/api/aplicaciones/{id}/aprobar")
    def aprobar(id: str, u: Edita) -> Aplicacion:
        """Aprobar autoriza a que los campos públicos salgan a Internet. Antes pasan por el guardián."""
        actual = buscar_app(id)
        if not actual.tecnologias:
            raise HTTPException(409, "El inventario está vacío")
        problemas = revisar_salida(actual, almacen.aplicaciones(), almacen.parametros())
        if problemas:
            raise HTTPException(409, "No se puede aprobar. " + " ".join(problemas[:5]))
        actual.estado, actual.aprobado_por, actual.aprobado_en = "aprobado", u.nombre, ahora()
        almacen.guardar_aplicacion(actual)
        return actual

    @app.post("/api/aplicaciones/{id}/documentos", status_code=202)
    async def subir(id: str, fichero: UploadFile, tareas_fondo: BackgroundTasks, _: Edita) -> Aplicacion:
        actual = buscar_app(id)
        nombre = PurePath((fichero.filename or "documento").replace("\\", "/")).name[:150]
        datos = await fichero.read(MAX_DOCUMENTO + 1)
        try:
            texto = await asyncio.to_thread(texto_de, nombre, datos)
        except DocumentoNoValido as e:
            raise HTTPException(422, str(e)) from e
        doc = Documento(id=huella(id, nombre, ahora().isoformat()), nombre=nombre)
        archivos.guardar(
            f"documentos/{id}/{doc.id}{PurePath(nombre).suffix.lower()}", datos, "application/octet-stream"
        )
        actual.documentos.append(doc)
        almacen.guardar_aplicacion(actual)
        tareas_fondo.add_task(procesar, id, doc.id, nombre, texto)
        return actual

    async def procesar(id: str, doc_id: str, nombre: str, texto: str) -> None:
        llm = crear_llm(conf)
        try:
            nuevas = await extraer(llm, nombre, texto)
            estado, detalle = "extraido", ""
        except (DocumentoNoValido, ErrorLLM) as e:
            nuevas, estado, detalle = [], "error", str(e)
        except Exception:
            log.exception("Fallo al extraer un documento")
            nuevas, estado, detalle = [], "error", "Error inesperado al extraer el inventario"
        finally:
            if llm:
                await llm.cerrar()
        # Se relee: puede haberse editado mientras tanto.
        actual = almacen.aplicacion(id)
        if not actual:
            return
        n = incorporar(actual, nuevas)
        for d in actual.documentos:
            if d.id == doc_id:
                d.estado, d.detalle = estado, detalle or f"{n} componentes añadidos"  # type: ignore[assignment]
        almacen.guardar_aplicacion(actual)

    # ---------- Hallazgos ----------

    @app.get("/api/hallazgos")
    def listar_hallazgos(_: Lee) -> list[Hallazgo]:
        return almacen.hallazgos()

    @app.post("/api/hallazgos/{id}/valoracion")
    def valorar(id: str, v: Valoracion, u: Edita) -> Hallazgo:
        h = almacen.hallazgo(id)
        if not h:
            raise HTTPException(404, "No existe ese hallazgo")
        if v.estado != h.estado:
            h.historial.append(Cambio(campo="estado", antes=h.estado, despues=v.estado))
        h.estado, h.comentario = v.estado, v.comentario
        almacen.guardar_hallazgo(h)
        log.info(json.dumps({"evento": "valoracion", "hallazgo": h.id, "estado": v.estado, "usuario": u.nombre}))
        return h

    # ---------- Ejecuciones ----------

    @app.get("/api/ejecuciones")
    def listar_ejecuciones(_: Lee) -> list[Ejecucion]:
        return almacen.ejecuciones()[:60]

    @app.post("/api/ejecuciones", status_code=202)
    async def ejecutar(x: Peticion, u: Edita) -> dict[str, str]:
        if conf.auth == "swa":
            job = conf.job_diario_id if x.modo == "diario" else conf.job_completo_id
            if not job:
                raise HTTPException(409, "La ejecución bajo demanda no está configurada en este entorno")
            await iniciar_job(job)
            return {"estado": "lanzada"}
        if x.modo == "completo" and not (conf.azure_openai_endpoint and conf.typesafe_api_key):
            raise HTTPException(409, "El modo completo necesita AZURE_OPENAI_ENDPOINT y TYPESAFE_API_KEY en .env")

        async def en_local() -> None:
            try:
                async with servicios(conf) as s:
                    await lanzar(s, x.modo, u.nombre)
            except EnCurso:
                log.warning("Ya había una ejecución en marcha")
            except Exception:
                log.exception("La ejecución ha fallado")

        if not almacen.bloquear("comprobacion"):
            raise HTTPException(409, "Ya hay una ejecución en marcha")
        almacen.desbloquear()
        t = asyncio.create_task(en_local())
        tareas.add(t)
        t.add_done_callback(tareas.discard)
        return {"estado": "lanzada"}

    @app.get("/api/informes/{id}", response_class=HTMLResponse)
    def informe(id: str, _: Lee) -> HTMLResponse:
        if not any(e.id == id for e in almacen.ejecuciones()):
            raise HTTPException(404, "No existe ese informe")
        datos = archivos.leer(f"informes/{id}.html")
        if datos is None:
            raise HTTPException(404, "Esa ejecución no generó informe")
        return HTMLResponse(datos, headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})

    # ---------- Parámetros ----------

    @app.get("/api/parametros")
    def leer_parametros(_: Lee) -> Parametros:
        return almacen.parametros()

    @app.put("/api/parametros")
    def guardar_parametros(p: Parametros, u: Edita) -> Parametros:
        almacen.guardar_parametros(p, u.nombre)
        return p

    if conf.auth == "ninguna" and conf.dir_panel.is_dir():
        app.mount("/", StaticFiles(directory=conf.dir_panel, html=True), name="panel")
    return app


def revisar_salida(app: Aplicacion, todas: list[Aplicacion], p: Parametros) -> list[str]:
    guardian = Guardian([app, *(x for x in todas if x.id != app.id)], p)
    problemas = []
    for t in app.tecnologias:
        if not t.vigilar:
            continue
        publico = {
            "nombre": t.nombre_publico,
            "fabricante": t.fabricante,
            "funcion": t.funcion_publica,
            "categoria": t.categoria,
            "consulta": consulta_busqueda(t, p),
            "fuentes": [*t.feeds, *t.paginas],
            "dominios": t.dominios_oficiales,
        }
        try:
            guardian.comprobar(publico, "Internet")
        except EnvioBloqueado as e:
            problemas.append(f"«{t.nombre_publico}»: {str(e).split(': ')[1]} en los campos públicos.")
    return problemas


async def iniciar_job(id: str) -> None:
    from azure.identity.aio import DefaultAzureCredential

    async with DefaultAzureCredential() as credencial, httpx.AsyncClient(timeout=30) as c:
        ficha = await credencial.get_token("https://management.azure.com/.default")
        r = await c.post(
            f"https://management.azure.com{id}/start?api-version=2024-03-01",
            headers={"Authorization": f"Bearer {ficha.token}"},
        )
    if r.status_code >= 400:
        log.error("Azure rechazó iniciar el job: %s", r.status_code)
        raise HTTPException(502, "Azure no ha podido iniciar la ejecución")

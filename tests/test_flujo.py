"""El flujo completo con servicios simulados."""

import json
from datetime import date, timedelta

import httpx
import pytest

from observatorio import demo, flujo
from observatorio.almacen import abrir
from observatorio.flujo import EnCurso, Servicios, depurar, lanzar
from observatorio.jev import ErrorJev, Jev, noul, pasajes
from observatorio.llm import LLM, Cita, Extraccion, Resultados


async def test_demo_y_ejecucion_incremental(conf):
    e = await demo.correr(conf)
    almacen, archivos = abrir(conf)
    veredictos = {h.nombre_publico: (h.decision.veredicto.value, h.confianza) for h in almacen.hallazgos()}
    assert veredictos == {
        "Taray Runtime": ("obsoleto", "confirmado"),
        "Lumbre Search": ("cambio_necesario", "confirmado"),
        "hoja-pdf": ("cambio_necesario", "confirmado"),
        "Correo MQ": ("conviene_evaluar", "confirmado"),
        "Vega Mini": ("conviene_evaluar", "probable"),
    }
    assert e.errores == [] and e.metricas.descartados == 1
    assert "Lumbre Search retira" in archivos.leer(e.informe).decode()
    otra = await demo.correr(conf)
    assert (otra.nuevos, otra.actualizados, otra.metricas.paginas_leidas) == ([], [], 0)


def preparar(conf, monkeypatch) -> dict:
    """Ejecuta la demo guardando los servicios para poder manipularlos."""
    guardado = {}

    async def capturar(s, modo, por):
        guardado["s"] = s
        return await lanzar(s, modo, por)

    monkeypatch.setattr(demo, "lanzar", capturar)
    return guardado


async def test_nada_interno_sale(conf, monkeypatch):
    """Se registra todo lo que sale hacia Jev, el buscador y las API públicas."""
    enviado: list[str] = []
    original = demo.jev_demo

    def espiar(paginas):
        t = original(paginas)

        def ver(p: httpx.Request):
            enviado.append(p.content.decode())
            return t.handler(p)

        return httpx.MockTransport(ver)

    buscar = demo.LLMDemo.buscar

    async def buscar_espia(self, consulta, *a):
        enviado.append(consulta)
        return await buscar(self, consulta, *a)

    monkeypatch.setattr(demo, "jev_demo", espiar)
    monkeypatch.setattr(demo.LLMDemo, "buscar", buscar_espia)
    await demo.correr(conf)
    todo = json.loads(json.dumps("\n".join(enviado))).lower()
    assert len(enviado) > 10
    for interno in (
        "portal de contrat",
        "alcarav",
        "generador de contratos",
        "cola de firmas",
        "gestores",
        "4.2",
        "2.3.1",
    ):
        assert interno not in todo


async def test_termino_confidencial_bloquea_el_envio(conf):
    almacen, _ = abrir(conf)
    p = almacen.parametros()
    p.terminos_confidenciales = ["legal clauses"]
    almacen.guardar_parametros(p, "x")
    e = await demo.correr(conf)
    assert e.estado == "con_errores" and e.metricas.envios_bloqueados >= 1
    assert "Vega Mini" not in {h.nombre_publico for h in almacen.hallazgos()}


async def test_si_jev_cae_no_se_pierde_nada(conf, monkeypatch):
    original = demo.jev_demo
    monkeypatch.setattr(demo, "jev_demo", lambda p: httpx.MockTransport(lambda _: httpx.Response(401)))
    e = await demo.correr(conf)
    assert e.estado == "con_errores" and len(e.nuevos) == 2  # Lo estructurado no depende de Jev.
    assert abrir(conf)[0].motor.listar("url") == []
    monkeypatch.setattr(demo, "jev_demo", original)
    assert len((await demo.correr(conf)).nuevos) == 3


async def test_actualizar_la_version_cierra_el_hallazgo(conf, monkeypatch):
    g = preparar(conf, monkeypatch)
    await demo.correr(conf)
    s: Servicios = g["s"]
    app = s.almacen.aplicaciones()[0]
    for t in app.tecnologias:
        t.version = {"runtime": "20", "plantillas": "2.3.4"}.get(t.id, t.version)
    s.almacen.guardar_aplicacion(app)
    await lanzar(s, "diario")
    estados = {h.nombre_publico: h.estado for h in s.almacen.hallazgos()}
    assert estados["Taray Runtime"] == estados["hoja-pdf"] == "resuelto"
    assert estados["Lumbre Search"] == "nuevo"
    # Si alguien vuelve atrás, el aviso reaparece.
    app.tecnologias[1].version = "18"
    s.almacen.guardar_aplicacion(app)
    e = await lanzar(s, "diario")
    assert len(e.actualizados) == 1
    assert {h.nombre_publico: h.estado for h in s.almacen.hallazgos()}["Taray Runtime"] == "nuevo"


async def test_el_plazo_avanza_aunque_la_pagina_no_cambie(conf, monkeypatch):
    g = preparar(conf, monkeypatch)
    await demo.correr(conf)
    s = g["s"]
    h = next(h for h in s.almacen.hallazgos() if h.nombre_publico == "Lumbre Search")
    h.fecha_efecto, h.estado = date.today() - timedelta(days=1), "aceptado"
    s.almacen.guardar_hallazgo(h)
    e = await lanzar(s, "diario")
    assert e.actualizados == [h.id]
    assert s.almacen.hallazgo(h.id).decision.veredicto == "obsoleto"


async def test_no_hay_dos_ejecuciones_a_la_vez(conf, monkeypatch):
    g = preparar(conf, monkeypatch)
    await demo.correr(conf)
    assert g["s"].almacen.bloquear("otra")
    with pytest.raises(EnCurso):
        await lanzar(g["s"], "diario")


async def test_un_fallo_libera_el_cerrojo(conf, monkeypatch):
    g = preparar(conf, monkeypatch)
    await demo.correr(conf)
    monkeypatch.setattr(flujo.Flujo, "ejecutar", lambda self: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        await lanzar(g["s"], "diario")
    assert g["s"].almacen.ejecuciones()[0].estado == "fallida"
    assert g["s"].almacen.bloquear("otra")


def test_depurar_quita_lo_que_no_esta_en_la_pagina():
    x = Extraccion(
        titulo="t",
        que_ha_pasado="q",
        version_nueva="9.9",
        versiones_afectadas="<7.7",
        fecha_publicacion=None,
        fecha_efecto="2027-03-01",
        cita_fecha_efecto="retired on March 1, 2027",
        citas=[
            Cita(afirmacion="a", cita="Support for v4 “ends”  this\nyear, forever."),
            Cita(afirmacion="b", cita="You must pay one million euros now."),
        ],
    )
    citas = depurar(x, 'Intro. Support for v4 "ends" this year, forever. It is retired on March 1, 2027.')
    assert [a for a, _ in citas] == ["a"]
    assert (x.fecha_efecto, x.version_nueva, x.versiones_afectadas) == ("2027-03-01", None, None)
    x.cita_fecha_efecto = "retired on March 1, 2028"
    depurar(x, "It is retired on March 1, 2027.")
    assert x.fecha_efecto is None


async def test_cliente_jev_reintenta_y_valida():
    estados = [429, 529, 200]
    vistos = []

    def responder(p: httpx.Request):
        vistos.append(p)
        ok = {"model": "m", "answers": {"x": {"type": "noul", "noul": 0.9}}, "usage": {"input_tokens": 7}}
        return httpx.Response(estados.pop(0), json=ok)

    j = Jev("clave", "https://api.typesafe.ai", "jev-1.14.0", httpx.MockTransport(responder), espera=0)
    r = await j.preguntar("s", {"x": noul("a", "b", "c")})
    assert r["x"]["noul"] == 0.9 and j.tokens == 7 and len(vistos) == 3
    p = vistos[0]
    assert str(p.url) == "https://api.typesafe.ai/v1/systemone" and p.headers["authorization"] == "Bearer clave"
    assert json.loads(p.content) == {
        "model": "jev-1.14.0",
        "state": "s",
        "questions": {"x": {"type": "noul", "instructions": "a", "criteria": {"true": "b", "false": "c"}}},
    }
    estados[:] = [200]
    with pytest.raises(ErrorJev):
        await j.preguntar("s", {"otra": noul("a", "b", "c")})


def test_pasajes_prioriza_lo_relevante():
    texto = "\n".join(
        ["Relleno sin interés sobre otros temas diversos." * 5] * 80 + ["Lumbre will retire v4 soon, migrate now."]
    )
    assert "retire v4" in pasajes(texto, ["Lumbre"], 2000)
    assert len(pasajes(texto, ["Lumbre"], 2000)) < 2200


async def test_se_descartan_url_inventadas(conf):
    from types import SimpleNamespace as N

    fuente = N(
        type="web_search_call", action=N(type="search", sources=[N(url="https://www.a.example/x/?utm_source=b")])
    )
    filas = [
        dict(url=u, titulo="t", resumen="r", fecha_publicacion=None)
        for u in ("https://a.example/x", "https://falsa.example/")
    ]

    class Falso:
        class responses:  # noqa: N801
            @staticmethod
            async def parse(**k):
                assert k["store"] is False and k["max_tool_calls"] == 3
                return N(usage=None, output_parsed=Resultados(resultados=filas), output=[fuente])

    llm = LLM(conf, Falso())
    assert [r.url for r in await llm.buscar("q", 3)] == ["https://a.example/x"]
    assert llm.busquedas == 1


async def test_llm_con_el_sdk_real(conf):
    """El SDK genera el esquema estricto y lee la respuesta de la API de Responses."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    recibido = []
    datos = {"resultados": [{"url": "https://a.example/x", "titulo": "t", "resumen": "r", "fecha_publicacion": None}]}

    class Api(BaseHTTPRequestHandler):
        def do_POST(self):
            recibido.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            texto = {"type": "output_text", "text": json.dumps(datos), "annotations": []}
            cuerpo = {
                "id": "r",
                "object": "response",
                "created_at": 0,
                "model": "m",
                "status": "completed",
                "parallel_tool_calls": False,
                "tool_choice": "auto",
                "tools": [],
                "usage": {
                    "input_tokens": 5,
                    "output_tokens": 3,
                    "total_tokens": 8,
                    "input_tokens_details": {"cached_tokens": 0},
                    "output_tokens_details": {"reasoning_tokens": 0},
                },
                "output": [
                    {
                        "id": "w",
                        "type": "web_search_call",
                        "status": "completed",
                        "action": {
                            "type": "search",
                            "query": "q",
                            "sources": [{"type": "url", "url": "https://a.example/x"}],
                        },
                    },
                    {"id": "m", "type": "message", "role": "assistant", "status": "completed", "content": [texto]},
                ],
            }
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(cuerpo).encode())

        def log_message(self, *_):
            pass

    s = ThreadingHTTPServer(("127.0.0.1", 0), Api)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{s.server_port}"
    llm = LLM(conf.model_copy(update={"azure_openai_endpoint": url, "azure_openai_api_key": "x"}))
    try:
        r = await llm.buscar("q", 4, ["a.example"])
    finally:
        await llm.cerrar()
        s.shutdown()
    assert [x.url for x in r] == ["https://a.example/x"]
    assert (llm.tokens_entrada, llm.tokens_salida, llm.busquedas) == (5, 3, 1)
    ruta, cuerpo = recibido[0]
    assert ruta == "/openai/v1/responses" and cuerpo["text"]["format"]["strict"] is True
    assert cuerpo["tools"] == [{"type": "web_search", "filters": {"allowed_domains": ["a.example"]}}]
    assert cuerpo["include"] == ["web_search_call.action.sources"]


def test_todos_los_esquemas_son_estrictos():
    from openai.lib._pydantic import to_strict_json_schema

    from observatorio.llm import Inventario, Recomendacion

    def revisar(e):
        if isinstance(e, dict):
            if e.get("type") == "object":
                assert set(e["required"]) == set(e["properties"]) and e["additionalProperties"] is False
            for v in e.values():
                revisar(v)
        elif isinstance(e, list):
            for v in e:
                revisar(v)

    for m in (Resultados, Extraccion, Recomendacion, Inventario):
        revisar(to_strict_json_schema(m))

"""Protección SSRF, lector con Chromium real y fuentes públicas."""

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from conftest import tec

from observatorio.fuentes import estructuradas as est
from observatorio.lector import Lector
from observatorio.red import Filtro, URLNoPermitida, cliente, normalizar_url

PARRAFO = "Lumbre Search index format v4 is retired next spring and every customer must rebuild indexes. " * 5


class Web(BaseHTTPRequestHandler):
    visitas: list[str] = []

    def do_GET(self):
        Web.visitas.append(self.path)
        rutas = {
            "/robots.txt": (200, "User-agent: *\nDisallow: /privado", {}),
            "/js": (
                200,
                "<html><title>Aviso</title><body><main id=m></main><script>document.getElementById('m')"
                f".innerHTML='<article><h1>Aviso</h1><p>{PARRAFO}</p></article>'</script></body></html>",
                {},
            ),
            "/salta": (302, "", {"Location": "http://169.254.169.254/metadata"}),
            "/marco": (
                200,
                f"<html><body><article><p>{PARRAFO}</p></article><script>fetch('http://127.0.0.1:9/robo')"
                ".catch(()=>document.title='bloqueado')</script></body></html>",
                {},
            ),
        }
        codigo, cuerpo, cab = rutas.get(self.path, (404, "no", {}))
        self.send_response(codigo)
        self.send_header("Content-Type", "text/plain" if self.path == "/robots.txt" else "text/html")
        for k, v in cab.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(cuerpo.encode())

    def log_message(self, *_):
        pass


@pytest.fixture
def web():
    s = ThreadingHTTPServer(("127.0.0.1", 0), Web)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{s.server_port}"
    s.shutdown()


async def test_lector_con_navegador_real(web):
    filtro = Filtro(web)
    async with cliente(filtro) as http, Lector(filtro, http, pausa=0) as lector:
        p = await lector.leer(f"http://{web}/js")
        assert p.ok and "every customer must rebuild" in p.texto and p.titulo == "Aviso"
        assert (await lector.leer(f"http://{web}/privado/x")).motivo.startswith("robots")
        assert "404" in (await lector.leer(f"http://{web}/nada")).motivo
        assert not (await lector.leer(f"http://{web}/salta")).ok
        assert (await lector.leer(f"http://{web}/marco")).titulo == "bloqueado"


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost/",
        "http://169.254.169.254/metadata",
        "http://10.0.0.1/",
        "http://[::1]/",
        "file:///etc/passwd",
        "http://8.8.8.8:8080/",
        "http://a:b@8.8.8.8/",
        "http://0x7f000001/",
        "http://100.64.0.1/",
    ],
)
async def test_ssrf(url):
    with pytest.raises(URLNoPermitida):
        await Filtro().comprobar(url)


async def test_dominios_bloqueados_y_publicos():
    await Filtro().comprobar("https://8.8.8.8/")
    with pytest.raises(URLNoPermitida):
        await Filtro(bloqueados=["mala.example"]).comprobar("https://www.mala.example/")


def test_normalizar_url():
    assert normalizar_url("HTTPS://A.example/x/?utm_source=1&id=2#z") == "https://a.example/x?id=2"


def publica(datos):
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda p: httpx.Response(200, json=datos)))


async def test_osv_compara_en_local_y_no_envia_la_version():
    enviados = []

    def responder(p):
        enviados.append(p.content.decode())

        def v(id, grave, *ev, **x):
            return {
                "id": id,
                "database_specific": {"severity": grave},
                "affected": [{"package": {"name": "p"}, "ranges": [{"type": "SEMVER", "events": list(ev)}]}],
            } | x

        return httpx.Response(
            200,
            json={
                "vulns": [
                    v("A", "HIGH", {"introduced": "0"}, {"fixed": "2.0"}),
                    v("B", "LOW", {"introduced": "1.0"}, {"fixed": "1.6"}, aliases=["CVE-1"]),
                    v("B2", "LOW", {"introduced": "1.0"}, {"fixed": "1.6"}, aliases=["CVE-1"]),
                    v("C", "HIGH", {"introduced": "3.0"}),
                    v("D", "HIGH", {"introduced": "0"}, withdrawn="2026-01-01"),
                ]
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(responder))
    t = tec(version="1.5.0", osv={"ecosistema": "npm", "paquete": "p"})
    r = await est.vulnerabilidades(http, t)
    assert (r.ids, r.graves, r.destino) == (["A", "CVE-1"], ["A"], "2.0")
    assert "1.5" not in "".join(enviados)


async def test_endoflife_y_github():
    r = {"result": {"releases": [{"name": "4", "isEol": False, "eolFrom": None, "isMaintained": True}]}}
    assert await est.fin_soporte(publica(r), tec(endoflife="x")) is None
    from datetime import date

    hoy = date.today().isoformat() + "T00:00:00Z"
    datos = [
        {"tag_name": v, "body": b, "published_at": hoy, "html_url": "https://github.com/a/b/" + v}
        for v, b in (("v5.0.0", ""), ("v4.3.0", "Fixes"), ("v4.4.0", "BREAKING change"), ("v4.0.0", "security"))
    ]
    c = await est.lanzamientos(publica(datos), tec(github="a/b"), 30)
    assert [x.titulo.split()[-1] for x in c] == ["v5.0.0", "v4.4.0"]


async def test_limite_de_tamano():
    from observatorio.red import MAX_BYTES, descargar

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda p: httpx.Response(200, content=b"x" * (MAX_BYTES + 1)))
    )
    with pytest.raises(URLNoPermitida):
        await asyncio.wait_for(descargar(http, "https://a.example"), 10)

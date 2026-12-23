"""Panel: permisos, CSRF, aprobación e ingesta."""

import base64
import json
import re
from pathlib import Path

import pytest
import yaml
from conftest import aplicacion, tec
from fastapi.testclient import TestClient

from observatorio.ajustes import Parametros
from observatorio.api import crear_app, revisar_salida
from observatorio.ingesta import DocumentoNoValido, de_manifiesto, texto_de
from observatorio.modelos import Aplicacion

X = {"X-Observatorio": "1"}
RAIZ = Path(__file__).parent.parent


def principal(*roles):
    d = {"userDetails": "ana@example.com", "userRoles": ["anonymous", "authenticated", *roles]}
    return X | {"x-ms-client-principal": base64.b64encode(json.dumps(d).encode()).decode()}


def test_permisos(conf):
    c = TestClient(crear_app(conf.model_copy(update={"auth": "swa"})))
    n = {"nombre": "Alfa"}
    assert c.get("/api/salud").status_code == 200
    assert c.get("/api/aplicaciones").status_code == 401
    assert c.get("/api/aplicaciones", headers={"x-ms-client-principal": "%%%"}).status_code == 401
    assert c.get("/api/aplicaciones", headers=principal()).status_code == 403
    assert c.get("/api/aplicaciones", headers=principal("lector")).status_code == 200
    assert c.post("/api/aplicaciones", json=n, headers=principal("lector")).status_code == 403
    assert c.post("/api/aplicaciones", json=n, headers=principal("editor")).status_code == 201
    assert c.post("/api/ejecuciones", json={"modo": "diario"}, headers=principal("editor")).status_code == 409


def test_aprobar_pasa_por_el_guardian(conf):
    c = TestClient(crear_app(conf))
    assert c.post("/api/aplicaciones", json={"nombre": "Zeta"}).status_code == 403  # Falta la cabecera.
    id = c.post("/api/aplicaciones", json={"nombre": "Proyecto Zeta"}, headers=X).json()["id"]
    assert c.post(f"/api/aplicaciones/{id}/aprobar", headers=X).status_code == 409
    t = tec(funcion_publica="Search for Banco Ficticio").model_dump()
    cuerpo = {"nombre": "Proyecto Zeta", "terminos_confidenciales": ["Banco Ficticio"], "tecnologias": [t]}
    c.put(f"/api/aplicaciones/{id}", json=cuerpo, headers=X)
    r = c.post(f"/api/aplicaciones/{id}/aprobar", headers=X)
    assert r.status_code == 409 and "Lumbre Search" in r.json()["detail"]
    t["funcion_publica"] = "Search engine"
    c.put(f"/api/aplicaciones/{id}", json=cuerpo, headers=X)
    assert c.post(f"/api/aplicaciones/{id}/aprobar", headers=X).json()["estado"] == "aprobado"
    # Guardar sin cambios conserva la aprobación; cambiar algo la retira.
    assert c.put(f"/api/aplicaciones/{id}", json=cuerpo, headers=X).json()["estado"] == "aprobado"
    t["version"] = "5"
    assert c.put(f"/api/aplicaciones/{id}", json=cuerpo, headers=X).json()["estado"] == "borrador"


def test_subir_documento(conf):
    c = TestClient(crear_app(conf))
    c.post("/api/aplicaciones", json={"nombre": "Alfa"}, headers=X)
    f = {"fichero": ("../../requirements.txt", b"fastapi==0.115.0\nhttpx[http2]==0.28.1\n# nota\nuvicorn>=1\n")}
    assert c.post("/api/aplicaciones/alfa/documentos", files=f, headers=X).status_code == 202
    a = c.get("/api/aplicaciones").json()[0]
    assert [(t["nombre_publico"], t["version"]) for t in a["tecnologias"]] == [
        ("fastapi", "0.115.0"),
        ("httpx", "0.28.1"),
    ]
    assert a["documentos"][0]["estado"] == "extraido" and a["estado"] == "borrador"
    f = {"fichero": ("x.md", b"Usamos Lumbre Search 4.2 en el portal interno")}
    c.post("/api/aplicaciones/alfa/documentos", files=f, headers=X)
    assert c.get("/api/aplicaciones").json()[0]["documentos"][1]["estado"] == "error"  # Sin modelo configurado.
    f = {"fichero": ("x.exe", b"MZ" * 40)}
    assert c.post("/api/aplicaciones/alfa/documentos", files=f, headers=X).status_code == 422


def test_ingesta():
    t = de_manifiesto("package.json", '{"dependencies": {"@a/b": "^1.2.3", "c": "latest"}}')
    assert [(x.nombre_publico, x.version) for x in t] == [("@a/b", "1.2.3"), ("c", None)]
    with pytest.raises(DocumentoNoValido):
        texto_de("a.pdf", b"no es un pdf")
    assert "Hola" in texto_de(
        "a.html", b"<html><body><p>Hola, esto es un documento</p><script>x()</script></body></html>"
    )


def test_la_arquitectura_de_ejemplo_se_puede_aprobar():
    a = Aplicacion(**yaml.safe_load((RAIZ / "config/arquitectura.ejemplo.yaml").read_text("utf-8")))
    assert len(a.tecnologias) == 11
    assert revisar_salida(a, [], Parametros()) == []
    assert revisar_salida(aplicacion(tec(nombre_publico="Banco Ficticio Search")), [], Parametros())


def test_playwright_coincide_con_la_imagen():
    v = re.search(r"playwright==([\d.]+)", (RAIZ / "pyproject.toml").read_text())[1]
    assert f"playwright/python:v{v}-" in (RAIZ / "Dockerfile").read_text()
    assert f"playwright=={v}" in (RAIZ / "requirements.lock").read_text()

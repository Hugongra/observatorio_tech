"""Guardián de salida: ningún dato interno viaja a buscadores, webs ni Jev.

Es la segunda barrera. La primera es de diseño: las consultas se componen en código solo con los campos
públicos y aprobados del inventario, y el modelo que busca nunca recibe la documentación interna.
"""

import ipaddress
import json
import re
import unicodedata
from typing import Any

from .ajustes import Parametros
from .modelos import Aplicacion


class EnvioBloqueado(Exception):
    """El texto contenía un dato interno y no se ha enviado."""


CORREO = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
IP = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
HOST_INTERNO = re.compile(
    r"\b[\w-]+(?:\.[\w-]+)*\.(?:local|internal|intranet|corp|lan|privatelink\.[\w.]+)\b", re.IGNORECASE
)
GUID = re.compile(r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b", re.IGNORECASE)


def normalizar(texto: str) -> str:
    plano = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return " " + re.sub(r"[^a-z0-9]+", " ", plano).strip() + " "


class Guardian:
    def __init__(self, aplicaciones: list[Aplicacion], parametros: Parametros):
        publicos = {normalizar(t.nombre_publico) for a in aplicaciones for t in a.tecnologias}
        prohibidos: set[str] = set(parametros.terminos_confidenciales)
        for a in aplicaciones:
            prohibidos |= {a.nombre, *a.terminos_confidenciales}
            for t in a.tecnologias:
                interno = normalizar(t.nombre_interno)
                # «Cosmos DB» como nombre interno de «Azure Cosmos DB» no es confidencial.
                if interno.strip() and not any(interno in p for p in publicos):
                    prohibidos.add(t.nombre_interno)
        self._prohibidos = {normalizar(p) for p in prohibidos if len(normalizar(p).strip()) >= 3}
        self.bloqueados = 0

    def comprobar(self, contenido: Any, destino: str) -> None:
        """Lanza EnvioBloqueado si `contenido` lleva algo interno.

        Se aplica a lo que aporta el inventario, no al texto de páginas que ya son públicas.
        """
        texto = contenido if isinstance(contenido, str) else json.dumps(contenido, ensure_ascii=False)
        plano = normalizar(texto)
        motivo = "un término confidencial" if any(p in plano for p in self._prohibidos) else ""
        if not motivo:
            if CORREO.search(texto):
                motivo = "un correo"
            elif GUID.search(texto):
                motivo = "un identificador"
            elif HOST_INTERNO.search(texto):
                motivo = "un host interno"
            elif any(_es_ip(ip) for ip in IP.findall(texto)):
                motivo = "una dirección IP"
        if motivo:
            self.bloqueados += 1
            # El mensaje no repite el dato: acabaría en los registros.
            raise EnvioBloqueado(f"Envío a {destino} bloqueado: contiene {motivo}")


def _es_ip(texto: str) -> bool:
    try:
        ipaddress.ip_address(texto)
        return True
    except ValueError:
        return False

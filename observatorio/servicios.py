"""Construye las dependencias a partir de los ajustes."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from .ajustes import Ajustes
from .almacen import abrir
from .flujo import Servicios
from .jev import Jev
from .lector import Lector
from .llm import LLM
from .red import Filtro, cliente


def crear_llm(a: Ajustes) -> LLM | None:
    return LLM(a) if a.azure_openai_endpoint else None


def crear_jev(a: Ajustes) -> Jev | None:
    return Jev(a.typesafe_api_key, a.typesafe_base_url, a.modelo_jev) if a.typesafe_api_key else None


@asynccontextmanager
async def servicios(a: Ajustes) -> AsyncIterator[Servicios]:
    almacen, archivos = abrir(a)
    filtro = Filtro(a.hosts_locales_permitidos, almacen.parametros().dominios_bloqueados)
    llm, jev = crear_llm(a), crear_jev(a)
    async with cliente(filtro) as http, Lector(filtro, http) as lector:
        try:
            yield Servicios(a, almacen, archivos, http, lector, llm, jev)
        finally:
            if llm:
                await llm.cerrar()
            if jev:
                await jev.cerrar()

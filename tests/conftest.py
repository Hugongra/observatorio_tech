from pathlib import Path

import pytest

from observatorio.ajustes import Ajustes
from observatorio.modelos import Aplicacion, Tecnologia


@pytest.fixture
def conf(tmp_path: Path) -> Ajustes:
    return Ajustes(_env_file=None, dir_datos=tmp_path, dir_panel=tmp_path / "no")


def tec(**x) -> Tecnologia:
    base = dict(
        id="buscador",
        nombre_interno="Buscador Hipotecas",
        nombre_publico="Lumbre Search",
        version="4.2",
        funcion="Busca expedientes del cliente",
        funcion_publica="Search engine",
        dominios_oficiales=["lumbre.example"],
    )
    return Tecnologia(**(base | x))


def aplicacion(*tecs: Tecnologia, **x) -> Aplicacion:
    base = dict(id="app", nombre="Portal Interno Zeta", terminos_confidenciales=["Banco Ficticio"], estado="aprobado")
    return Aplicacion(**(base | x), tecnologias=list(tecs) or [tec()])

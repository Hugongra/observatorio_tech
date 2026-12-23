"""Guardián, versiones y política de decisión."""

from datetime import date, timedelta

import pytest
from conftest import aplicacion, tec

from observatorio.ajustes import Parametros
from observatorio.decision import Hechos, decidir
from observatorio.guardian import EnvioBloqueado, Guardian
from observatorio.modelos import Tipo
from observatorio.versiones import afecta, ciclo, en_intervalo, salto

HOY = date(2026, 12, 23)


@pytest.mark.parametrize(
    "texto",
    [
        "novedades para BANCO  FICTICIO",
        "banco-ficticio search",
        "Buscador Hipotecas",
        "portal interno zeta",
        "ana@empresa.com",
        "host 10.2.3.4",
        "sql01.corp",
        {"a": ["Banco Ficticio"]},
    ],
)
def test_guardian_bloquea(texto):
    g = Guardian([aplicacion()], Parametros())
    with pytest.raises(EnvioBloqueado) as e:
        g.comprobar(texto, "x")
    assert "ficticio" not in str(e.value).lower()
    assert g.bloqueados == 1


def test_guardian_deja_pasar_lo_publico():
    g = Guardian([aplicacion(tec(nombre_interno="Lumbre"))], Parametros())
    g.comprobar("Lumbre Search 4.2.1.0.3 retirement notice", "x")


@pytest.mark.parametrize(
    ("version", "rango", "esperado"),
    [
        ("2.18", ">=2.0,<2.19", True),
        ("2.19", ">=2.0,<2.19", False),
        ("3.12", "<3.12.4", None),
        ("3.11", "<3.12.4", True),
        (None, "<2", None),
        ("2", None, None),
        ("2", "basura", None),
        ("v1.4.0", "<1.10", True),
        ("3.12", "<3.12.0", False),
    ],
)
def test_afecta(version, rango, esperado):
    assert afecta(version, rango) is esperado


def test_versiones():
    assert en_intervalo("1.5", "0", None, None) is True
    assert en_intervalo("1.5", "1.0", None, "1.5") is True
    assert ciclo("3.12.4", ["3", "3.12", "3.1"]) == "3.12"
    assert ciclo("9", ["3.12"]) is None
    assert (salto("1.2", "2.0"), salto("1.2", "1.3"), salto("2.0", "1.9")) == ("mayor", "menor", None)


def respuestas(tipo: Tipo, **x):
    p = {t.value: (0.93 if t is tipo else 0.01) for t in Tipo}
    n = dict(
        trata_del_producto=0.95,
        retirada=0.95,
        exige_accion=0.95,
        afecta_funcion=0.95,
        alternativa=0.05,
        manipulacion=0.01,
    ) | {k: v for k, v in x.items() if isinstance(v, float)}
    return {k: {"type": "noul", "noul": v} for k, v in n.items()} | {
        "tipo": {"type": "choice", "probabilities": p},
        "tipo_inverso": {"type": "choice", "probabilities": p},
        "madurez": {"type": "choice", "choice": x.get("madurez", "disponible")},
        "impacto": {"type": "score", "score": 2.0},
    }


@pytest.mark.parametrize(
    ("dias", "esperado"),
    [(-1, "obsoleto"), (0, "obsoleto"), (90, "cambio_necesario"), (300, "conviene_evaluar"), (900, "informativo")],
)
def test_fin_de_soporte_por_plazo(dias, esperado):
    h = Hechos(fecha_efecto=HOY + timedelta(days=dias), hoy=HOY)
    d = decidir(respuestas(Tipo.FIN_SOPORTE), h, Parametros())
    assert d.veredicto == esperado
    assert not d.revisar


@pytest.mark.parametrize(
    ("tipo", "x", "hechos", "esperado", "revisar"),
    [
        (Tipo.FIN_SOPORTE, {}, {}, "cambio_necesario", True),  # Sin fecha: se avisa, pero lo mira alguien.
        (Tipo.FIN_SOPORTE, {"trata_del_producto": 0.1}, {}, "descartar", False),
        (Tipo.FIN_SOPORTE, {"afecta_funcion": 0.1}, {}, "informativo", False),
        (Tipo.VULNERABILIDAD, {}, {"afecta_version": True}, "cambio_necesario", False),
        (Tipo.VULNERABILIDAD, {}, {"afecta_version": False}, "informativo", False),
        (Tipo.VULNERABILIDAD, {}, {}, "cambio_necesario", True),
        (Tipo.INCOMPATIBLE, {"exige_accion": 0.62}, {}, "cambio_necesario", True),  # Pegado al umbral.
        (Tipo.LICENCIA, {"exige_accion": 0.2}, {}, "conviene_evaluar", False),
        (Tipo.ALTERNATIVA, {"alternativa": 0.9}, {}, "conviene_evaluar", False),
        (Tipo.ALTERNATIVA, {"alternativa": 0.9, "madurez": "preview"}, {}, "informativo", False),
        (Tipo.ALTERNATIVA, {"alternativa": 0.9}, {"fecha_publicacion": date(2025, 1, 1)}, "descartar", False),
        (Tipo.INCOMPATIBLE, {"manipulacion": 0.9}, {}, "cambio_necesario", True),
        (Tipo.NINGUNO, {}, {}, "descartar", False),
    ],
)
def test_politica(tipo, x, hechos, esperado, revisar):
    d = decidir(respuestas(tipo, **x), Hechos(hoy=HOY, **hechos), Parametros())
    assert (d.veredicto.value, d.revisar) == (esperado, revisar)

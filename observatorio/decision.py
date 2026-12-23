"""Política de decisión. Funciones puras: mismas entradas, mismo veredicto, con las reglas aplicadas a la vista.

Jev aporta probabilidades; las versiones y las fechas se comparan aquí.
"""

from dataclasses import dataclass
from datetime import date
from typing import Any

from .ajustes import Parametros
from .fuentes.estructuradas import FinSoporte, Vulnerabilidades
from .modelos import Decision, Tipo, Veredicto

V, T = Veredicto, Tipo


@dataclass
class Hechos:
    """Lo que se sabe con certeza, calculado en código."""

    afecta_version: bool | None = None
    fecha_publicacion: date | None = None
    fecha_efecto: date | None = None
    hoy: date | None = None

    @property
    def dias(self) -> int | None:
        return (self.fecha_efecto - (self.hoy or date.today())).days if self.fecha_efecto else None


def mas_probable(r: dict[str, Any]) -> tuple[Tipo, dict[str, float]]:
    """Promedia la pregunta de tipo hecha en los dos órdenes de opciones."""
    a, b = r["tipo"]["probabilities"], r["tipo_inverso"]["probabilities"]
    media = {t.value: (float(a.get(t.value, 0)) + float(b.get(t.value, 0))) / 2 for t in Tipo}
    return Tipo(max(media, key=media.__getitem__)), media


def decidir(r: dict[str, Any], h: Hechos, p: Parametros) -> Decision:
    u = p.umbrales
    prob = {k: float(v["noul"]) for k, v in r.items() if v.get("type") == "noul"}
    prob["impacto"] = float(r["impacto"]["score"])
    tipo, por_tipo = mas_probable(r)
    prob["tipo"] = por_tipo[tipo.value]
    madurez = r["madurez"]["choice"]
    motivos: list[str] = []
    usados: list[tuple[str, float]] = []

    def supera(clave: str, umbral: float) -> bool:
        usados.append((clave, umbral))
        return prob[clave] >= umbral

    def cerrar(v: Veredicto, motivo: str, revisar: bool = False) -> Decision:
        motivos.append(motivo)
        # Una probabilidad pegada al umbral es una moneda al aire: que lo mire una persona.
        if any(abs(prob[k] - um) < u.zona_gris for k, um in usados) and v is not V.DESCARTAR:
            motivos.append("Alguna probabilidad está cerca del umbral")
            revisar = True
        if prob["tipo"] < 0.5 and v is not V.DESCARTAR:
            motivos.append("El tipo de novedad no está claro")
            revisar = True
        if prob["manipulacion"] >= u.manipulacion:
            motivos.append("La página contiene instrucciones dirigidas a una IA")
            revisar = True
        return Decision(
            veredicto=v, tipo=tipo, motivos=motivos, probabilidades=prob, revisar=revisar, decidido_por="jev + reglas"
        )

    if not supera("trata_del_producto", u.trata_del_producto):
        return cerrar(V.DESCARTAR, "La página no trata de este producto")
    if tipo is T.NINGUNO:
        return cerrar(V.DESCARTAR, "No anuncia ningún cambio")

    caduca = tipo in (T.VERSION, T.CAPACIDAD, T.ALTERNATIVA)
    if caduca and h.fecha_publicacion and ((h.hoy or date.today()) - h.fecha_publicacion).days > p.ventana_dias:
        return cerrar(V.DESCARTAR, f"Publicada hace más de {p.ventana_dias} días")

    if h.afecta_version is False and tipo in (T.FIN_SOPORTE, T.VULNERABILIDAD, T.INCOMPATIBLE, T.VERSION):
        return cerrar(V.INFORMATIVO, "La versión en uso queda fuera del rango afectado")

    if tipo is T.FIN_SOPORTE:
        if not supera("retirada", u.retirada):
            return cerrar(V.EVALUAR, "Parece una retirada, pero la página no lo afirma con claridad", True)
        if not supera("afecta_funcion", u.afecta_funcion):
            return cerrar(V.INFORMATIVO, "Se retira una parte del producto que no se usa")
        return cerrar(*_por_plazo(h.dias, p))

    if tipo is T.VULNERABILIDAD:
        if h.afecta_version is None:
            motivos.append("No se puede comprobar si afecta a la versión en uso")
        if supera("exige_accion", u.exige_accion):
            return cerrar(V.CAMBIO, "Vulnerabilidad que exige actualizar o mitigar", h.afecta_version is None)
        return cerrar(V.EVALUAR, "Vulnerabilidad sin acción clara")

    if tipo in (T.INCOMPATIBLE, T.LICENCIA, T.VERSION) and supera("exige_accion", u.exige_accion):
        if supera("afecta_funcion", u.afecta_funcion):
            return cerrar(V.CAMBIO, "Obliga a actuar y toca la función que se usa")
        return cerrar(V.INFORMATIVO, "Obliga a actuar, pero en una función que no se usa")

    if tipo in (T.INCOMPATIBLE, T.LICENCIA):
        return cerrar(V.EVALUAR, "Cambian las condiciones, sin acción obligatoria")

    if supera("alternativa", u.alternativa):
        if madurez == "disponible":
            return cerrar(V.EVALUAR, "Puede mejorar o sustituir al componente y ya está disponible")
        return cerrar(V.INFORMATIVO, f"Puede mejorar o sustituir al componente, pero su estado es «{madurez}»")
    return cerrar(V.INFORMATIVO, "Novedad sin efecto claro en el componente")


def _por_plazo(dias: int | None, p: Parametros) -> tuple[Veredicto, str, bool]:
    if dias is None:
        return V.CAMBIO, "Retirada anunciada, sin fecha localizada", True
    if dias <= 0:
        return V.OBSOLETO, "El soporte ya ha terminado", False
    if dias <= p.dias_cambio_necesario:
        return V.CAMBIO, f"El soporte termina en menos de {p.dias_cambio_necesario} días", False
    if dias <= p.dias_conviene_evaluar:
        return V.EVALUAR, f"El soporte termina en menos de {p.dias_conviene_evaluar} días", False
    return V.INFORMATIVO, f"El soporte termina dentro de más de {p.dias_conviene_evaluar} días", False


def decidir_fin_soporte(f: FinSoporte, p: Parametros, hoy: date | None = None) -> Decision:
    if f.terminado:
        v, motivo, revisar = V.OBSOLETO, "El soporte ya ha terminado", False
    else:
        v, motivo, revisar = _por_plazo((f.fecha - (hoy or date.today())).days if f.fecha else None, p)
    return Decision(veredicto=v, tipo=T.FIN_SOPORTE, motivos=[motivo], revisar=revisar)


def decidir_vulnerabilidades(v: Vulnerabilidades) -> Decision:
    if v.graves:
        return Decision(
            veredicto=V.CAMBIO, tipo=T.VULNERABILIDAD, motivos=["Hay vulnerabilidades graves en la versión en uso"]
        )
    if v.ids:
        return Decision(
            veredicto=V.EVALUAR, tipo=T.VULNERABILIDAD, motivos=["Hay vulnerabilidades no graves en la versión en uso"]
        )
    return Decision(
        veredicto=V.EVALUAR,
        tipo=T.VULNERABILIDAD,
        revisar=True,
        motivos=["Falta el detalle de la versión para saber si afectan"],
    )

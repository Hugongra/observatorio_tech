"""Evaluación de la decisión con casos etiquetados. Ejecútala antes de cambiar umbrales, preguntas o modelo."""

from datetime import date, timedelta
from typing import Any

import typer

from .ajustes import Ajustes
from .almacen import abrir
from .decision import Hechos, decidir
from .jev import pasajes, preguntas_novedad
from .modelos import Veredicto
from .servicios import crear_jev


async def correr(a: Ajustes, casos: list[dict[str, Any]], minimo: float = 0.8) -> bool:
    jev = crear_jev(a)
    if not jev:
        typer.echo("Hace falta TYPESAFE_API_KEY", err=True)
        return False
    p = abrir(a)[0].parametros()
    bien = graves = 0
    try:
        for c in casos:
            estado = {
                "product": c["producto"],
                "maker": c.get("fabricante", ""),
                "our_use": c["uso"],
                "passages": pasajes(c["texto"], [c["producto"]]),
            }
            dias = c.get("dias_hasta_efecto")
            hechos = Hechos(
                afecta_version=c.get("afecta_version"),
                fecha_publicacion=date.today(),
                fecha_efecto=date.today() + timedelta(days=dias) if dias is not None else None,
            )
            d = decidir(await jev.preguntar(estado, preguntas_novedad()), hechos, p)
            esperado = Veredicto(c["esperado"])
            acierto = d.veredicto is esperado
            bien += acierto
            # Lo peor es perder algo que obliga a actuar sin pedir siquiera revisión.
            perdido = esperado.peso >= 3 and d.veredicto.peso < 3 and not d.revisar
            graves += perdido
            marca = "ok " if acierto else "GRAVE" if perdido else "mal"
            typer.echo(f"{marca:5} {c['id']}: {d.veredicto.value} (esperado {esperado.value}) · {d.motivos[-1]}")
    finally:
        await jev.cerrar()
    tasa = bien / len(casos)
    typer.echo(f"\nAciertos: {bien}/{len(casos)} ({tasa:.0%}). Avisos perdidos: {graves}. Tokens: {jev.tokens}")
    return tasa >= minimo and graves == 0

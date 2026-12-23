"""Línea de órdenes: `observatorio --help`."""

import asyncio
import logging
import sys
from pathlib import Path
from typing import Annotated

import typer
import yaml

from .ajustes import ajustes
from .almacen import abrir
from .modelos import Aplicacion, Modo, ahora

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Observatorio tecnológico")


@app.callback()
def _inicio() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(levelname)s %(name)s %(message)s")
    # httpx y el SDK de Azure registran las URL completas, que pueden llevar firmas.
    for n in ("httpx", "httpcore", "azure", "openai"):
        logging.getLogger(n).setLevel(logging.WARNING)


@app.command()
def ejecutar(modo: Annotated[str, typer.Option(help="diario o completo")] = "diario") -> None:
    """Ejecuta el flujo y genera el informe."""
    from .flujo import EnCurso, lanzar
    from .servicios import servicios

    if modo not in ("diario", "completo"):
        raise typer.BadParameter("Debe ser diario o completo")
    elegido: Modo = modo  # type: ignore[assignment]

    async def correr() -> None:
        async with servicios(ajustes()) as s:
            e = await lanzar(s, elegido)
            typer.echo(
                f"{e.estado}: {len(e.nuevos)} nuevos, {len(e.actualizados)} actualizados, "
                f"{len(e.errores)} errores, {e.metricas.coste_estimado:.2f} $"
            )

    try:
        asyncio.run(correr())
    except EnCurso as ex:
        typer.echo(str(ex))
    except ValueError as ex:
        typer.echo(str(ex), err=True)
        raise typer.Exit(2) from ex


@app.command()
def importar(
    fichero: Path, aprobar: Annotated[bool, typer.Option(help="Aprueba el inventario si pasa el guardián")] = False
) -> None:
    """Carga un inventario en YAML (ver config/arquitectura.ejemplo.yaml)."""
    from .api import revisar_salida

    almacen, _ = abrir(ajustes())
    nueva = Aplicacion(**yaml.safe_load(fichero.read_text(encoding="utf-8")))
    nueva.estado = "borrador"
    if aprobar:
        problemas = revisar_salida(nueva, almacen.aplicaciones(), almacen.parametros())
        if problemas:
            typer.echo("No se puede aprobar:\n" + "\n".join(problemas), err=True)
            raise typer.Exit(1)
        nueva.estado, nueva.aprobado_por, nueva.aprobado_en = "aprobado", "cli", ahora()
    almacen.guardar_aplicacion(nueva)
    typer.echo(f"{nueva.nombre}: {len(nueva.tecnologias)} componentes, {nueva.estado}")


@app.command()
def comprobar() -> None:
    """Comprueba la conexión con cada servicio externo."""
    from .jev import noul
    from .servicios import servicios

    async def correr() -> bool:
        bien = True
        a = ajustes()

        async def probar(nombre: str, configurado: bool, tarea) -> None:
            nonlocal bien
            if not configurado:
                typer.echo(f"  -  {nombre}: sin configurar")
                return
            try:
                await tarea()
                typer.echo(f" ok  {nombre}")
            except Exception as ex:  # Se informa de cualquier fallo y se sigue con el resto.
                bien = False
                typer.echo(f"MAL  {nombre}: {type(ex).__name__}: {str(ex)[:200]}")

        async with servicios(a) as s:

            async def almacenar() -> None:
                s.almacen.marcar("prueba", "conexion")
                s.archivos.guardar("prueba/conexion.txt", b"ok", "text/plain")

            async def jev() -> None:
                r = await s.jev.preguntar(  # type: ignore[union-attr]
                    "Python 3.8 reached end of life.", {"x": noul("The text states an end of life", "Yes", "No")}
                )
                if r["x"]["noul"] < 0.5:
                    raise RuntimeError("Jev responde, pero no lo esperado")

            async def llm() -> None:
                await s.llm.redactar("Prueba de conexión. Componente: Python. Novedad: ninguna.")  # type: ignore

            async def navegador() -> None:
                p = await s.lector.leer("https://endoflife.date/python")
                if not p.ok:
                    raise RuntimeError(p.motivo)

            async def eol() -> None:
                (await s.http.get("https://endoflife.date/api/v1/products/python")).raise_for_status()

            await probar("Almacenamiento", True, almacenar)
            await probar("Jev", s.jev is not None, jev)
            await probar(f"Modelo {a.modelo_llm}", s.llm is not None, llm)
            await probar("Navegador (Playwright)", True, navegador)
            await probar("endoflife.date", True, eol)
        return bien

    if not asyncio.run(correr()):
        raise typer.Exit(1)


@app.command()
def panel(puerto: int = 8000, host: str = "127.0.0.1") -> None:
    """Abre el panel y la API."""
    import uvicorn

    uvicorn.run("observatorio.api:crear_app", factory=True, host=host, port=puerto, proxy_headers=False)


@app.command()
def demo() -> None:
    """Carga datos ficticios en `datos/` para ver el panel sin credenciales."""
    from .demo import correr

    e = asyncio.run(correr(ajustes()))
    typer.echo(f"Datos de ejemplo cargados ({len(e.nuevos)} hallazgos). Ahora: observatorio panel")


@app.command()
def evaluar(fichero: Path = Path("evals/casos.yaml")) -> None:
    """Mide los veredictos con casos etiquetados, usando Jev de verdad."""
    from .evaluacion import correr

    if not asyncio.run(correr(ajustes(), yaml.safe_load(fichero.read_text(encoding="utf-8")))):
        raise typer.Exit(1)


if __name__ == "__main__":
    app()

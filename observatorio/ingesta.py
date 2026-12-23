"""De la documentación de arquitectura al inventario de tecnologías.

El inventario sale siempre como borrador: una persona revisa qué puede salir a Internet antes de vigilarlo.
"""

import io
import json
import re
from pathlib import PurePath

import trafilatura

from .flujo import plano
from .llm import LLM, ComponenteExtraido
from .modelos import Aplicacion, PaqueteOSV, Tecnologia, slug

EXTENSIONES = {
    ".md",
    ".txt",
    ".yaml",
    ".yml",
    ".json",
    ".pdf",
    ".docx",
    ".html",
    ".htm",
    ".bicep",
    ".tf",
    ".toml",
    ".xml",
    ".csproj",
    ".drawio",
}
MAX_DOCUMENTO = 10_000_000


class DocumentoNoValido(ValueError):
    pass


def texto_de(nombre: str, datos: bytes) -> str:
    ext = PurePath(nombre).suffix.lower()
    if ext not in EXTENSIONES:
        raise DocumentoNoValido(f"Formato no admitido. Se admiten: {', '.join(sorted(EXTENSIONES))}")
    if len(datos) > MAX_DOCUMENTO:
        raise DocumentoNoValido("El documento supera los 10 MB")
    try:
        if ext == ".pdf":
            from pypdf import PdfReader

            texto = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(datos)).pages)
        elif ext == ".docx":
            from docx import Document

            doc = Document(io.BytesIO(datos))
            tablas = [" | ".join(c.text for c in f.cells) for t in doc.tables for f in t.rows]
            texto = "\n".join([p.text for p in doc.paragraphs] + tablas)
        else:
            texto = datos.decode("utf-8", errors="replace")
            if ext in (".html", ".htm"):
                texto = trafilatura.html2txt(texto)
    except Exception as e:  # Las librerías de lectura lanzan errores muy variados con ficheros dañados.
        raise DocumentoNoValido("No se ha podido leer el documento") from e
    if len(texto.strip()) < 20:
        raise DocumentoNoValido("El documento no contiene texto (¿es un PDF escaneado?)")
    return texto


def de_manifiesto(nombre: str, texto: str) -> list[Tecnologia] | None:
    """requirements.txt y package.json se leen sin modelo: la versión es exacta."""
    base = PurePath(nombre).name.lower()
    paquetes: list[tuple[str, str | None]]
    if re.fullmatch(r"requirements[\w.-]*\.txt", base):
        eco = "PyPI"
        paquetes = [
            (m[1], m[2]) for ln in texto.splitlines() if (m := re.match(r"([A-Za-z0-9._-]+)(?:\[.*?\])?==([\w.]+)", ln))
        ]
    elif base == "package.json":
        eco = "npm"
        try:
            deps = json.loads(texto).get("dependencies") or {}
        except (ValueError, AttributeError) as e:
            raise DocumentoNoValido("package.json no es un JSON válido") from e
        paquetes = [(n, m.group(0) if (m := re.search(r"\d+(?:\.\d+)*", str(v))) else None) for n, v in deps.items()]
    else:
        return None
    return [
        Tecnologia(
            id=slug(n),
            nombre_publico=n,
            categoria="librería",
            version=v,
            funcion="Dependencia de la aplicación",
            funcion_publica=f"{eco} library used as an application dependency",
            osv=PaqueteOSV(ecosistema=eco, paquete=n),
            documento=nombre,
            evidencia=f"{n} {v or ''}".strip(),
        )
        for n, v in paquetes
    ]


def _a_tecnologia(c: ComponenteExtraido, nombre: str, texto: str) -> Tecnologia:
    en_documento = plano(c.evidencia) in plano(texto)
    version = c.version if c.version and c.version.lower() in texto.lower() else None
    return Tecnologia(
        id=slug(c.nombre_interno or c.nombre_publico),
        nombre_interno=c.nombre_interno[:120],
        nombre_publico=c.nombre_publico[:120],
        fabricante=c.fabricante,
        categoria=c.categoria,
        version=version,
        funcion=c.funcion,
        funcion_publica=c.funcion_publica[:300],
        criticidad=c.criticidad,
        terminos_busqueda=c.terminos_busqueda[:8],
        dominios_oficiales=[re.sub(r"^https?://", "", d).split("/")[0] for d in c.dominios_oficiales],
        endoflife=_si(r"[a-z0-9.+_-]+", c.endoflife),
        github=_si(r"[\w.-]+/[\w.-]+", c.github),
        osv=PaqueteOSV(ecosistema=c.osv_ecosistema, paquete=c.osv_paquete)
        if c.osv_ecosistema and c.osv_paquete
        else None,
        evidencia=c.evidencia if en_documento else "",
        documento=nombre,
    )


def _si(patron: str, valor: str | None) -> str | None:
    return valor if valor and re.fullmatch(patron, valor) else None


async def extraer(llm: LLM | None, nombre: str, texto: str) -> list[Tecnologia]:
    directas = de_manifiesto(nombre, texto)
    if directas is not None:
        return directas
    if not llm:
        raise DocumentoNoValido("Para extraer este documento hace falta configurar AZURE_OPENAI_ENDPOINT")
    return [_a_tecnologia(c, nombre, texto) for c in await llm.inventariar(nombre, texto)]


def incorporar(app: Aplicacion, nuevas: list[Tecnologia]) -> int:
    """Añade lo que falta sin tocar lo que una persona ya revisó. Devuelve cuántas se añaden."""
    claves = {t.clave for t in app.tecnologias}
    ids = {t.id for t in app.tecnologias}
    n = 0
    for t in nuevas:
        if t.clave in claves:
            continue
        base, i = t.id[:76], 2
        while t.id in ids:
            t.id, i = f"{base}-{i}", i + 1
        app.tecnologias.append(t)
        claves.add(t.clave)
        ids.add(t.id)
        n += 1
    if n:
        app.estado, app.aprobado_por, app.aprobado_en = "borrador", "", None
    return n

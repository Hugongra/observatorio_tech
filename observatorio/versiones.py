"""Comparación de versiones y fechas. Se hace en código: Jev no es fiable con números ni con fechas."""

import re
from datetime import date

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version


def leer_version(texto: str | None) -> Version | None:
    if not texto:
        return None
    m = re.search(r"\d+(?:\.\d+)*(?:[-.]?(?:a|b|rc|alpha|beta|preview|dev|post)[-.]?\d*)?", texto.strip(), re.I)
    if not m:
        return None
    try:
        return Version(m.group(0))
    except InvalidVersion:
        return None


def _ambigua(v: Version, limite: Version) -> bool:
    """«3.12» frente a «<3.12.4»: falta el parche y no se puede saber."""
    return (
        len(v.release) < len(limite.release)
        and limite.release[: len(v.release)] == v.release
        and any(limite.release[len(v.release) :])
    )


def afecta(version: str | None, rango: str | None) -> bool | None:
    """¿La versión en uso cae en el rango (`>=2,<2.19`)? None = no se puede saber."""
    v = leer_version(version)
    if v is None or not rango:
        return None
    try:
        conjunto = SpecifierSet(rango.replace(" ", ""), prereleases=True)
    except InvalidSpecifier:
        return None
    if not len(conjunto):
        return None
    dudoso = False
    for e in conjunto:
        limite = leer_version(e.version)
        if limite and _ambigua(v, limite):
            dudoso = True
        elif not e.contains(v, prereleases=True):
            return False
    return None if dudoso else True


def en_intervalo(version: str | None, introducida: str, corregida: str | None, ultima: str | None) -> bool | None:
    """Rango de OSV: [introducida, corregida) o [introducida, última afectada]."""
    partes = [] if introducida in ("", "0") else [f">={introducida}"]
    if corregida:
        partes.append(f"<{corregida}")
    elif ultima:
        partes.append(f"<={ultima}")
    if not partes:
        return True if leer_version(version) else None
    return afecta(version, ",".join(partes))


def ciclo(version: str | None, nombres: list[str]) -> str | None:
    """Ciclo de vida al que pertenece una versión: «3.12.4» -> «3.12»."""
    v = leer_version(version)
    if v is None:
        return None
    mejor: tuple[int, str] | None = None
    for n in nombres:
        c = leer_version(n)
        if c and v.release[: len(c.release)] == c.release and (mejor is None or len(c.release) > mejor[0]):
            mejor = (len(c.release), n)
    return mejor[1] if mejor else None


def salto(actual: str | None, nueva: str | None) -> str | None:
    a, n = leer_version(actual), leer_version(nueva)
    if not a or not n or n <= a:
        return None
    if n.major != a.major:
        return "mayor"
    return "menor" if n.minor != a.minor else "parche"


def leer_fecha(texto: str | None) -> date | None:
    try:
        return date.fromisoformat((texto or "")[:10])
    except ValueError:
        return None

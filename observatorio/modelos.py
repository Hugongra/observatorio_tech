"""Modelos de dominio."""

import hashlib
import re
import unicodedata
from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field, field_validator


def ahora() -> datetime:
    return datetime.now(UTC)


def slug(texto: str) -> str:
    plano = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plano).strip("-")[:80] or "sin-nombre"


def huella(*partes: str) -> str:
    return hashlib.sha256("|".join(partes).encode()).hexdigest()[:20]


# ---------- Arquitectura ----------

Criticidad = Literal["alta", "media", "baja"]
SLUG = r"^[a-z0-9][a-z0-9-]{0,79}$"


class PaqueteOSV(BaseModel):
    ecosistema: str = Field(description="PyPI, npm, Maven, NuGet, Go...")
    paquete: str


class Tecnologia(BaseModel):
    """Componente de la arquitectura.

    Los campos `*_publico`, `terminos_busqueda` y las fuentes son los únicos que pueden salir a Internet.
    """

    id: str = Field(pattern=SLUG)
    nombre_interno: str = ""
    nombre_publico: str = Field(min_length=1, max_length=120)
    fabricante: str = ""
    categoria: str = ""
    version: str | None = None
    funcion: str = Field("", description="Qué hace en esta arquitectura. Interno: no sale")
    funcion_publica: str = Field("", max_length=300, description="Descripción genérica. Se envía a Jev")
    criticidad: Criticidad = "media"
    terminos_busqueda: list[str] = Field(default_factory=list, max_length=8)
    dominios_oficiales: list[str] = Field(default_factory=list)
    endoflife: str | None = Field(None, pattern=r"^[a-z0-9.+_-]+$", description="Producto en endoflife.date")
    osv: PaqueteOSV | None = None
    github: str | None = Field(None, pattern=r"^[\w.-]+/[\w.-]+$")
    feeds: list[str] = Field(default_factory=list)
    paginas: list[str] = Field(default_factory=list)
    evidencia: str = Field("", description="Cita literal del documento del que se extrajo")
    documento: str = ""
    vigilar: bool = True

    @property
    def clave(self) -> str:
        """Agrupa el mismo producto usado por varias aplicaciones: se investiga una sola vez."""
        return slug(self.nombre_publico)


class Documento(BaseModel):
    id: str
    nombre: str
    subido_en: datetime = Field(default_factory=ahora)
    estado: Literal["procesando", "extraido", "error"] = "procesando"
    detalle: str = ""


class Aplicacion(BaseModel):
    id: str = Field(pattern=SLUG)
    nombre: str = Field(min_length=1, max_length=120)
    descripcion: str = ""
    terminos_confidenciales: list[str] = Field(default_factory=list)
    estado: Literal["borrador", "aprobado"] = "borrador"
    aprobado_por: str = ""
    aprobado_en: datetime | None = None
    tecnologias: list[Tecnologia] = Field(default_factory=list)
    documentos: list[Documento] = Field(default_factory=list)

    @field_validator("tecnologias")
    @classmethod
    def ids_unicos(cls, valor: list[Tecnologia]) -> list[Tecnologia]:
        ids = [t.id for t in valor]
        if len(ids) != len(set(ids)):
            raise ValueError("Hay componentes con el mismo id")
        return valor


# ---------- Novedades ----------


class Tipo(StrEnum):
    FIN_SOPORTE = "fin_de_soporte"
    VULNERABILIDAD = "vulnerabilidad"
    INCOMPATIBLE = "cambio_incompatible"
    LICENCIA = "licencia_o_precio"
    VERSION = "nueva_version"
    CAPACIDAD = "capacidad_nueva"
    ALTERNATIVA = "alternativa"
    NINGUNO = "ninguno"


class Veredicto(StrEnum):
    OBSOLETO = "obsoleto"
    CAMBIO = "cambio_necesario"
    EVALUAR = "conviene_evaluar"
    INFORMATIVO = "informativo"
    DESCARTAR = "descartar"

    @property
    def peso(self) -> int:
        return {"obsoleto": 4, "cambio_necesario": 3, "conviene_evaluar": 2, "informativo": 1}.get(self.value, 0)


Origen = Literal["endoflife", "osv", "github", "feed", "pagina", "busqueda"]
Confianza = Literal["confirmado", "probable", "por_verificar"]


class Candidato(BaseModel):
    """Posible novedad, todavía sin leer ni valorar."""

    clave_tecnologia: str
    url: str
    titulo: str
    resumen: str = ""
    fecha: date | None = None
    origen: Origen


class Pagina(BaseModel):
    url: str
    titulo: str = ""
    texto: str = ""
    ok: bool = True
    motivo: str = ""


class Evidencia(BaseModel):
    url: str
    titulo: str = ""
    cita: str = ""
    primaria: bool = False


class Decision(BaseModel):
    veredicto: Veredicto
    tipo: Tipo
    motivos: list[str] = Field(default_factory=list, description="Reglas aplicadas, en orden")
    probabilidades: dict[str, float] = Field(default_factory=dict)
    revisar: bool = Field(False, description="Pide que una persona lo confirme")
    decidido_por: str = "reglas"


class Cambio(BaseModel):
    fecha: datetime = Field(default_factory=ahora)
    campo: str
    antes: str = ""
    despues: str = ""


Estado = Literal["nuevo", "aceptado", "mas_info", "no_aplica", "resuelto"]


class Hallazgo(BaseModel):
    id: str
    clave: str
    app_id: str
    app_nombre: str
    tecnologia_id: str
    componente: str
    nombre_publico: str
    criticidad: Criticidad
    titulo: str
    que_ha_pasado: str
    por_que_afecta: str = ""
    recomendacion: str = ""
    decision: Decision
    confianza: Confianza = "por_verificar"
    evidencias: list[Evidencia] = Field(default_factory=list)
    fecha_publicacion: date | None = None
    fecha_efecto: date | None = None
    version_en_uso: str | None = None
    version_destino: str | None = None
    detectado_en: datetime = Field(default_factory=ahora)
    actualizado_en: datetime = Field(default_factory=ahora)
    ejecucion_id: str = ""
    estado: Estado = "nuevo"
    comentario: str = ""
    historial: list[Cambio] = Field(default_factory=list)

    @property
    def prioridad(self) -> int:
        return self.decision.veredicto.peso * 10 + {"alta": 3, "media": 2, "baja": 1}[self.criticidad]

    @property
    def avisa(self) -> bool:
        """Solo interrumpe a alguien lo que obliga a actuar y tiene fuente primaria."""
        return self.decision.veredicto.peso >= 3 and self.confianza == "confirmado"


class Metricas(BaseModel):
    busquedas: int = 0
    paginas_leidas: int = 0
    candidatos: int = 0
    descartados: int = 0
    decisiones_jev: int = 0
    tokens_jev: int = 0
    tokens_entrada: int = 0
    tokens_salida: int = 0
    envios_bloqueados: int = 0
    coste_estimado: float = 0.0


Modo = Literal["diario", "completo"]


class Ejecucion(BaseModel):
    id: str
    modo: Modo
    estado: Literal["en_curso", "correcta", "con_errores", "fallida"] = "en_curso"
    inicio: datetime = Field(default_factory=ahora)
    fin: datetime | None = None
    lanzada_por: str = "programada"
    nuevos: list[str] = Field(default_factory=list)
    actualizados: list[str] = Field(default_factory=list)
    errores: list[str] = Field(default_factory=list)
    avisos: list[str] = Field(default_factory=list, description="Huecos de cobertura")
    informe: str = ""
    metricas: Metricas = Field(default_factory=Metricas)

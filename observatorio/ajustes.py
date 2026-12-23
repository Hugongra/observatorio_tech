"""Ajustes de despliegue (variables de entorno) y parámetros de negocio (editables en el panel)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Ajustes(BaseSettings):
    """Lo que cambia entre entornos. Nunca se edita desde el panel."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    entorno: str = "local"
    dir_datos: Path = Path("datos")
    dir_panel: Path = Path("panel")

    # Modelo generativo: endpoint v1 de Azure OpenAI / Foundry. Sin clave se usa Entra ID.
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    modelo_llm: str = "gpt-5-mini"

    # Modelo de decisión: Jev (TypeSafe AI).
    typesafe_api_key: str = ""
    typesafe_base_url: str = "https://api.typesafe.ai"
    modelo_jev: str = "jev-1.14.0"

    # Persistencia. Vacío = SQLite y ficheros locales.
    cosmos_endpoint: str = ""
    cosmos_base_datos: str = "observatorio"
    cosmos_contenedor: str = "documentos"
    storage_url: str = ""
    storage_contenedor: str = "observatorio"

    # Identidad administrada asignada por el usuario (la lee azure-identity).
    azure_client_id: str = ""

    # Panel. "swa" = detrás de Static Web Apps; "ninguna" = solo para uso local.
    auth: Literal["ninguna", "swa"] = "ninguna"
    # Ids ARM de los jobs que lanza el botón «Ejecutar ahora». Vacío = botón desactivado en Azure.
    job_diario_id: str = ""
    job_completo_id: str = ""

    # Avisos: URL del flujo de Power Automate (o cualquier webhook que acepte JSON).
    webhook_avisos: str = ""
    url_panel: str = "http://localhost:8000"

    github_token: str = ""
    # Solo para pruebas: hosts locales que el lector puede abrir, separados por comas.
    hosts_locales_permitidos: str = ""


@lru_cache
def ajustes() -> Ajustes:
    return Ajustes()


class Umbrales(BaseModel):
    """Umbrales sobre las probabilidades de Jev. Se calibran con `observatorio evaluar`."""

    relevante: float = Field(0.35, ge=0, le=1, description="Criba inicial. Bajo a propósito: no perder nada")
    trata_del_producto: float = Field(0.5, ge=0, le=1)
    retirada: float = Field(0.6, ge=0, le=1)
    exige_accion: float = Field(0.6, ge=0, le=1)
    afecta_funcion: float = Field(0.5, ge=0, le=1)
    alternativa: float = Field(0.65, ge=0, le=1)
    respaldo_cita: float = Field(0.7, ge=0, le=1)
    misma_novedad: float = Field(0.75, ge=0, le=1)
    manipulacion: float = Field(0.6, ge=0, le=1)
    zona_gris: float = Field(0.12, ge=0, le=0.5, description="Margen en torno al umbral que pide revisión humana")


class Parametros(BaseModel):
    """Parámetros de negocio, editables en el panel."""

    ventana_dias: int = Field(120, ge=7, le=730, description="Antigüedad máxima de una novedad")
    dias_cambio_necesario: int = Field(180, ge=1, le=1500, description="Fin de soporte a menos de estos días")
    dias_conviene_evaluar: int = Field(540, ge=1, le=2000, description="Fin de soporte a menos de estos días")
    max_busquedas_por_tecnologia: int = Field(6, ge=1, le=30)
    max_paginas_por_tecnologia: int = Field(8, ge=1, le=40)
    max_paginas_por_ejecucion: int = Field(150, ge=1, le=2000)
    enviar_versiones_fuera: bool = Field(
        False, description="Permite incluir la versión en uso en las consultas a Internet"
    )
    terminos_confidenciales: list[str] = Field(
        default_factory=list, description="Nunca salen: cliente, sistemas internos, proyectos"
    )
    dominios_bloqueados: list[str] = Field(default_factory=list)
    umbrales: Umbrales = Field(default_factory=Umbrales)
    # Precios para estimar el coste (dólares).
    precio_busqueda_1000: float = Field(7.0, ge=0)
    precio_llm_entrada_millon: float = Field(0.25, ge=0)
    precio_llm_salida_millon: float = Field(2.0, ge=0)
    precio_jev_millon: float = Field(0.042, ge=0)

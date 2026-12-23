"""Persistencia: SQLite y ficheros en local; Cosmos DB y Blob Storage en Azure."""

import json
import sqlite3
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any, Protocol

from .ajustes import Ajustes, Parametros
from .modelos import Aplicacion, Ejecucion, Hallazgo, ahora

Doc = dict[str, Any]


class Motor(Protocol):
    def leer(self, clase: str, id: str) -> Doc | None: ...
    def guardar(self, clase: str, id: str, doc: Doc) -> None: ...
    def crear(self, clase: str, id: str, doc: Doc) -> bool: ...
    def listar(self, clase: str) -> list[Doc]: ...
    def borrar(self, clase: str, id: str) -> None: ...


class MotorSQLite:
    def __init__(self, ruta: Path):
        ruta.parent.mkdir(parents=True, exist_ok=True)
        self._cerrojo = threading.Lock()
        self._bd = sqlite3.connect(ruta, check_same_thread=False, timeout=30)
        self._bd.execute("PRAGMA journal_mode=WAL")
        self._bd.execute("CREATE TABLE IF NOT EXISTS docs(clase TEXT, id TEXT, doc TEXT, PRIMARY KEY(clase, id))")
        self._bd.commit()

    def leer(self, clase: str, id: str) -> Doc | None:
        with self._cerrojo:
            fila = self._bd.execute("SELECT doc FROM docs WHERE clase=? AND id=?", (clase, id)).fetchone()
        return json.loads(fila[0]) if fila else None

    def guardar(self, clase: str, id: str, doc: Doc) -> None:
        with self._cerrojo, self._bd:
            self._bd.execute("INSERT OR REPLACE INTO docs VALUES(?,?,?)", (clase, id, json.dumps(doc)))

    def crear(self, clase: str, id: str, doc: Doc) -> bool:
        with self._cerrojo, self._bd:
            cur = self._bd.execute("INSERT OR IGNORE INTO docs VALUES(?,?,?)", (clase, id, json.dumps(doc)))
            return cur.rowcount == 1

    def listar(self, clase: str) -> list[Doc]:
        with self._cerrojo:
            filas = self._bd.execute("SELECT doc FROM docs WHERE clase=?", (clase,)).fetchall()
        return [json.loads(f[0]) for f in filas]

    def borrar(self, clase: str, id: str) -> None:
        with self._cerrojo, self._bd:
            self._bd.execute("DELETE FROM docs WHERE clase=? AND id=?", (clase, id))


class MotorCosmos:
    """Un contenedor con clave de partición /clase. Sin claves: identidad administrada."""

    def __init__(self, a: Ajustes):
        from azure.cosmos import CosmosClient
        from azure.identity import DefaultAzureCredential

        cliente = CosmosClient(a.cosmos_endpoint, credential=DefaultAzureCredential())
        self._c = cliente.get_database_client(a.cosmos_base_datos).get_container_client(a.cosmos_contenedor)

    @staticmethod
    def _envolver(clase: str, id: str, doc: Doc) -> Doc:
        return {"id": id, "clase": clase, "doc": doc}

    def leer(self, clase: str, id: str) -> Doc | None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        try:
            return self._c.read_item(id, partition_key=clase)["doc"]
        except CosmosResourceNotFoundError:
            return None

    def guardar(self, clase: str, id: str, doc: Doc) -> None:
        self._c.upsert_item(self._envolver(clase, id, doc))

    def crear(self, clase: str, id: str, doc: Doc) -> bool:
        from azure.cosmos.exceptions import CosmosResourceExistsError

        try:
            self._c.create_item(self._envolver(clase, id, doc))
            return True
        except CosmosResourceExistsError:
            return False

    def listar(self, clase: str) -> list[Doc]:
        return [i["doc"] for i in self._c.query_items("SELECT c.doc FROM c", partition_key=clase)]

    def borrar(self, clase: str, id: str) -> None:
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        try:
            self._c.delete_item(id, partition_key=clase)
        except CosmosResourceNotFoundError:
            return


class Almacen:
    """Acceso tipado sobre cualquiera de los dos motores."""

    def __init__(self, motor: Motor):
        self.motor = motor

    def aplicaciones(self) -> list[Aplicacion]:
        return sorted((Aplicacion(**d) for d in self.motor.listar("aplicacion")), key=lambda a: a.nombre.lower())

    def aplicacion(self, id: str) -> Aplicacion | None:
        d = self.motor.leer("aplicacion", id)
        return Aplicacion(**d) if d else None

    def guardar_aplicacion(self, a: Aplicacion) -> None:
        self.motor.guardar("aplicacion", a.id, a.model_dump(mode="json"))

    def hallazgos(self) -> list[Hallazgo]:
        lista = [Hallazgo(**d) for d in self.motor.listar("hallazgo")]
        return sorted(lista, key=lambda h: (-h.prioridad, h.fecha_efecto is None, str(h.fecha_efecto), h.titulo))

    def hallazgo(self, id: str) -> Hallazgo | None:
        d = self.motor.leer("hallazgo", id)
        return Hallazgo(**d) if d else None

    def guardar_hallazgo(self, h: Hallazgo) -> None:
        self.motor.guardar("hallazgo", h.id, h.model_dump(mode="json"))

    def ejecuciones(self) -> list[Ejecucion]:
        return sorted((Ejecucion(**d) for d in self.motor.listar("ejecucion")), key=lambda e: e.inicio, reverse=True)

    def guardar_ejecucion(self, e: Ejecucion) -> None:
        self.motor.guardar("ejecucion", e.id, e.model_dump(mode="json"))

    def parametros(self) -> Parametros:
        return Parametros(**(self.motor.leer("parametros", "actual") or {}))

    def guardar_parametros(self, p: Parametros, usuario: str) -> None:
        self.motor.guardar("parametros", "actual", p.model_dump(mode="json"))
        # Historial para poder volver atrás.
        momento = ahora().isoformat()
        self.motor.guardar("parametros_historial", momento, {"usuario": usuario, **p.model_dump(mode="json")})

    # Memoria entre ejecuciones: qué se ha visto y con qué resultado.
    def visto(self, clase: str, id: str) -> Doc | None:
        return self.motor.leer(clase, id)

    def marcar(self, clase: str, id: str, **datos: Any) -> None:
        self.motor.guardar(clase, id, {"fecha": ahora().isoformat(), **datos})

    def bloquear(self, ejecucion_id: str, horas: int = 4) -> bool:
        """Evita dos ejecuciones simultáneas. El cerrojo caduca por si un proceso muere."""
        doc = {"ejecucion": ejecucion_id, "caduca": (ahora() + timedelta(hours=horas)).isoformat()}
        if self.motor.crear("cerrojo", "ejecucion", doc):
            return True
        actual = self.motor.leer("cerrojo", "ejecucion")
        if actual and actual["caduca"] > ahora().isoformat():
            return False
        self.motor.borrar("cerrojo", "ejecucion")
        return self.motor.crear("cerrojo", "ejecucion", doc)

    def desbloquear(self) -> None:
        self.motor.borrar("cerrojo", "ejecucion")


class Archivos(Protocol):
    def guardar(self, nombre: str, datos: bytes, tipo: str) -> None: ...
    def leer(self, nombre: str) -> bytes | None: ...


class ArchivosLocales:
    def __init__(self, raiz: Path):
        self._raiz = raiz.resolve()

    def _ruta(self, nombre: str) -> Path:
        ruta = (self._raiz / nombre).resolve()
        if not ruta.is_relative_to(self._raiz):
            raise ValueError("Ruta no válida")
        return ruta

    def guardar(self, nombre: str, datos: bytes, tipo: str) -> None:
        ruta = self._ruta(nombre)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        ruta.write_bytes(datos)

    def leer(self, nombre: str) -> bytes | None:
        ruta = self._ruta(nombre)
        return ruta.read_bytes() if ruta.is_file() else None


class ArchivosBlob:
    def __init__(self, a: Ajustes):
        from azure.identity import DefaultAzureCredential
        from azure.storage.blob import BlobServiceClient

        servicio = BlobServiceClient(a.storage_url, credential=DefaultAzureCredential())
        self._c = servicio.get_container_client(a.storage_contenedor)

    def guardar(self, nombre: str, datos: bytes, tipo: str) -> None:
        from azure.storage.blob import ContentSettings

        self._c.upload_blob(nombre, datos, overwrite=True, content_settings=ContentSettings(content_type=tipo))

    def leer(self, nombre: str) -> bytes | None:
        from azure.core.exceptions import ResourceNotFoundError

        try:
            return self._c.download_blob(nombre).readall()
        except ResourceNotFoundError:
            return None


def abrir(a: Ajustes) -> tuple[Almacen, Archivos]:
    motor: Motor = MotorCosmos(a) if a.cosmos_endpoint else MotorSQLite(a.dir_datos / "observatorio.db")
    archivos: Archivos = ArchivosBlob(a) if a.storage_url else ArchivosLocales(a.dir_datos / "archivos")
    return Almacen(motor), archivos

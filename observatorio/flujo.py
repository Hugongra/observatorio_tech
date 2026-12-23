"""Orquestador. Nueve pasos, los mismos que el Agente de Eventos adaptados a tecnologías:

planificar → descubrir → filtrar → leer → decidir → verificar → comparar con el catálogo → redactar → entregar
"""

import asyncio
import json
import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import httpx

from .ajustes import Ajustes, Parametros
from .almacen import Almacen, Archivos
from .decision import Hechos, _por_plazo, decidir, decidir_fin_soporte, decidir_vulnerabilidades
from .fuentes import estructuradas as est
from .fuentes import vigiladas
from .guardian import EnvioBloqueado, Guardian
from .jev import (
    ErrorJev,
    Jev,
    pasajes,
    pregunta_misma,
    pregunta_respaldo,
    preguntas_criba,
    preguntas_novedad,
)
from .lector import LectorPaginas
from .llm import LLM, ErrorLLM, Extraccion
from .modelos import (
    Aplicacion,
    Cambio,
    Candidato,
    Decision,
    Ejecucion,
    Evidencia,
    Hallazgo,
    Modo,
    Pagina,
    Tecnologia,
    Tipo,
    Veredicto,
    ahora,
    huella,
)
from .red import en_dominio, normalizar_url
from .versiones import afecta, leer_fecha

log = logging.getLogger("observatorio")
RANGO_CONFIANZA = {"por_verificar": 0, "probable": 1, "confirmado": 2}
RELEER_DIAS, REINTENTAR_ILEGIBLE_DIAS = 30, 7


class EnCurso(Exception):
    """Ya hay una ejecución en marcha."""


@dataclass
class Servicios:
    ajustes: Ajustes
    almacen: Almacen
    archivos: Archivos
    http: httpx.AsyncClient
    lector: LectorPaginas
    llm: LLM | None = None
    jev: Jev | None = None


@dataclass
class Uso:
    """Un componente concreto de una aplicación concreta."""

    app: Aplicacion
    tec: Tecnologia


@dataclass
class Lectura:
    candidato: Candidato
    pagina: Pagina
    datos: Extraccion
    citas: list[tuple[str, str]] = field(default_factory=list)


def plano(texto: str) -> str:
    texto = texto.translate(str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"', "–": "-", "—": "-", "\u00a0": " "}))
    return re.sub(r"\s+", " ", texto).strip().lower()


def depurar(datos: Extraccion, texto: str) -> list[tuple[str, str]]:
    """Barrera contra invenciones: solo sobrevive lo que está literalmente en la página."""
    base = plano(texto)
    citas = [(c.afirmacion, c.cita.strip()) for c in datos.citas if len(c.cita) >= 25 and plano(c.cita) in base]
    fecha = leer_fecha(datos.fecha_efecto)
    cita = plano(datos.cita_fecha_efecto or "")
    if not (fecha and cita and cita in base and str(fecha.year) in cita):
        datos.fecha_efecto = None
    rango = datos.versiones_afectadas or ""
    if not all(n in base for n in re.findall(r"\d+(?:\.\d+)*", rango)):
        datos.versiones_afectadas = None
    if datos.version_nueva and plano(datos.version_nueva).lstrip("v") not in base:
        datos.version_nueva = None
    return citas[:4]


def es_primaria(url: str, t: Tecnologia) -> bool:
    p = httpx.URL(url)
    if t.github and p.host == "github.com" and p.path.lower().startswith(f"/{t.github.lower()}/"):
        return True
    return any(en_dominio(p.host, d) for d in t.dominios_oficiales if d.lower() != "github.com")


def consulta_busqueda(t: Tecnologia, p: Parametros) -> str:
    """Solo campos públicos. La versión en uso no se incluye salvo que los parámetros lo permitan."""
    desde = (ahora() - timedelta(days=p.ventana_dias)).date().isoformat()
    lineas = [
        f"Producto: {t.nombre_publico}" + (f" ({t.fabricante})" if t.fabricante else ""),
        f"Interesa lo publicado desde {desde}, y las retiradas con fecha futura aunque se anunciaran antes.",
        "Busca: 1) retirada, fin de soporte u obsolescencia; 2) cambios incompatibles, de licencia, precio o "
        "condiciones de uso; 3) vulnerabilidades; 4) versiones mayores y capacidades nuevas; 5) productos o "
        f"técnicas que podrían sustituirlo para: {t.funcion_publica or t.categoria}",
    ]
    if t.terminos_busqueda:
        lineas.append("Consultas sugeridas: " + "; ".join(t.terminos_busqueda))
    if p.enviar_versiones_fuera and t.version:
        lineas.append(f"Versión de interés: {t.version}")
    return "\n".join(lineas)


class Flujo:
    def __init__(self, s: Servicios, ejecucion: Ejecucion):
        self.s, self.e = s, ejecucion
        self.p = s.almacen.parametros()
        self.apps = [a for a in s.almacen.aplicaciones() if a.estado == "aprobado"]
        self.guardian = Guardian(s.almacen.aplicaciones(), self.p)
        self._catalogo: dict[str, Hallazgo] = {h.id: h for h in s.almacen.hallazgos()}
        self._producidos: set[str] = set()
        self._paginas = 0
        # Dos páginas de la misma novedad no pueden compararse con el catálogo a la vez.
        self._registro = asyncio.Lock()

    # ---------- 1. Planificar ----------

    async def ejecutar(self) -> None:
        grupos: dict[str, list[Uso]] = defaultdict(list)
        for a in self.apps:
            for t in a.tecnologias:
                if t.vigilar:
                    grupos[t.clave].append(Uso(a, t))
        if not grupos:
            self.e.avisos.append("No hay ninguna arquitectura aprobada que vigilar")
        if not (self.s.llm and self.s.jev):
            self.e.avisos.append("Sin modelo generativo o sin Jev: solo se consultan endoflife.date y OSV")
        self._cerrar_retirados()
        self._repasar_plazos()
        turno = asyncio.Semaphore(4)

        async def uno(usos: list[Uso]) -> None:
            async with turno:
                try:
                    await self._investigar(usos)
                except Exception as ex:  # Una tecnología con problemas no puede tumbar el resto.
                    log.exception("Fallo al investigar %s", usos[0].tec.clave)
                    self._error(usos[0].tec, f"error inesperado ({type(ex).__name__})")

        await asyncio.gather(*(uno(u) for u in grupos.values()))

    def _error(self, t: Tecnologia, motivo: str) -> None:
        self.e.errores.append(f"{t.nombre_publico}: {motivo}")

    async def _investigar(self, usos: list[Uso]) -> None:
        for u in usos:
            await self._soporte(u)
            await self._vulnerabilidades(u)
        if not (self.s.llm and self.s.jev):
            return
        candidatos = await self._descubrir(usos)
        self.e.metricas.candidatos += len(candidatos)
        candidatos = await self._filtrar(usos[0].tec, candidatos)
        for c in candidatos:
            await self._tratar(usos, c)

    # ---------- Fuentes estructuradas: deciden solo con reglas ----------

    async def _soporte(self, u: Uso) -> None:
        t = u.tec
        if not t.endoflife:
            return
        if not t.version:
            self.e.avisos.append(f"{t.nombre_publico} ({u.app.nombre}): sin versión no se puede comprobar el soporte")
            return
        try:
            f = await est.fin_soporte(self.s.http, t)
        except est.ErrorFuente as ex:
            return self._error(t, str(ex))
        claves = set()
        if f:
            d = decidir_fin_soporte(f, self.p)
            if d.veredicto.peso >= 2:
                cuando = f"el {f.fecha:%d/%m/%Y}" if f.fecha else "en una fecha sin publicar"
                verbo = "terminó" if f.terminado else "termina"
                destino = f" Hay versiones con soporte: la más reciente es la {f.destino}." if f.destino else ""
                h = self._nuevo(
                    u,
                    f"eol:{f.ciclo}",
                    d,
                    titulo=f"{t.nombre_publico} {f.ciclo}: el soporte {verbo} {cuando}",
                    que=f"El soporte del ciclo {f.ciclo} de {t.nombre_publico} {verbo} {cuando}.{destino}",
                    evidencias=[Evidencia(url=f.url, titulo="endoflife.date")],
                )
                h.fecha_efecto, h.version_destino, h.confianza = f.fecha, f.destino, "confirmado"
                h.recomendacion = f"Planificar la actualización a {f.destino}." if f.destino else ""
                claves.add(h.id)
                await self._registrar(u, h)
        self._cerrar_superados(u, "eol:", claves)

    async def _vulnerabilidades(self, u: Uso) -> None:
        t = u.tec
        if not t.osv:
            return
        if not t.version:
            self.e.avisos.append(
                f"{t.nombre_publico} ({u.app.nombre}): sin versión no se pueden comprobar vulnerabilidades"
            )
            return
        try:
            v = await est.vulnerabilidades(self.s.http, t)
        except est.ErrorFuente as ex:
            return self._error(t, str(ex))
        claves = set()
        if v:
            ids = v.ids or v.dudosas
            n = len(ids)
            cuantas = "1 vulnerabilidad" if n == 1 else f"{n} vulnerabilidades"
            verbo = ("afecta" if n == 1 else "afectan") if v.ids else ("puede afectar" if n == 1 else "pueden afectar")
            graves = f" Graves: {', '.join(v.graves[:6])}." if v.graves else ""
            h = self._nuevo(
                u,
                f"osv:{t.osv.paquete.lower()}",
                decidir_vulnerabilidades(v),
                titulo=f"{cuantas} {verbo} a {t.nombre_publico} {t.version}",
                que=f"Avisos publicados: {', '.join(ids[:8])}{' y más' if n > 8 else ''}.{graves}",
                evidencias=[Evidencia(url=url, titulo=res) for url, res in v.detalles[:6]]
                or [Evidencia(url=f"https://osv.dev/list?q={t.osv.paquete}", titulo="OSV")],
            )
            h.version_destino, h.confianza = v.destino, "confirmado" if v.ids else "por_verificar"
            h.recomendacion = f"Actualizar al menos a {v.destino}." if v.destino else "Revisar los avisos."
            claves.add(h.id)
            await self._registrar(u, h)
        self._cerrar_superados(u, "osv:", claves)

    # ---------- 2. Descubrir ----------

    async def _descubrir(self, usos: list[Uso]) -> list[Candidato]:
        salida: list[Candidato] = []
        s, ventana = self.s, self.p.ventana_dias
        feeds = {f: u.tec for u in usos for f in u.tec.feeds}
        paginas = {f: u.tec for u in usos for f in u.tec.paginas}
        repos = {(u.tec.github, u.tec.version): u.tec for u in usos if u.tec.github}
        tareas = [
            *((t, vigiladas.pagina(s.lector, s.almacen, t, url)) for url, t in paginas.items()),
            *((t, est.lanzamientos(s.http, t, ventana, s.ajustes.github_token)) for t in repos.values()),
            *((t, vigiladas.feed(s.http, t, url, ventana)) for url, t in feeds.items()),
        ]
        for t, tarea in tareas:
            try:
                salida += await tarea
            except est.ErrorFuente as ex:
                self._error(t, str(ex))
        if self.e.modo == "completo":
            # Misma tecnología con usos distintos: una búsqueda por cada función.
            distintos = {u.tec.funcion_publica: u.tec for u in usos}
            for t in distintos.values():
                salida += await self._buscar(t, consulta_busqueda(t, self.p), self.p.max_busquedas_por_tecnologia)
        unicos: dict[str, Candidato] = {}
        for c in salida:
            c.url = normalizar_url(c.url)
            unicos.setdefault(c.url, c)
        return list(unicos.values())

    async def _buscar(
        self, t: Tecnologia, consulta: str, limite: int, dominios: list[str] | None = None
    ) -> list[Candidato]:
        try:
            self.guardian.comprobar(consulta, "el buscador")
            encontrados = await self.s.llm.buscar(consulta, limite, dominios)  # type: ignore[union-attr]
        except (EnvioBloqueado, ErrorLLM) as ex:
            self._error(t, str(ex))
            return []
        return [
            Candidato(
                clave_tecnologia=t.clave,
                url=r.url,
                titulo=r.titulo,
                resumen=r.resumen,
                fecha=leer_fecha(r.fecha_publicacion),
                origen="busqueda",
            )
            for r in encontrados
            if r.url.startswith(("http://", "https://"))
        ]

    # ---------- 3. Filtrar ----------

    def _id_visto(self, c: Candidato) -> str:
        return huella(c.clave_tecnologia, c.url)

    def _ya_visto(self, c: Candidato) -> bool:
        v = self.s.almacen.visto("url", self._id_visto(c))
        if not v:
            return False
        dias = REINTENTAR_ILEGIBLE_DIAS if v["resultado"] == "ilegible" else RELEER_DIAS
        if datetime.fromisoformat(v["fecha"]) < ahora() - timedelta(days=dias):
            return False
        # El resumen de una búsqueda lo redacta un modelo y cambia siempre; el de las demás fuentes, no.
        return c.origen == "busqueda" or v.get("huella") == huella(c.resumen)

    def _marcar(self, c: Candidato, resultado: str, motivo: str = "") -> None:
        self.s.almacen.marcar(
            "url",
            self._id_visto(c),
            url=c.url,
            titulo=c.titulo,
            tecnologia=c.clave_tecnologia,
            resultado=resultado,
            motivo=motivo,
            huella=huella(c.resumen),
        )
        if resultado == "descartado":
            self.e.metricas.descartados += 1

    async def _filtrar(self, t: Tecnologia, candidatos: list[Candidato]) -> list[Candidato]:
        async def pasa(c: Candidato) -> bool:
            if c.origen in ("pagina", "github"):
                return True  # Las eligió el equipo, o ya pasaron un filtro de versión.
            estado = {"product": t.nombre_publico, "maker": t.fabricante, "title": c.titulo, "summary": c.resumen}
            try:
                self.guardian.comprobar({"p": t.nombre_publico, "m": t.fabricante}, "Jev")
                r = await self.s.jev.preguntar(estado, preguntas_criba())  # type: ignore[union-attr]
            except (ErrorJev, EnvioBloqueado) as ex:
                self._error(t, f"{ex}. «{c.titulo[:80]}» queda pendiente")
                return False
            if r["relevante"]["noul"] < self.p.umbrales.relevante:
                self._marcar(c, "descartado", "No anuncia un cambio concreto sobre el producto")
                return False
            return True

        nuevos = [c for c in candidatos if not self._ya_visto(c)]
        pasan = await asyncio.gather(*(pasa(c) for c in nuevos))
        elegidos = [c for c, si in zip(nuevos, pasan, strict=True) if si]
        elegidos.sort(key=lambda c: (not es_primaria(c.url, t), -(c.fecha.toordinal() if c.fecha else 0)))
        tope = self.p.max_paginas_por_tecnologia
        if len(elegidos) > tope:
            self.e.avisos.append(
                f"{t.nombre_publico}: {len(elegidos) - tope} candidatos sin leer por el límite de páginas"
            )
        return elegidos[:tope]

    # ---------- 4. Leer ----------

    async def _leer(self, t: Tecnologia, c: Candidato) -> Lectura | None:
        if self._paginas >= self.p.max_paginas_por_ejecucion:
            aviso = "Se ha alcanzado el límite de páginas de la ejecución; el resto queda para la siguiente"
            if aviso not in self.e.avisos:
                self.e.avisos.append(aviso)
            return None
        self._paginas += 1
        self.e.metricas.paginas_leidas += 1
        pagina = await self.s.lector.leer(c.url)
        if not pagina.ok:
            self._marcar(c, "ilegible", pagina.motivo)
            return None
        texto = pagina.texto
        if c.origen == "pagina":
            texto = c.resumen  # Solo lo que ha cambiado.
        try:
            datos = await self.s.llm.extraer(t.nombre_publico, pagina.titulo or c.titulo, texto)  # type: ignore
        except ErrorLLM as ex:
            self._error(t, f"{ex}. «{c.titulo[:80]}» queda pendiente")
            return None
        return Lectura(c, pagina.model_copy(update={"texto": texto}), datos, depurar(datos, texto))

    # ---------- 5. Decidir y 6. Verificar ----------

    async def _tratar(self, usos: list[Uso], c: Candidato) -> None:
        lectura = await self._leer(usos[0].tec, c)
        if not lectura:
            return
        completo = True
        utiles, motivo = 0, ""
        for u in usos:
            try:
                d = await self._valorar(u, lectura)
                if d is None:
                    continue
                if d.veredicto is Veredicto.DESCARTAR:
                    motivo = d.motivos[-1]
                    continue
                utiles += 1
            except (ErrorJev, EnvioBloqueado) as ex:
                completo = False
                self._error(u.tec, f"{ex}. «{c.titulo[:80]}» queda pendiente")
        if completo:
            self._marcar(c, "hallazgo" if utiles else "descartado", motivo)

    async def _valorar(self, u: Uso, lec: Lectura) -> Decision | None:
        r = await self._juzgar(u.tec, lec)
        d = decidir(r, self._hechos(u.tec, lec), self.p)
        if d.veredicto is Veredicto.DESCARTAR:
            return d
        evidencias, respaldada = await self._respaldo(u.tec, lec)
        primaria = respaldada and es_primaria(lec.pagina.url, u.tec)
        confianza = "confirmado" if primaria else "probable" if respaldada else "por_verificar"
        if d.veredicto.peso >= 3 and not primaria:
            oficial = await self._fuente_oficial(u.tec, lec)
            if oficial:
                evidencias = oficial[1] + evidencias
                confianza = "confirmado"
                if oficial[0].datos.fecha_efecto and oficial[0].datos.fecha_efecto != lec.datos.fecha_efecto:
                    lec.datos.fecha_efecto = oficial[0].datos.fecha_efecto
                    d = decidir(r, self._hechos(u.tec, lec), self.p)
                    d.motivos.append("La fecha es la que da el fabricante")
            else:
                d.revisar = True
                d.motivos.append("Sin fuente oficial que lo confirme")
        if confianza == "por_verificar" and not d.revisar:
            d.revisar = True
            d.motivos.append("Las citas de la página no sostienen lo que se afirma")
        x = lec.datos
        pista = x.version_nueva or x.fecha_efecto or lec.candidato.url
        h = self._nuevo(u, f"{d.tipo.value}:{pista}", d, x.titulo[:160], x.que_ha_pasado, evidencias)
        h.confianza = confianza  # type: ignore[assignment]
        h.fecha_efecto, h.version_destino = leer_fecha(x.fecha_efecto), x.version_nueva
        h.fecha_publicacion = leer_fecha(x.fecha_publicacion) or lec.candidato.fecha
        await self._registrar(u, h)
        return d

    @staticmethod
    def _hechos(t: Tecnologia, lec: Lectura) -> Hechos:
        return Hechos(
            afecta_version=afecta(t.version, lec.datos.versiones_afectadas),
            fecha_publicacion=leer_fecha(lec.datos.fecha_publicacion) or lec.candidato.fecha,
            fecha_efecto=leer_fecha(lec.datos.fecha_efecto),
        )

    async def _juzgar(self, t: Tecnologia, lec: Lectura) -> dict:
        perfil = {"product": t.nombre_publico, "maker": t.fabricante, "our_use": t.funcion_publica or t.categoria}
        self.guardian.comprobar(perfil, "Jev")
        estado = perfil | {
            "page_title": lec.pagina.titulo,
            "passages": pasajes(lec.pagina.texto, [t.nombre_publico, *t.nombre_publico.split()]),
        }
        return await self.s.jev.preguntar(estado, preguntas_novedad())  # type: ignore[union-attr]

    async def _respaldo(self, t: Tecnologia, lec: Lectura) -> tuple[list[Evidencia], bool]:
        """Jev comprueba que cada cita literal dice lo que se le atribuye."""
        ev = Evidencia(url=lec.pagina.url, titulo=lec.pagina.titulo, primaria=es_primaria(lec.pagina.url, t))
        if not lec.citas:
            return [ev], False
        preguntas = {f"c{i}": pregunta_respaldo(a, c) for i, (a, c) in enumerate(lec.citas)}
        r = await self.s.jev.preguntar({"product": t.nombre_publico}, preguntas)  # type: ignore[union-attr]
        buenas = [c for i, (_, c) in enumerate(lec.citas) if r[f"c{i}"]["noul"] >= self.p.umbrales.respaldo_cita]
        if not buenas:
            return [ev], False
        return [ev.model_copy(update={"cita": c}) for c in buenas[:2]], True

    async def _fuente_oficial(self, t: Tecnologia, lec: Lectura) -> tuple[Lectura, list[Evidencia]] | None:
        """Lo que obliga a cambiar algo se contrasta en la web del fabricante."""
        if not t.dominios_oficiales or self.e.modo != "completo":
            return None
        consulta = f"Página oficial de {t.nombre_publico} que confirme: {lec.candidato.titulo}"
        encontrados = await self._buscar(t, consulta, 2, t.dominios_oficiales)
        for c in [c for c in encontrados if es_primaria(c.url, t)][:2]:
            otra = await self._leer(t, c)
            if not otra or not otra.citas:
                continue
            r = await self.s.jev.preguntar(  # type: ignore[union-attr]
                {"announcement": pasajes(otra.pagina.texto, [t.nombre_publico], 4000)},
                {"misma": pregunta_misma(lec.datos.que_ha_pasado)},
            )
            if r["misma"]["noul"] < self.p.umbrales.misma_novedad:
                continue
            evidencias, bien = await self._respaldo(t, otra)
            if bien:
                return otra, evidencias
        return None

    # ---------- 7. Comparar con el catálogo ----------

    def _nuevo(self, u: Uso, clave: str, d: Decision, titulo: str, que: str, evidencias: list[Evidencia]) -> Hallazgo:
        t = u.tec
        return Hallazgo(
            id=huella(u.app.id, t.id, clave),
            clave=clave,
            app_id=u.app.id,
            app_nombre=u.app.nombre,
            tecnologia_id=t.id,
            componente=t.nombre_interno or t.nombre_publico,
            nombre_publico=t.nombre_publico,
            criticidad=t.criticidad,
            titulo=titulo,
            que_ha_pasado=que,
            decision=d,
            evidencias=evidencias,
            version_en_uso=t.version,
            ejecucion_id=self.e.id,
        )

    async def _registrar(self, u: Uso, h: Hallazgo) -> None:
        async with self._registro:
            previo = self._catalogo.get(h.id) or await self._equivalente(h)
            if previo:
                self._fusionar(previo, h)
                self._producidos.add(previo.id)
                return
            await self._redactar(u, h)
            self._catalogo[h.id] = h
            self._producidos.add(h.id)
            self.s.almacen.guardar_hallazgo(h)
            self.e.nuevos.append(h.id)

    async def _equivalente(self, h: Hallazgo) -> Hallazgo | None:
        if h.clave.startswith(("eol:", "osv:")) or not self.s.jev:
            return None
        otros = [
            o
            for o in self._catalogo.values()
            if (o.app_id, o.tecnologia_id, o.decision.tipo) == (h.app_id, h.tecnologia_id, h.decision.tipo)
            and not o.clave.startswith("osv:")
        ]
        otros = sorted(otros, key=lambda o: o.actualizado_en, reverse=True)[:10]
        if not otros:
            return None
        preguntas = {f"o{i}": pregunta_misma(o.que_ha_pasado) for i, o in enumerate(otros)}
        try:
            r = await self.s.jev.preguntar({"announcement": h.que_ha_pasado}, preguntas)
        except ErrorJev:
            return None  # Mejor un duplicado visible que perder la novedad.
        i = max(range(len(otros)), key=lambda i: r[f"o{i}"]["noul"])
        return otros[i] if r[f"o{i}"]["noul"] >= self.p.umbrales.misma_novedad else None

    def _fusionar(self, a: Hallazgo, n: Hallazgo) -> None:
        conocidas = {e.url for e in a.evidencias}
        a.evidencias = (a.evidencias + [e for e in n.evidencias if e.url not in conocidas])[:8]
        antes = a.decision.veredicto
        ultimo = next((c.despues for c in reversed(a.historial) if c.campo == "estado"), "")
        if a.estado == "resuelto" and ultimo.startswith("resuelto:"):
            # Lo cerró el sistema porque dejó de verse; ha vuelto.
            a.historial.append(Cambio(campo="estado", antes="resuelto", despues="nuevo"))
            a.estado = "nuevo"
            self._actualizado(a, antes)
        # Una fuente más débil no corrige a una más fuerte.
        if RANGO_CONFIANZA[n.confianza] >= RANGO_CONFIANZA[a.confianza]:
            cambios = [
                ("veredicto", antes.value, n.decision.veredicto.value),
                ("fecha_efecto", str(a.fecha_efecto or ""), str(n.fecha_efecto or "")),
                ("version_destino", a.version_destino or "", n.version_destino or ""),
                ("version_en_uso", a.version_en_uso or "", n.version_en_uso or ""),
                ("confianza", a.confianza, n.confianza),
            ]
            if n.clave.startswith("osv:"):
                cambios.append(("titulo", a.titulo, n.titulo))
                a.que_ha_pasado, a.recomendacion, a.evidencias = n.que_ha_pasado, n.recomendacion, n.evidencias
            reales = [Cambio(campo=c, antes=x, despues=y) for c, x, y in cambios if y and x != y]
            if reales:
                a.historial += reales
                a.decision, a.confianza = n.decision, n.confianza
                a.fecha_efecto = n.fecha_efecto or a.fecha_efecto
                a.version_destino, a.version_en_uso = n.version_destino or a.version_destino, n.version_en_uso
                if n.clave.startswith("osv:"):
                    a.titulo = n.titulo
                self._actualizado(a, antes)
        self.s.almacen.guardar_hallazgo(a)

    def _actualizado(self, h: Hallazgo, antes: Veredicto) -> None:
        h.actualizado_en, h.ejecucion_id = ahora(), self.e.id
        # Si empeora, vuelve a la bandeja aunque alguien lo hubiera cerrado.
        if h.decision.veredicto.peso > antes.peso and h.estado in ("resuelto", "no_aplica"):
            h.historial.append(Cambio(campo="estado", antes=h.estado, despues="nuevo"))
            h.estado = "nuevo"
        if h.id not in self.e.actualizados and h.id not in self.e.nuevos:
            self.e.actualizados.append(h.id)
        self.s.almacen.guardar_hallazgo(h)

    def _repasar_plazos(self) -> None:
        """El calendario avanza aunque la página no cambie: una retirada lejana acaba siendo urgente."""
        for h in self._catalogo.values():
            if (
                h.decision.tipo is not Tipo.FIN_SOPORTE
                or not h.fecha_efecto
                or h.clave.startswith("eol:")
                or h.estado in ("resuelto", "no_aplica")
                or h.decision.veredicto is Veredicto.DESCARTAR
            ):
                continue
            v, motivo, _ = _por_plazo((h.fecha_efecto - ahora().date()).days, self.p)
            antes = h.decision.veredicto
            # Solo sube: si se dejó como informativo por otra razón, la fecha no lo cambia.
            por_fecha = any("soporte termina" in m for m in h.decision.motivos)
            if v.peso > antes.peso and por_fecha:
                h.decision.veredicto = v
                h.decision.motivos.append(motivo)
                h.historial.append(Cambio(campo="veredicto", antes=antes.value, despues=v.value))
                self._actualizado(h, antes)

    def _cerrar(self, h: Hallazgo, motivo: str) -> None:
        h.historial.append(Cambio(campo="estado", antes=h.estado, despues=f"resuelto: {motivo}"))
        h.estado, h.actualizado_en = "resuelto", ahora()
        self.s.almacen.guardar_hallazgo(h)

    def _cerrar_superados(self, u: Uso, prefijo: str, vigentes: set[str]) -> None:
        """La fuente ya no da el problema (se actualizó la versión, por ejemplo): se cierra solo."""
        for h in self._catalogo.values():
            mismo = (h.app_id, h.tecnologia_id) == (u.app.id, u.tec.id) and h.clave.startswith(prefijo)
            if mismo and h.id not in vigentes and h.estado != "resuelto":
                self._cerrar(h, "la fuente ya no lo indica para la versión en uso")

    def _cerrar_retirados(self) -> None:
        # Se miran todas las aplicaciones: volver a borrador para editar no cierra nada.
        vivos = {(a.id, t.id) for a in self.s.almacen.aplicaciones() for t in a.tecnologias}
        for h in self._catalogo.values():
            if (h.app_id, h.tecnologia_id) not in vivos and h.estado != "resuelto":
                self._cerrar(h, "el componente ya no está en el inventario")

    # ---------- 8. Redactar ----------

    async def _redactar(self, u: Uso, h: Hallazgo) -> None:
        t = u.tec
        papel = t.funcion or t.funcion_publica or t.categoria or "sin función descrita"
        h.por_que_afecta = f"{h.componente} se usa para: {papel}."
        if not self.s.llm or h.decision.veredicto.peso < 2:
            return
        # Se queda en el Azure OpenAI propio: aquí sí puede ir contexto interno.
        contexto = {
            "componente": h.componente,
            "producto": t.nombre_publico,
            "version_en_uso": t.version or "desconocida",
            "papel_en_la_arquitectura": papel,
            "criticidad": t.criticidad,
            "veredicto": h.decision.veredicto.value,
            "motivos": h.decision.motivos,
            "que_ha_pasado": h.que_ha_pasado,
            "fecha_efecto": str(h.fecha_efecto or ""),
            "version_destino": h.version_destino or "",
            "citas": [e.cita for e in h.evidencias if e.cita],
        }
        try:
            r = await self.s.llm.redactar(json.dumps(contexto, ensure_ascii=False))
            h.por_que_afecta, h.recomendacion = r.por_que_afecta, r.recomendacion
        except ErrorLLM as ex:
            self._error(t, f"{ex}. Se usa el texto básico")


# ---------- 9. Entregar ----------


async def lanzar(s: Servicios, modo: Modo, lanzada_por: str = "programada", id: str | None = None) -> Ejecucion:
    from .entrega import entregar

    momento = ahora()
    e = Ejecucion(id=id or f"{momento:%Y%m%d-%H%M%S}-{modo}", modo=modo, inicio=momento, lanzada_por=lanzada_por)
    if modo == "completo" and not (s.llm and s.jev):
        raise ValueError("El modo completo necesita AZURE_OPENAI_ENDPOINT y TYPESAFE_API_KEY")
    if not s.almacen.bloquear(e.id):
        raise EnCurso("Ya hay una ejecución en marcha")
    s.almacen.guardar_ejecucion(e)
    try:
        flujo = Flujo(s, e)
        await flujo.ejecutar()
        m, p = e.metricas, flujo.p
        m.envios_bloqueados = flujo.guardian.bloqueados
        if s.jev:
            m.decisiones_jev, m.tokens_jev = s.jev.llamadas, s.jev.tokens
        if s.llm:
            m.busquedas, m.tokens_entrada, m.tokens_salida = s.llm.busquedas, s.llm.tokens_entrada, s.llm.tokens_salida
        m.coste_estimado = round(
            m.busquedas * p.precio_busqueda_1000 / 1000
            + (m.tokens_entrada * p.precio_llm_entrada_millon + m.tokens_salida * p.precio_llm_salida_millon) / 1e6
            + m.tokens_jev * p.precio_jev_millon / 1e6,
            4,
        )
        e.estado, e.fin = "con_errores" if e.errores else "correcta", ahora()
        await entregar(s, e)
    except Exception as ex:
        e.estado, e.fin = "fallida", ahora()
        e.errores.append(f"Ejecución interrumpida ({type(ex).__name__})")
        raise
    finally:
        s.almacen.guardar_ejecucion(e)
        s.almacen.desbloquear()
        # Línea estructurada: la alerta de Azure Monitor busca estos campos.
        log.info(
            json.dumps(
                {
                    "evento": "ejecucion",
                    "id": e.id,
                    "estado": e.estado,
                    "nuevos": len(e.nuevos),
                    "errores": len(e.errores),
                    "coste": e.metricas.coste_estimado,
                }
            )
        )
    return e

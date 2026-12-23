// Panel del Observatorio. Sin dependencias. Todo el texto se inserta como nodo de texto, nunca como HTML.

const ETIQUETAS = {
  obsoleto: "Obsoleto", cambio_necesario: "Cambio necesario", conviene_evaluar: "Conviene evaluar",
  informativo: "Informativo", fin_de_soporte: "Fin de soporte", vulnerabilidad: "Vulnerabilidad",
  cambio_incompatible: "Cambio incompatible", licencia_o_precio: "Licencia o precio", nueva_version: "Nueva versión",
  capacidad_nueva: "Capacidad nueva", alternativa: "Alternativa", confirmado: "Confirmado",
  probable: "Fuente secundaria", por_verificar: "Por verificar", nuevo: "Sin revisar", aceptado: "Lo haremos",
  mas_info: "Falta información", no_aplica: "No nos aplica", resuelto: "Resuelto", en_curso: "En curso",
  correcta: "Correcta", con_errores: "Con errores", fallida: "Fallida", diario: "Diaria", completo: "Completa",
};
const PROBABILIDADES = {
  trata_del_producto: "Trata de este producto", tipo: "Tipo de novedad", retirada: "Anuncia una retirada",
  exige_accion: "Exige actuar", afecta_funcion: "Toca la función que usáis", alternativa: "Puede sustituirlo con ventaja",
  manipulacion: "Intenta manipular a una IA",
};
const PESO = { obsoleto: 4, cambio_necesario: 3, conviene_evaluar: 2, informativo: 1 };
const CERRADOS = ["resuelto", "no_aplica"];
const $ = (id) => document.getElementById(id);
const vista = $("vista"), ficha = $("ficha");
const et = (x) => ETIQUETAS[x] ?? x;
let yo = {}, filtros = { app: "", veredicto: "", estado: "abiertos" };

// ---------- Utilidades ----------

function h(etiqueta, props = {}, ...hijos) {
  const e = document.createElement(etiqueta);
  for (const [k, v] of Object.entries(props ?? {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "style") Object.assign(e.style, v);
    else if (k in e && !["list", "form"].includes(k)) e[k] = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  e.append(...hijos.flat(9).filter((x) => x != null && x !== false));
  return e;
}
const enlace = (url, texto) =>
  /^https?:\/\//.test(url) ? h("a", { href: url, target: "_blank", rel: "noopener noreferrer" }, texto) : h("span", {}, texto);
const fecha = (x) => (x ? new Date(x.length === 10 ? x + "T00:00" : x).toLocaleDateString("es-ES", { day: "numeric", month: "short", year: "numeric" }) : "");
const hora = (x) => (x ? new Date(x).toLocaleString("es-ES", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "");
const dias = (x) => Math.round((new Date(x + "T00:00") - new Date().setHours(0, 0, 0, 0)) / 864e5);
const plazo = (x) => { const d = dias(x); return d === 0 ? "hoy" : d > 0 ? `en ${d} días` : `hace ${-d} días`; };
const plural = (n, uno, varios) => `${n} ${n === 1 ? uno : varios}`;

let reloj;
function avisar(texto) {
  $("mensaje").textContent = texto;
  clearTimeout(reloj);
  reloj = setTimeout(() => ($("mensaje").textContent = ""), 6000);
}

async function api(ruta, metodo = "GET", cuerpo) {
  const fichero = cuerpo instanceof FormData;
  const r = await fetch("/api" + ruta, {
    method: metodo,
    headers: { "X-Observatorio": "1", ...(cuerpo && !fichero ? { "Content-Type": "application/json" } : {}) },
    body: cuerpo && !fichero ? JSON.stringify(cuerpo) : cuerpo,
  });
  if (!r.ok) {
    const d = (await r.json().catch(() => ({}))).detail;
    throw new Error(typeof d === "string" ? d : Array.isArray(d) ? `Revisa «${d[0].loc.slice(1).join(" › ")}»: ${d[0].msg}` : "El servidor no ha respondido. Inténtalo de nuevo.");
  }
  return r.status === 204 ? null : r.json();
}

/** Botón que se desactiva mientras trabaja y muestra el error si falla. */
function accion(texto, hacer, clase = "") {
  return h("button", {
    type: "button", className: clase,
    onclick: async (ev) => {
      const b = ev.currentTarget;
      b.disabled = true;
      try { await hacer(); } catch (e) { avisar(e.message); } finally { b.disabled = false; }
    },
  }, texto);
}

const cabecera = (titulo, texto, ...acciones) =>
  h("div", { className: "cabecera" }, h("div", {}, h("h1", {}, titulo), texto && h("p", { className: "suave" }, texto)), h("div", { className: "fila" }, acciones));

// ---------- Hallazgos ----------

async function verHallazgos() {
  const [todos, apps] = await Promise.all([api("/hallazgos"), api("/aplicaciones")]);
  const abiertos = todos.filter((x) => !CERRADOS.includes(x.estado));
  const urgentes = abiertos.filter((x) => PESO[x.decision.veredicto] >= 3).length;
  const resumen = !abiertos.length ? "No hay hallazgos abiertos."
    : `${plural(abiertos.length, "hallazgo abierto", "hallazgos abiertos")}. ${urgentes ? plural(urgentes, "obliga a actuar.", "obligan a actuar.") : "Ninguno obliga a actuar."}`;
  if (!todos.length) {
    const aprobadas = apps.some((a) => a.estado === "aprobado");
    return [cabecera("Hallazgos"), h("div", { className: "vacio" },
      h("h2", {}, aprobadas ? "Todavía no hay hallazgos" : "Empieza por una arquitectura"),
      h("p", {}, aprobadas ? "Aparecerán aquí cuando una ejecución encuentre algo que afecte a tus componentes."
        : "Sube la documentación de una aplicación, revisa los componentes que se extraen y apruébalos. A partir de ahí se vigilan solos."),
      h("a", { className: "boton", href: aprobadas ? "#ejecuciones" : "#arquitecturas" }, aprobadas ? "Ir a ejecuciones" : "Añadir arquitectura"))];
  }
  const lista = h("div");
  const pintar = () => {
    const visibles = todos.filter((x) =>
      (!filtros.app || x.app_id === filtros.app) && (!filtros.veredicto || x.decision.veredicto === filtros.veredicto) &&
      (filtros.estado === "todos" || (filtros.estado === "abiertos" ? !CERRADOS.includes(x.estado) : x.estado === filtros.estado)));
    lista.replaceChildren(...[lineaPlazos(visibles), visibles.length ? h("ul", { className: "lista" }, visibles.map(filaHallazgo))
      : h("div", { className: "vacio" }, "Ningún hallazgo cumple estos filtros.")].filter(Boolean));
  };
  const selector = (nombre, clave, opciones) => h("select", {
    "aria-label": nombre, onchange: (e) => { filtros[clave] = e.target.value; pintar(); },
  }, opciones.map(([v, t]) => h("option", { value: v, selected: filtros[clave] === v }, t)));
  pintar();
  return [cabecera("Hallazgos", resumen),
    h("div", { className: "fila filtros" },
      selector("Estado", "estado", [["abiertos", "Abiertos"], ["todos", "Todos"], ...["nuevo", "aceptado", "mas_info", "no_aplica", "resuelto"].map((x) => [x, et(x)])]),
      selector("Veredicto", "veredicto", [["", "Cualquier veredicto"], ...Object.keys(PESO).map((x) => [x, et(x)])]),
      selector("Arquitectura", "app", [["", "Todas las arquitecturas"], ...apps.map((a) => [a.id, a.nombre])])),
    lista];
}

function filaHallazgo(x) {
  return h("li", {}, h("button", { type: "button", className: "hallazgo", onclick: () => abrirFicha(x) },
    h("span", { className: "veredicto " + x.decision.veredicto }, et(x.decision.veredicto)),
    h("span", {}, h("span", { className: "que" }, x.titulo),
      h("span", { className: "suave peque" }, `${x.app_nombre} → ${x.componente}`, x.decision.revisar && " · confirmar a mano", x.estado !== "nuevo" && ` · ${et(x.estado)}`)),
    h("span", { className: "plazo" }, x.fecha_efecto ? [fecha(x.fecha_efecto), h("br"), plazo(x.fecha_efecto)] : et(x.decision.tipo))));
}

/** Cuándo deja de funcionar cada cosa: tres meses atrás y dieciocho adelante. */
function lineaPlazos(hallazgos) {
  const ANTES = 90, DESPUES = 548, total = ANTES + DESPUES;
  const con = hallazgos.filter((x) => x.fecha_efecto && dias(x.fecha_efecto) >= -ANTES && dias(x.fecha_efecto) <= DESPUES);
  if (!con.length) return null;
  const pos = (d) => `${((d + ANTES) / total) * 100}%`;
  const meses = [];
  const m = new Date(); m.setDate(1); m.setMonth(m.getMonth() - 2);
  for (; ; m.setMonth(m.getMonth() + 3)) {
    const d = Math.round((m - Date.now()) / 864e5);
    if (d > DESPUES) break;
    if (d > -ANTES) meses.push(h("span", { className: "mes", style: { left: pos(d) } }, m.toLocaleDateString("es-ES", { month: "short", year: "2-digit" })));
  }
  return h("section", { className: "plazos", "aria-label": "Plazos" }, h("h2", {}, "Plazos"),
    h("p", { className: "suave peque" }, "Cuándo entra en vigor cada cambio. La línea vertical es hoy."),
    h("div", { className: "eje" }, meses, h("span", { className: "hoy", style: { left: pos(0) } }),
      con.map((x) => h("button", { type: "button", className: "punto " + x.decision.veredicto, style: { left: pos(dias(x.fecha_efecto)) },
        title: `${x.titulo} (${plazo(x.fecha_efecto)})`, "aria-label": `${x.titulo}, ${plazo(x.fecha_efecto)}`, onclick: () => abrirFicha(x) }))));
}

function abrirFicha(x) {
  const nota = h("textarea", { value: x.comentario, placeholder: "Motivo, responsable o número de tarea" });
  const guardar = async (estado) => {
    await api(`/hallazgos/${x.id}/valoracion`, "POST", { estado, comentario: nota.value });
    ficha.close();
    avisar(`Marcado como «${et(estado)}»`);
    await mostrar();
  };
  const probs = Object.entries(x.decision.probabilidades).filter(([k]) => PROBABILIDADES[k]);
  ficha.replaceChildren(h("div", { className: "dentro" },
    h("div", { className: "fila cierre" }, h("span", { className: "veredicto " + x.decision.veredicto }, h("strong", {}, et(x.decision.veredicto))),
      h("button", { type: "button", onclick: () => ficha.close() }, "Cerrar")),
    h("div", {}, h("h1", { id: "ficha-titulo" }, x.titulo),
      h("p", { className: "suave" }, `${x.app_nombre} → ${x.componente}${x.version_en_uso ? ` (${x.nombre_publico} ${x.version_en_uso})` : ""}`),
      h("p", { className: "suave" }, [et(x.decision.tipo), x.fecha_efecto && `${fecha(x.fecha_efecto)}, ${plazo(x.fecha_efecto)}`, x.version_destino && `versión de destino: ${x.version_destino}`].filter(Boolean).join(" · "))),
    h("p", {}, x.que_ha_pasado),
    x.por_que_afecta && h("div", {}, h("h3", {}, "Por qué afecta"), h("p", {}, x.por_que_afecta)),
    x.recomendacion && h("div", {}, h("h3", {}, "Qué hacer"), h("p", {}, x.recomendacion)),
    h("div", { className: "bloque" }, h("h3", {}, `Fuentes · ${et(x.confianza)}`),
      x.evidencias.map((e) => h("div", { style: { marginTop: "8px" } }, e.cita && h("blockquote", {}, e.cita), enlace(e.url, e.titulo || e.url), e.primaria && h("span", { className: "suave" }, " (fabricante)")))),
    h("details", { className: "bloque" }, h("summary", {}, "Cómo se ha decidido"),
      h("ul", {}, x.decision.motivos.map((m) => h("li", {}, m))),
      probs.length > 0 && h("div", { className: "barras" }, probs.map(([k, v]) => [h("span", {}, PROBABILIDADES[k]),
        h("span", { className: "barra" }, h("i", { style: { width: `${v * 100}%` } })), h("span", { className: "num" }, v.toFixed(2).replace(".", ","))]))),
    x.historial.length > 0 && h("details", { className: "bloque" }, h("summary", {}, `Historial (${x.historial.length})`),
      h("ul", {}, x.historial.map((c) => h("li", {}, `${hora(c.fecha)}: ${c.campo.replaceAll("_", " ")}, ${c.antes ? `de «${et(c.antes)}» a ` : ""}«${et(c.despues)}»`)))),
    yo.editor && h("div", { className: "bloque" }, h("label", {}, "Comentario", nota),
      h("div", { className: "fila", style: { marginTop: "10px" } }, ["aceptado", "mas_info", "no_aplica", "resuelto"].map((s) => {
        const b = accion(et(s), () => guardar(s), s === "aceptado" && x.estado === "nuevo" ? "principal" : "");
        b.setAttribute("aria-pressed", x.estado === s);
        return b;
      })))));
  ficha.showModal();
  ficha.scrollTop = 0;
}
ficha.addEventListener("click", (e) => { if (e.target === ficha) ficha.close(); });

// ---------- Arquitecturas ----------

async function verArquitecturas(id) {
  const apps = await api("/aplicaciones");
  if (id) {
    const a = apps.find((x) => x.id === id);
    if (a) return editarArquitectura(a);
  }
  const nombre = h("input", { placeholder: "Nombre de la aplicación", "aria-label": "Nombre de la aplicación", required: true, maxLength: 120 });
  return [
    cabecera("Arquitecturas", "Solo se vigila lo que está aprobado. Aprobar autoriza a buscar en Internet los nombres públicos de cada componente."),
    yo.editor && h("form", { className: "fila", style: { marginBottom: "16px" }, onsubmit: async (e) => {
      e.preventDefault();
      try { location.hash = "arquitecturas/" + (await api("/aplicaciones", "POST", { nombre: nombre.value })).id; } catch (x) { avisar(x.message); }
    } }, h("div", { style: { flex: "0 1 320px" } }, nombre), h("button", { className: "principal" }, "Añadir arquitectura")),
    apps.length ? h("ul", { className: "lista" }, apps.map((a) => h("li", {}, h("button", { type: "button", className: "hallazgo", onclick: () => (location.hash = "arquitecturas/" + a.id) },
      h("span", { className: "veredicto " + (a.estado === "aprobado" ? "" : "cambio_necesario") }, a.estado === "aprobado" ? "Vigilada" : "Sin aprobar"),
      h("span", { className: "que" }, a.nombre), h("span", { className: "plazo" }, plural(a.tecnologias.length, "componente", "componentes"))))))
      : h("div", { className: "vacio" }, "Añade la primera arquitectura para empezar."),
  ];
}

const lineas = (t) => t.split("\n").map((x) => x.trim()).filter(Boolean);
const campo = (texto, control, ayuda, ancho) => h("label", { className: ancho ? "ancho" : "" }, texto, ayuda && h("span", { className: "ayuda" }, " " + ayuda), control);

function editorComponente(t, quitar) {
  const c = {
    nombre_interno: h("input", { value: t.nombre_interno }), nombre_publico: h("input", { value: t.nombre_publico }),
    fabricante: h("input", { value: t.fabricante }), categoria: h("input", { value: t.categoria }),
    version: h("input", { value: t.version ?? "" }), funcion: h("textarea", { value: t.funcion }),
    funcion_publica: h("textarea", { value: t.funcion_publica, maxLength: 300 }),
    criticidad: h("select", {}, ["alta", "media", "baja"].map((x) => h("option", { value: x, selected: t.criticidad === x }, x))),
    terminos_busqueda: h("textarea", { value: t.terminos_busqueda.join("\n") }), dominios_oficiales: h("textarea", { value: t.dominios_oficiales.join("\n") }),
    feeds: h("textarea", { value: t.feeds.join("\n") }), paginas: h("textarea", { value: t.paginas.join("\n") }),
    endoflife: h("input", { value: t.endoflife ?? "" }), github: h("input", { value: t.github ?? "", placeholder: "propietario/repositorio" }),
    ecosistema: h("input", { value: t.osv?.ecosistema ?? "", placeholder: "PyPI, npm, Maven…" }), paquete: h("input", { value: t.osv?.paquete ?? "" }),
    vigilar: h("input", { type: "checkbox", checked: t.vigilar }),
  };
  const nodo = h("details", { className: "componente", open: !t.nombre_publico },
    h("summary", {}, h("strong", {}, t.nombre_publico || "Componente nuevo"), h("span", { className: "suave" }, ` ${t.version ?? (t.nombre_publico ? "sin versión" : "")} · criticidad ${t.criticidad}${t.vigilar ? "" : " · no se vigila"}`)),
    h("div", { className: "rejilla" },
      campo("Nombre en la arquitectura", c.nombre_interno, "No sale"), campo("Versión en uso", c.version, "No sale; se compara aquí"),
      campo("Qué hace aquí", c.funcion, "No sale", true), campo("Criticidad", c.criticidad), h("label", { className: "casilla" }, c.vigilar, "Vigilar este componente"),
      t.evidencia && h("div", { className: "ancho" }, h("h3", {}, `Encontrado en ${t.documento}`), h("blockquote", {}, t.evidencia)),
      h("div", { className: "sale ancho" }, h("h3", {}, "Esto sale a Internet"), h("div", { className: "rejilla" },
        campo("Nombre público", c.nombre_publico), campo("Fabricante", c.fabricante), campo("Categoría", c.categoria), h("span"),
        campo("Función genérica", c.funcion_publica, "En inglés, sin datos del cliente", true),
        campo("Búsquedas sugeridas", c.terminos_busqueda, "Una por línea"), campo("Dominios del fabricante", c.dominios_oficiales, "Uno por línea"),
        campo("Producto en endoflife.date", c.endoflife), campo("Repositorio de GitHub", c.github),
        campo("Ecosistema del paquete", c.ecosistema, "Para vulnerabilidades"), campo("Nombre del paquete", c.paquete),
        campo("Feeds RSS", c.feeds, "Uno por línea"), campo("Páginas que vigilar", c.paginas, "Una por línea"))),
      h("div", { className: "ancho" }, yo.editor && h("button", { type: "button", onclick: () => { quitar(); nodo.remove(); } }, "Quitar componente"))));
  const v = (k) => c[k].value.trim();
  const leer = () => ({
    ...t, id: t.id || v("nombre_publico").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 60) + "-" + Math.random().toString(36).slice(2, 6),
    nombre_interno: v("nombre_interno"), nombre_publico: v("nombre_publico"), fabricante: v("fabricante"), categoria: v("categoria"),
    version: v("version") || null, funcion: v("funcion"), funcion_publica: v("funcion_publica"), criticidad: c.criticidad.value,
    terminos_busqueda: lineas(v("terminos_busqueda")), dominios_oficiales: lineas(v("dominios_oficiales")), feeds: lineas(v("feeds")), paginas: lineas(v("paginas")),
    endoflife: v("endoflife") || null, github: v("github") || null, osv: v("ecosistema") && v("paquete") ? { ecosistema: v("ecosistema"), paquete: v("paquete") } : null,
    vigilar: c.vigilar.checked,
  });
  return { nodo, leer };
}

function editarArquitectura(a) {
  const editores = new Set();
  const cuerpo = h("div");
  const anadir = (t, arriba) => {
    const e = editorComponente(t, () => editores.delete(e));
    editores.add(e);
    arriba ? cuerpo.prepend(e.nodo) : cuerpo.append(e.nodo);
  };
  a.tecnologias.forEach((t) => anadir(t));
  const nombre = h("input", { value: a.nombre }), desc = h("textarea", { value: a.descripcion });
  const secretos = h("textarea", { value: a.terminos_confidenciales.join("\n") });
  const fichero = h("input", { type: "file", "aria-label": "Documento de arquitectura" });
  const guardar = () => api(`/aplicaciones/${a.id}`, "PUT", {
    nombre: nombre.value, descripcion: desc.value, terminos_confidenciales: lineas(secretos.value), tecnologias: [...editores].map((e) => e.leer()),
  });
  const procesando = a.documentos.some((d) => d.estado === "procesando");
  const editable = yo.editor && !procesando;
  if (procesando) setTimeout(() => location.hash === `#arquitecturas/${a.id}` && mostrar(), 4000);
  const vacio = { id: "", nombre_interno: "", nombre_publico: "", fabricante: "", categoria: "", version: null, funcion: "", funcion_publica: "", criticidad: "media", terminos_busqueda: [], dominios_oficiales: [], endoflife: null, osv: null, github: null, feeds: [], paginas: [], evidencia: "", documento: "", vigilar: true };
  return [
    h("p", { style: { marginBottom: "12px" } }, h("a", { href: "#arquitecturas" }, "Volver a arquitecturas")),
    cabecera(a.nombre, a.estado === "aprobado" ? `Vigilada. Aprobada por ${a.aprobado_por} el ${fecha(a.aprobado_en)}. Si la editas, habrá que aprobarla otra vez.` : "Sin aprobar: no se vigila hasta que revises y apruebes los componentes.",
      editable && [
        accion("Guardar", async () => { await guardar(); avisar("Guardada"); await mostrar(); }),
        accion("Guardar y aprobar", async () => { await guardar(); await api(`/aplicaciones/${a.id}/aprobar`, "POST"); avisar("Aprobada. Se vigilará en la próxima ejecución."); await mostrar(); }, "principal")]),
    h("section", { className: "tarjeta" }, h("h2", {}, "Documentación"),
      h("p", { className: "suave", style: { margin: "4px 0 12px" } }, "PDF, Word, Markdown, HTML, YAML, Bicep, Terraform, requirements.txt o package.json. Se guarda y se analiza dentro de tu Azure."),
      editable && h("div", { className: "fila" }, h("div", { style: { flex: "0 1 380px" } }, fichero), accion("Extraer componentes", async () => {
        if (!fichero.files[0]) throw new Error("Elige antes un documento");
        await guardar();
        const d = new FormData(); d.append("fichero", fichero.files[0]);
        await api(`/aplicaciones/${a.id}/documentos`, "POST", d); await mostrar();
      })),
      a.documentos.length > 0 && h("ul", {}, a.documentos.map((d) => h("li", {}, d.nombre, h("span", { className: d.estado === "error" ? "obsoleto" : "suave" }, ` · ${d.estado === "procesando" ? "extrayendo componentes…" : d.detalle}`))))),
    h("section", { className: "tarjeta" }, h("div", { className: "fila", style: { justifyContent: "space-between", marginBottom: "10px" } },
      h("h2", {}, `Componentes (${a.tecnologias.length})`), editable && h("button", { type: "button", onclick: () => anadir({ ...vacio }, true) }, "Añadir componente")), cuerpo),
    h("section", { className: "tarjeta" }, h("div", { className: "rejilla" }, campo("Nombre", nombre), h("span"),
      campo("Descripción", desc, "No sale"), campo("Términos que nunca deben salir", secretos, "Uno por línea: cliente, proyectos, sistemas")),
      editable && h("div", { style: { marginTop: "14px" } }, accion("Eliminar arquitectura", async () => {
        if (!confirm(`¿Eliminar «${a.nombre}»? Se pierde su inventario.`)) return;
        await api(`/aplicaciones/${a.id}`, "DELETE"); location.hash = "arquitecturas";
      }))),
  ];
}

// ---------- Ejecuciones ----------

async function verEjecuciones() {
  const lista = await api("/ejecuciones");
  if (lista.some((e) => e.estado === "en_curso")) setTimeout(() => location.hash === "#ejecuciones" && mostrar(), 5000);
  const lanzar = (modo) => async () => {
    await api("/ejecuciones", "POST", { modo });
    avisar("Lanzada. Aparecerá aquí en unos segundos.");
    setTimeout(() => location.hash === "#ejecuciones" && mostrar(), 3000);
  };
  return [
    cabecera("Ejecuciones", "La diaria consulta ciclos de vida, vulnerabilidades, lanzamientos, feeds y páginas vigiladas. La completa añade la búsqueda web.",
      yo.editor && yo.puede_ejecutar && [accion("Ejecutar diaria", lanzar("diario")), accion("Ejecutar completa", lanzar("completo"), "principal")]),
    !(yo.llm && yo.jev) && h("p", { className: "tarjeta" }, `Falta configurar ${[!yo.jev && "Jev", !yo.llm && "el modelo de Azure OpenAI"].filter(Boolean).join(" y ")}. Mientras tanto solo se comprueban ciclos de vida y vulnerabilidades.`),
    lista.length ? h("div", { className: "tabla" }, h("table", {},
      h("thead", {}, h("tr", {}, ["Inicio", "Tipo", "Resultado", "Nuevos", "Cambiados", "Páginas", "Coste", ""].map((t, i) => h("th", { className: i > 2 && i < 7 ? "num" : "" }, t)))),
      h("tbody", {}, lista.map((e) => h("tr", {}, h("td", {}, hora(e.inicio)), h("td", {}, et(e.modo)),
        h("td", {}, h("span", { className: e.estado === "fallida" ? "obsoleto" : e.estado === "con_errores" ? "cambio_necesario" : "" }, et(e.estado)),
          (e.errores.length + e.avisos.length) > 0 && h("details", {}, h("summary", { className: "peque" }, plural(e.errores.length + e.avisos.length, "comprobación pendiente", "comprobaciones pendientes")), h("ul", { className: "peque" }, [...e.errores, ...e.avisos].map((x) => h("li", {}, x))))),
        h("td", { className: "num" }, e.nuevos.length), h("td", { className: "num" }, e.actualizados.length), h("td", { className: "num" }, e.metricas.paginas_leidas),
        h("td", { className: "num" }, `${e.metricas.coste_estimado.toFixed(2).replace(".", ",")} $`),
        h("td", {}, e.informe && h("a", { href: `/api/informes/${e.id}`, target: "_blank" }, "Informe")))))))
      : h("div", { className: "vacio" }, "Todavía no se ha ejecutado nunca."),
  ];
}

// ---------- Parámetros ----------

async function verParametros() {
  const p = await api("/parametros");
  const numero = (o, k, min, max, paso = 1) => h("input", { type: "number", value: o[k], min, max, step: paso, disabled: !yo.editor, oninput: (e) => (o[k] = Number(e.target.value)) });
  const texto = (k) => h("textarea", { value: p[k].join("\n"), disabled: !yo.editor, oninput: (e) => (p[k] = lineas(e.target.value)) });
  const u = p.umbrales, um = (k) => numero(u, k, 0, 1, 0.01);
  return [
    cabecera("Parámetros", null, yo.editor && accion("Guardar parámetros", async () => { await api("/parametros", "PUT", p); avisar("Parámetros guardados. Se aplican en la próxima ejecución."); }, "principal")),
    h("section", { className: "tarjeta" }, h("h2", { style: { marginBottom: "12px" } }, "Plazos y límites"), h("div", { className: "rejilla" },
      campo("«Cambio necesario» si el soporte acaba en menos de (días)", numero(p, "dias_cambio_necesario", 1, 1500)),
      campo("«Conviene evaluar» si acaba en menos de (días)", numero(p, "dias_conviene_evaluar", 1, 2000)),
      campo("Antigüedad máxima de una novedad (días)", numero(p, "ventana_dias", 7, 730)),
      campo("Búsquedas por tecnología", numero(p, "max_busquedas_por_tecnologia", 1, 30)),
      campo("Páginas por tecnología", numero(p, "max_paginas_por_tecnologia", 1, 40)),
      campo("Páginas por ejecución", numero(p, "max_paginas_por_ejecucion", 1, 2000)))),
    h("section", { className: "tarjeta" }, h("h2", { style: { marginBottom: "12px" } }, "Confidencialidad"), h("div", { className: "rejilla" },
      campo("Términos que nunca deben salir", texto("terminos_confidenciales"), "Uno por línea, para todas las arquitecturas"),
      campo("Dominios que no se leen", texto("dominios_bloqueados"), "Uno por línea"),
      h("label", { className: "casilla ancho" }, h("input", { type: "checkbox", checked: p.enviar_versiones_fuera, disabled: !yo.editor, onchange: (e) => (p.enviar_versiones_fuera = e.target.checked) }), "Incluir la versión en uso en las búsquedas"))),
    h("details", { className: "tarjeta" }, h("summary", {}, "Umbrales de decisión"),
      h("p", { className: "suave", style: { margin: "8px 0 12px" } }, "Probabilidad mínima, entre 0 y 1. Antes de cambiarlos, mide el efecto con la evaluación."),
      h("div", { className: "rejilla" }, campo("Pasa la criba inicial", um("relevante")), campo("Trata de este producto", um("trata_del_producto")), campo("Anuncia una retirada", um("retirada")),
        campo("Exige actuar", um("exige_accion")), campo("Toca la función que usáis", um("afecta_funcion")), campo("Puede sustituirlo con ventaja", um("alternativa")),
        campo("La cita sostiene la afirmación", um("respaldo_cita")), campo("Es la misma novedad", um("misma_novedad")), campo("Intento de manipulación", um("manipulacion")), campo("Margen que pide revisión humana", um("zona_gris")))),
  ];
}

// ---------- Navegación ----------

const VISTAS = { hallazgos: verHallazgos, arquitecturas: verArquitecturas, ejecuciones: verEjecuciones, parametros: verParametros };
let turno = 0;
async function mostrar() {
  const mio = ++turno;
  const [nombre, id] = (location.hash.slice(1) || "hallazgos").split("/");
  document.querySelectorAll("nav a").forEach((a) => (a.hash === "#" + nombre ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  let nodos;
  try { nodos = await (VISTAS[nombre] ?? verHallazgos)(id); } catch (e) {
    nodos = [h("div", { className: "vacio" }, h("h2", {}, "No se ha podido cargar"), h("p", {}, e.message), h("button", { type: "button", onclick: mostrar }, "Reintentar"))];
  }
  if (mio === turno) vista.replaceChildren(...nodos.flat().filter(Boolean));
}
window.addEventListener("hashchange", () => { ficha.close(); window.scrollTo(0, 0); mostrar(); });

try {
  yo = await api("/yo");
  $("usuario").textContent = yo.nombre + (yo.editor ? "" : " (lectura)");
  if (yo.entorno !== "prod") $("entorno").textContent = `· ${yo.entorno}`;
  await mostrar();
} catch (e) {
  vista.replaceChildren(h("div", { className: "vacio" }, h("h2", {}, "No se ha podido entrar"), h("p", {}, e.message)));
}

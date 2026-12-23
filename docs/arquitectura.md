# Arquitectura

## Flujo

```mermaid
flowchart TD
  D[Documentación interna] -->|Azure OpenAI| I[Inventario en borrador]
  I -->|una persona lo aprueba| P[1 Planificar]
  P --> E[endoflife.date · OSV]
  P --> B[2 Descubrir: Web Search, GitHub, feeds, páginas]
  B --> F[3 Filtrar: Jev]
  F --> L[4 Leer: Playwright + citas literales]
  L --> J[5 Decidir: Jev + reglas]
  J --> V[6 Verificar: fuente del fabricante]
  E --> C[7 Comparar con el catálogo]
  V --> C
  C --> R[8 Redactar: Azure OpenAI]
  R --> S[9 Entregar: panel, informe y correo]
```

El mismo producto usado por varias aplicaciones se investiga una vez y se valora para cada componente.

## Qué viene del Agente de Eventos y qué cambia

| Agente de Eventos | Observatorio | Motivo |
|---|---|---|
| Secuencia de nueve pasos, catálogo e incrementalidad | Igual | Ya está probado |
| Clientes y directivos | Tecnologías y componentes | Es el nuevo objeto vigilado |
| Agente lector con Browser Automation | Playwright directo en el contenedor | Leer una página conocida no necesita un modelo que maneje el navegador. Evita el workspace en West Europe |
| Verificador con un modelo generativo | Citas literales, Jev y búsqueda en el dominio del fabricante | Se puede comprobar en código |
| Orquestación con Agent Framework | Python | El orden de los pasos es fijo; no hay agentes que coordinar |
| Azure DevOps | GitHub Actions con identidad administrada | El código va a GitHub |

## Qué dato va a dónde

| Destino | Recibe | No recibe |
|---|---|---|
| Azure OpenAI propio | Documentos, inventario y páginas públicas | |
| Web Search | Nombre público, fabricante, función genérica y búsquedas aprobadas | Documentos, nombres internos, versión en uso |
| Jev | Lo mismo que Web Search y fragmentos de webs públicas | Lo mismo que Web Search |
| OSV, endoflife.date, GitHub | Nombre del paquete o producto | Versión en uso: se compara en local |

Hay tres barreras: las consultas se componen en código solo con campos aprobados; el guardián (`guardian.py`) bloquea términos confidenciales, correos, IP y hosts internos; y aprobar un inventario ejecuta el guardián sobre todo lo que saldría.

La versión en uso se puede incluir en las búsquedas con un parámetro, desactivado por defecto.

## Decisión

Jev responde diez preguntas por página y componente en una sola llamada. La documentación de Jev avisa de varios límites, y el diseño los evita:

| Límite de Jev | Qué se hace |
|---|---|
| Falla con números y fechas | Los compara el código |
| Favorece la primera opción | El tipo de novedad se pregunta en los dos órdenes y se promedia |
| Pierde precisión con textos largos | Se envían los párrafos relevantes, hasta 9.000 caracteres |
| Una página puede intentar manipularlo | Hay una pregunta específica que obliga a revisión humana |
| Los umbrales dependen de la tarea | Se configuran en el panel y se miden con `observatorio evaluar` |

Reglas principales:

| Situación | Veredicto |
|---|---|
| El soporte ha terminado | Obsoleto |
| Termina en menos de 180 días, o sin fecha | Cambio necesario |
| Termina en menos de 540 días | Conviene evaluar |
| Vulnerabilidad grave en la versión en uso | Cambio necesario |
| Cambio incompatible, de licencia o de versión que obliga a actuar en la función usada | Cambio necesario |
| Alternativa con ventaja concreta y ya disponible | Conviene evaluar |
| La versión en uso queda fuera del rango afectado | Informativo |

Piden revisión humana: una probabilidad cerca del umbral, una fuente no oficial en algo que obliga a actuar, citas que no sostienen lo afirmado o una retirada sin fecha.

## Si algo falla

- **Jev o el modelo no responden:** el candidato queda pendiente para la siguiente ejecución y el informe lo dice.
- **Una fuente no responde:** se anota en «Lo que no se ha podido comprobar». No cuenta como «sin novedades».
- **La página no cambia, pero la fecha se acerca:** el veredicto sube solo.
- **Se actualiza la versión en el inventario:** los hallazgos de soporte y vulnerabilidades se cierran solos.

## Azure

| Recurso | Uso |
|---|---|
| Container Apps Jobs (2) | Ejecución diaria y completa |
| Container Apps + Static Web Apps | API y panel con Entra ID, sin App Registration |
| Azure OpenAI (Foundry) | `gpt-5-mini` con Web Search |
| Cosmos DB sin servidor y Storage | Inventario, catálogo, documentos e informes |
| Key Vault | Clave de Jev y URL de Power Automate |

Azure se usa sin claves. La excepción es Jev, que solo admite clave de API. GitHub no puede asignar roles, y el panel no puede leer secretos.

## Límites conocidos

- No lee webs que exijan inicio de sesión ni las que lo prohíben en `robots.txt`.
- No extrae texto de PDF escaneados ni de diagramas en imagen.
- El filtro de red comprueba la dirección antes de abrirla. No cubre un DNS que cambie entre la comprobación y la conexión, ni redirecciones de recursos secundarios. Para cerrarlo, limita la salida del entorno con un firewall.

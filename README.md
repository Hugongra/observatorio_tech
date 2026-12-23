# Observatorio tecnológico

Vigila Internet con la arquitectura de una aplicación como contexto y avisa cuando una novedad **deja obsoleto** un componente u **obliga a cambiarlo**. Sigue el patrón del Agente de Eventos y lo aplica a tecnologías.

Cada aviso dice qué ha pasado, a qué componente afecta, qué hacer, para cuándo y con qué cita literal de qué fuente.

## Verlo en dos minutos, sin credenciales

```bash
git clone https://github.com/Hugongra/observatorio_tech.git && cd observatorio_tech
python -m venv .venv && source .venv/bin/activate    # Python 3.12 o posterior
pip install -r requirements.lock && pip install -e ".[dev]"
observatorio demo      # datos ficticios
observatorio panel     # http://localhost:8000
```

## Usarlo de verdad en local

```bash
playwright install chromium
cp .env.example .env   # clave de Jev y endpoint de Azure OpenAI
az login               # o AZURE_OPENAI_API_KEY en .env
rm -rf datos           # quita los datos de la demostración
observatorio comprobar
observatorio importar config/arquitectura.ejemplo.yaml --aprobar
observatorio ejecutar --modo completo
```

Con Docker: `docker compose up --build`.

Sin Jev ni Azure OpenAI, el modo `diario` funciona igualmente con endoflife.date y OSV.

| Modo | Cuándo | Qué consulta |
|---|---|---|
| `diario` | Martes a sábado | Ciclos de vida, vulnerabilidades, lanzamientos de GitHub, feeds y páginas vigiladas |
| `completo` | Lunes | Lo anterior y la búsqueda web de cada tecnología |

## Cómo decide

| Quién | Qué hace |
|---|---|
| **Código** | Compara versiones y fechas, aplica la política y fija el veredicto (`observatorio/decision.py`) |
| **Jev** | Responde preguntas cerradas con probabilidades: ¿trata de este producto?, ¿anuncia una retirada?, ¿exige actuar? |
| **Playwright** | Abre la página en vivo; el buscador puede tener una copia antigua |
| **Azure OpenAI** | Busca, extrae citas y redacta. No decide |

Veredictos: **obsoleto**, **cambio necesario**, **conviene evaluar** e **informativo**. Solo interrumpen por correo los dos primeros, y solo si están confirmados. Los casos dudosos quedan marcados para que los confirme una persona.

El detalle está en [docs/arquitectura.md](docs/arquitectura.md).

El CI pasa los tests y construye las imágenes en cada cambio. El despliegue está desactivado hasta completar los pasos siguientes.

## Desplegar en Azure

1. Una persona con rol **Owner** ejecuta, una vez por entorno: `scripts/preparar.sh lab Hugongra/observatorio_tech`. Crea los recursos permanentes, los permisos y los secretos.
2. En GitHub, crea el entorno `lab` con las variables que muestra el script. Para `prod`, añade además revisores obligatorios.
3. Crea la variable de repositorio `DESPLIEGUE_ACTIVO` con el valor `true`.
4. Lanza el workflow **Desplegar** o haz push a `main`.
5. En el portal, abre la Static Web App > *Role management* e invita a cada persona con el rol `lector` o `editor` (máximo 25).

Para `prod`, repite los pasos 1 y 2 con `prod` y lanza **Desplegar** a mano.

### Correo con Power Automate

Crea un flujo con el disparador «Cuando se recibe una solicitud HTTP» y la acción «Enviar correo electrónico». Recibe estos campos: `asunto`, `cuerpo_html`, `informe_html`, `informe_nombre`, `modo`, `avisos` y `url_panel`. `preparar.sh` pide la URL y la guarda en Key Vault.

## Antes de usar datos de un cliente

- [ ] **Seguridad y Legal aprueban Jev.** Es un servicio externo (TypeSafe AI). Su documentación ofrece enrutado automático o solo Estados Unidos, sin región en la UE. El Observatorio solo le envía nombres públicos, una función genérica y texto de webs públicas.
- [ ] **Seguridad y Legal aprueban Web Search** con los términos vigentes de Microsoft. Las consultas salen del Data Protection Addendum.
- [ ] Los **términos confidenciales** (cliente, proyectos, sistemas) están en cada arquitectura.
- [ ] Alguien ha revisado el recuadro **«Esto sale a Internet»** de cada componente antes de aprobar.
- [ ] `observatorio evaluar` da un resultado aceptable con Jev. Los umbrales incluidos son un punto de partida, sin calibrar.

## Desarrollo

```bash
pytest && ruff check . && ruff format --check .
uv pip compile pyproject.toml --python-version 3.12 --python-platform linux -o requirements.lock   # actualizar versiones
```

Al subir de versión Playwright, cambia a la vez `pyproject.toml`, `requirements.lock` y `Dockerfile`; un test lo comprueba.

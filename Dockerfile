# Dos imágenes: `job` lleva Chromium; `panel` no lo necesita y arranca antes.
FROM mcr.microsoft.com/playwright/python:v1.63.0-noble AS job
WORKDIR /app
COPY requirements.lock pyproject.toml README.md ./
RUN pip install --no-cache-dir --break-system-packages -r requirements.lock
COPY observatorio ./observatorio
RUN pip install --no-cache-dir --break-system-packages --no-deps . \
 && mkdir -p /app/datos && chown pwuser:pwuser /app/datos
USER pwuser
ENTRYPOINT ["observatorio"]
CMD ["ejecutar", "--modo", "diario"]

FROM python:3.15-slim AS panel
WORKDIR /app
COPY requirements.lock pyproject.toml README.md ./
RUN pip install --no-cache-dir -r requirements.lock
COPY observatorio ./observatorio
COPY panel ./panel
RUN pip install --no-cache-dir --no-deps . \
 && useradd --uid 10001 app && mkdir -p /app/datos && chown app /app/datos
USER app
# Desplegado exige siempre inicio de sesión. Para uso local está compose.yaml.
ENV AUTH=swa
EXPOSE 8000
ENTRYPOINT ["observatorio"]
CMD ["panel", "--host", "0.0.0.0"]

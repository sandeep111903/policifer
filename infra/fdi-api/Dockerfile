# ARM64/AMD64 Production Container for Standalone FDI API (fdi_core)
# Uses python:3.12-slim (glibc) so psycopg[binary], cryptography, and temporalio
# install from prebuilt manylinux_aarch64 wheels in seconds without compiler bloat.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN groupadd --gid 10001 fdi && \
    useradd --uid 10001 --gid fdi --shell /usr/sbin/nologin --create-home fdi && \
    pip install --no-cache-dir \
      "fastapi>=0.115,<1.0" \
      "uvicorn[standard]>=0.30,<1.0" \
      "pydantic>=2.8,<3.0" \
      "pydantic-settings>=2.4,<3.0" \
      "psycopg[binary]>=3.2,<4.0" \
      "httpx>=0.27,<1.0" \
      "PyJWT[crypto]>=2.9,<3.0" \
      "defusedxml>=0.7.1,<1.0" \
      "pyyaml>=6.0,<7.0" \
      "boto3>=1.35,<2.0" \
      "temporalio>=1.7,<2.0"

COPY src/fdi_core /app/src/fdi_core
COPY infra/dmn-service/src/main/resources/neutral-health-ifrs.dmn /app/infra/dmn-service/src/main/resources/neutral-health-ifrs.dmn
COPY tests/fdi_core/golden_vectors/neutral_health_vectors.json /app/tests/fdi_core/golden_vectors/neutral_health_vectors.json

RUN chown -R fdi:fdi /app
USER fdi

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=5s --retries=6 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/fdi-core/v1/health/live', timeout=3)"]

CMD ["uvicorn", "--factory", "src.fdi_core.main:create_app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers"]

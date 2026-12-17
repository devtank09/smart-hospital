# Build context: repository root.  docker build -f agents/mcp_servers/Dockerfile .
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv

# Pinned dependencies (constraints exported from uv.lock: scripts/export_constraints.sh)
COPY constraints.txt /tmp/constraints.txt
COPY common /tmp/common
COPY agents/common /tmp/agents_common
RUN pip install -c /tmp/constraints.txt /tmp/common /tmp/agents_common && rm -rf /tmp/common /tmp/agents_common

COPY agents/mcp_servers/app ./app

RUN useradd --uid 10001 --no-create-home appuser
USER 10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s --start-period=20s CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health').status==200 else 1)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]

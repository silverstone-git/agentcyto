# BFF image: holds the LiteLLM master key, owns sessions/jobs/usage.
FROM python:3.12-slim

ARG APP_UID=1001
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY bff/requirements.txt ./
RUN pip install -r requirements.txt

COPY bff/app.py bff/db.py bff/kb.py bff/kb_mcp.py bff/oauth.py bff/pyq_mcp.py bff/pdf_mcp.py bff/econ_mcp.py bff/byok.py bff/gw.py bff/retrieval.py bff/websearch.py bff/handouts.py bff/admin_gate.py bff/pdf_admin.py bff/r2.py bff/tty_gate.py bff/attachments.py bff/modes.yaml ./
COPY scripts/kb_enrich.py ./scripts/
# stdlib-only parts of the PDF worker (store, RunPod client, pod manager, cleaners); the OCR runs in the pdfworker container
COPY pdfworker/__init__.py pdfworker/store.py pdfworker/runpod.py pdfworker/pods.py pdfworker/ocr.py ./pdfworker/
COPY ui/ ./ui/

RUN useradd --create-home --uid "${APP_UID}" app \
 && mkdir -p /state /workspaces \
 && chown -R app:app /state /workspaces /app

USER app
ENV CLI_WORKSPACE_DIR=/workspaces \
    AGENCYTO_DB=/state/agentcyto.db \
    GATEWAY_SESSION_DB=/gateway-state/sessions.db \
    AGENCYTO_MODES=/app/modes.yaml

EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]

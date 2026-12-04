# PDF -> Markdown worker (Chandra OCR 2 on a RunPod GPU). Holds no gateway key and no admin rights: it reads
# /pdfwork (queue + files, shared with the bff) and the RunPod key file (read-only). Untrusted PDFs are only
# parsed here. chandra-ocr without extras = the vLLM client only (no torch).
FROM python:3.12-slim

ARG APP_UID=1001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN pip install "chandra-ocr==0.3.0" "pypdfium2>=4.30"

WORKDIR /app
COPY pdfworker/*.py ./pdfworker/

RUN useradd --create-home --uid "${APP_UID}" app && mkdir -p /pdfwork && chown app:app /pdfwork
USER app
ENV PDFWORK=/pdfwork RUNPOD_KEY_FILE=/pdf-secrets/runpod.key HOME=/tmp
CMD ["python", "-m", "pdfworker", "run", "--poll", "10"]

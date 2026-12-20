# Outstagram dev MCP (outdev): see README.md. Root in the container only to hold secrets and drop to the runner.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends git openssh-client ripgrep gawk sed jq file curl ca-certificates gnupg poppler-utils \
      nodejs npm procps \
 && curl -fsSL https://packages.cloud.google.com/apt/doc/apt-key.gpg | gpg --dearmor -o /usr/share/keyrings/cloud.google.gpg \
 && echo "deb [signed-by=/usr/share/keyrings/cloud.google.gpg] https://packages.cloud.google.com/apt cloud-sdk main" \
      > /etc/apt/sources.list.d/google-cloud-sdk.list \
 && apt-get update && apt-get install -y --no-install-recommends google-cloud-cli \
 && npm install -g bun@1 && npm cache clean --force \
 && rm -rf /var/lib/apt/lists/* /usr/lib/google-cloud-sdk/bin/anthoscli /usr/lib/google-cloud-sdk/platform/bundledpythonunix
RUN pip install "fastapi==0.115.*" "uvicorn==0.32.*" "httpx==0.27.*" "pyjwt==2.*" "psycopg[binary]==3.2.*" "pymupdf>=1.24" "pillow>=10"
RUN groupadd -g 1001 ws && useradd -u 1500 -g 1001 -M -s /usr/sbin/nologin runner
# Browser tools: libraries and fonts (Indic, emoji) + Playwright. The browser itself is mounted from .devmcp/browsers (README).
RUN apt-get update && apt-get install -y --no-install-recommends libnss3 libnspr4 libatk1.0-0t64 libatk-bridge2.0-0t64 \
      libatspi2.0-0t64 libdbus-1-3 libcups2t64 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libxkbcommon0 libgbm1 \
      libasound2t64 libpango-1.0-0 libcairo2 libx11-6 libxcb1 libxext6 libglib2.0-0t64 \
      fonts-liberation fonts-noto-core fonts-noto-color-emoji \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /opt/pw && cd /opt/pw && npm init -y >/dev/null && npm install --no-audit --no-fund playwright@1.65.1 && npm cache clean --force
COPY outdev-ssh /usr/local/bin/outdev-ssh
RUN chmod 755 /usr/local/bin/outdev-ssh
WORKDIR /app
COPY browserd.mjs pw-hook.mjs /opt/pw/
COPY server.py ./
EXPOSE 8000
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--proxy-headers"]

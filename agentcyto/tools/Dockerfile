# agentcyto compute tools (Tier 1-2): SymPy/SciPy/Pint, ngspice, RDKit, Biopython, Matplotlib/schemdraw,
# KaTeX (via V8, mini-racer) and Typst. Runs with no network, read-only root, tmpfs /tmp (docker-compose.yml).
FROM python:3.12-slim

ARG APP_UID=1001
ARG TYPST_VERSION=0.13.1
ARG KATEX_VERSION=0.16.22
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ngspice ca-certificates curl xz-utils tini \
 && rm -rf /var/lib/apt/lists/*

RUN arch="$(uname -m)" \
 && curl -fsSL "https://github.com/typst/typst/releases/download/v${TYPST_VERSION}/typst-${arch}-unknown-linux-musl.tar.xz" \
    | tar -xJ -C /tmp \
 && mv /tmp/typst-*/typst /usr/local/bin/typst && rm -rf /tmp/typst-* \
 && mkdir -p /opt/katex \
 && curl -fsSL -o /opt/katex/katex.min.js "https://cdn.jsdelivr.net/npm/katex@${KATEX_VERSION}/dist/katex.min.js" \
 && typst --version

WORKDIR /app
COPY tools/requirements.txt ./
RUN pip install -r requirements.txt \
 && python -c "import sympy, scipy, rdkit, Bio, schemdraw, pint, py_mini_racer, matplotlib; print('imports ok')"

COPY tools/catalog.py tools/common.py tools/impl_math.py tools/impl_sci.py tools/impl_fig.py tools/worker.py tools/server.py ./
COPY tools/bench.json ./

# Matplotlib font cache built once; each call copies it into its temp dir (a read-only MPLCONFIGDIR = rebuild per call)
RUN MPLCONFIGDIR=/opt/mpl python -c "import matplotlib.pyplot" && chmod -R a+rX /opt/mpl
RUN useradd --create-home --uid "${APP_UID}" app
USER app
ENV TYPST_BIN=/usr/local/bin/typst KATEX_JS=/opt/katex/katex.min.js MPLCONFIGDIR=/tmp

EXPOSE 8000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

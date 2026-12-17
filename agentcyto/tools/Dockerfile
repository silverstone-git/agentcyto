# agentcyto compute tools (Tier 1-2): SymPy/SciPy/Pint, ngspice, RDKit, Biopython, Matplotlib/schemdraw,
# KaTeX (via V8, mini-racer), Typst and TeX Live for TikZ (tikz, circuitikz, tikz-feynman, pgfplots). Runs with no network, read-only root, tmpfs /tmp (docker-compose.yml).
FROM python:3.12-slim

ARG APP_UID=1001
ARG TYPST_VERSION=0.13.1
ARG KATEX_VERSION=0.16.22
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends ngspice ca-certificates curl xz-utils tini \
 && rm -rf /var/lib/apt/lists/*

# TeX for tikz_render: pdflatex/lualatex + TikZ, circuitikz, tikz-feynman (lualatex for its automatic layout),
# pgfplots; pdftocairo turns the PDF into SVG/PNG. The build fails if a package is missing.
RUN apt-get update \
 && apt-get install -y --no-install-recommends texlive-latex-base texlive-latex-recommended texlive-latex-extra \
      texlive-pictures texlive-science texlive-luatex texlive-fonts-recommended lmodern poppler-utils \
 && rm -rf /var/lib/apt/lists/* /usr/share/doc/texlive* /usr/share/texlive/texmf-dist/doc \
 && kpsewhich tikz.sty circuitikz.sty tikz-feynman.sty pgfplots.sty standalone.cls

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
# LuaTeX font cache built once into /opt/texmf-var (read-only at run time, like the Matplotlib cache).
COPY tools/tikz_warmup.tex /tmp/warm/
RUN mkdir -p /opt/texmf-var && export TEXMFVAR=/opt/texmf-var && cd /tmp/warm && { lualatex -interaction=nonstopmode -halt-on-error tikz_warmup.tex >/dev/null \
      || { grep -A3 "^!" tikz_warmup.log; tail -15 tikz_warmup.log; exit 1; }; } \
 && { pdflatex -interaction=nonstopmode -halt-on-error tikz_warmup.tex >/dev/null \
      || { grep -A3 "^!" tikz_warmup.log; exit 1; }; } && rm -rf /tmp/warm \
 && chmod -R a+rX /opt/texmf-var
RUN useradd --create-home --uid "${APP_UID}" app
USER app
ENV TYPST_BIN=/usr/local/bin/typst KATEX_JS=/opt/katex/katex.min.js MPLCONFIGDIR=/tmp TEXMFVAR=/opt/texmf-var

EXPOSE 8000
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

# Minimal runtime for the reading-assistant API (local demo, not production hardening).
FROM python:3.13-slim-bookworm AS deps

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        libreoffice-writer \
        libreoffice-impress \
        fonts-noto-cjk \
        tesseract-ocr \
        tesseract-ocr-chi-sim \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY pyproject.toml uv.lock ./
COPY tools/locked_deps.py tools/
RUN python tools/locked_deps.py constraints > constraints.txt \
    && python tools/locked_deps.py cpu > cpu.txt \
    && python tools/locked_deps.py runtime > runtime.txt \
    && python -m pip install --no-cache-dir --no-deps --only-binary=:all: \
        --index-url https://download.pytorch.org/whl/cpu -r cpu.txt \
    && python -m pip install --no-cache-dir --index-url https://pypi.org/simple \
        -c constraints.txt -r runtime.txt \
    && python -m pip check \
    && python -c "import markdown_it, torch, sentence_transformers; assert torch.version.cuda is None"

# Test inputs are mounted separately from a reviewed source snapshot.
FROM deps AS cpu-test
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
RUN python tools/locked_deps.py full > full.txt \
    && python -m pip install --no-cache-dir --index-url https://pypi.org/simple \
        -c constraints.txt -r full.txt \
    && python -m pip check \
    && node --version
WORKDIR /suite
CMD ["python", "-m", "pytest", "-p", "no:cacheprovider"]

FROM deps AS runtime
WORKDIR /app
COPY *.py ./
COPY routers/ ./routers/
COPY static/ ./static/

ENV FINRAG_HOST=0.0.0.0
ENV FINRAG_PORT=8001
ENV PYTHONUNBUFFERED=1
ENV HF_HOME=/cache/huggingface

EXPOSE 8001

CMD ["python", "main.py"]

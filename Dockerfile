# Minimal runtime for the reading-assistant API (local demo, not production hardening).
FROM python:3.13-slim-bookworm

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        libreoffice-writer \
        libreoffice-impress \
        fonts-noto-cjk \
        nodejs \
        tesseract-ocr \
        tesseract-ocr-chi-sim \
    && rm -rf /var/lib/apt/lists/*

# Install deps before copying app code so rebuilds stay faster when only .py changes.
# README 放在 pip 之后：改文档不会让依赖层失效（否则每次改 README 都要重装 4 分钟）。
COPY pyproject.toml ./
# CPU torch first: default PyPI torch pulls multi-GB CUDA wheels and can fail in slim images.
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir \
        torch \
        --index-url https://download.pytorch.org/whl/cpu \
    # Keep in sync with pyproject.toml runtime deps (API image; mcp CLI not required here).
    && pip install --no-cache-dir \
        "beautifulsoup4>=4.12.0" \
        "dbutils>=3.1" \
        "ebooklib>=0.18" \
        "fastapi[standard]>=0.142.2" \
        "langchain>=1.0" \
        "langchain-chroma>=1.1.0" \
        "langchain-core>=1.6.7" \
        "langchain-huggingface>=1.2.2" \
        "langchain-openai>=1.0" \
        "langchain-text-splitters>=1.0" \
        "langgraph>=1.0" \
        "limits[redis]>=5.8" \
        "openai>=3.24.0" \
        "pwdlib[argon2]>=0.4" \
        "pyjwt>=2.15" \
        "pymupdf>=1.28.2" \
        "pytesseract>=0.3.13" \
        "pymysql>=1.1" \
        "python-dotenv>=1.2.4" \
        "rank-bm25>=0.2.2" \
        "sentence-transformers>=3.0.0,<4" \
        "transformers>=4.44,<5"

# 测试依赖单独一层：只多几 MB，`docker compose exec api pytest -q` 开箱可用。
RUN pip install --no-cache-dir "pytest>=8"

COPY . .

ENV FINRAG_HOST=0.0.0.0
ENV FINRAG_PORT=8001
ENV PYTHONUNBUFFERED=1
ENV HF_HOME=/cache/huggingface

EXPOSE 8001

CMD ["python", "main.py"]

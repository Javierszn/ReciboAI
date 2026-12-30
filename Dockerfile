FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/app/AppData
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src/ src/
RUN python -m pip install --no-cache-dir . \
    && groupadd --gid 10001 reciboai \
    && useradd --uid 10001 --gid 10001 --no-create-home reciboai \
    && install -d -m 0700 -o reciboai -g reciboai /app/AppData

USER reciboai
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=4s --start-period=30s \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/health', timeout=3).close()"]
CMD ["reciboai", "--host", "0.0.0.0"]

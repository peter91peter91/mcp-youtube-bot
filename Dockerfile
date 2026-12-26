FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    YTPOST_DATA_DIR=/data

COPY pyproject.toml requirements.txt README.md ./
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir .

VOLUME ["/data"]
EXPOSE 8765

CMD ["ytpost-mcp", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8765"]

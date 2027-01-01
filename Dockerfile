FROM python:3.12-slim

LABEL io.modelcontextprotocol.server.name="io.github.peter91peter91/mcp-youtube-bot" \
      org.opencontainers.image.source="https://github.com/peter91peter91/mcp-youtube-bot" \
      org.opencontainers.image.description="YouTube MCP (@mcp_youtube_bot) — Zero-Zapier YouTube Intelligence + Telegram Autoposter MCP Server (23 tools)" \
      org.opencontainers.image.licenses="MIT"

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MCP_YOUTUBE_DATA_DIR=/data

COPY pyproject.toml requirements.txt README.md ./
COPY src ./src

RUN pip install --no-cache-dir --upgrade pip && pip install --no-cache-dir .

VOLUME ["/data"]
EXPOSE 8765

ENTRYPOINT ["mcp-youtube-bot"]
CMD ["--transport", "stdio"]

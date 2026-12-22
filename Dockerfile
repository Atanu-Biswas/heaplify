FROM python:3.14-slim

# Pango and fonts for the PDF report (WeasyPrint)
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY stock_research ./stock_research
RUN pip install --no-cache-dir -e . \
    && useradd --create-home app \
    && mkdir -p virtual_filesystem \
    && chown -R app virtual_filesystem

USER app
ENV PYTHONUNBUFFERED=1 API_HOST=0.0.0.0 API_PORT=8000
EXPOSE 8000
CMD ["python", "-m", "stock_research.api"]

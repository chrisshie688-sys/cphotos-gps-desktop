FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends libimage-exiftool-perl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md ./
COPY cphotos_gps ./cphotos_gps
RUN pip install --no-cache-dir .

ENTRYPOINT ["python3", "-m", "cphotos_gps"]
CMD ["--config", "/app/data/config-nas.json", "serve"]

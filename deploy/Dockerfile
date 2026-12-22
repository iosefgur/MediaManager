# API and job runner for the NAS (QNAP TS-253D: x86-64 without AVX, 4 GB of RAM).
# Build from the repository root:  docker build -f deploy/Dockerfile -t mm-api .
# Every package here is a portable wheel or comes from Debian, so no instruction needs AVX.

FROM python:3.12-slim-bookworm AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
COPY backend/pyproject.toml /tmp/pyproject.toml
# Install the dependency list of pyproject.toml without installing the project itself.
RUN python -c "import tomllib; print('\n'.join(tomllib.load(open('/tmp/pyproject.toml','rb'))['project']['dependencies']))" > /tmp/requirements.txt \
 && /opt/venv/bin/pip install -r /tmp/requirements.txt

FROM python:3.12-slim-bookworm
# libvips and ffmpeg (poster frames and metadata of videos) from Debian: baseline x86-64 builds that pick
# their CPU code at run time, so neither needs AVX. curl is not needed: the health check uses Python.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libvips42 ffmpeg \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin mm \
 && mkdir /data && chown mm:mm /data
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
COPY backend/ /app/backend/
COPY db/migrations/*.sql /app/db/migrations/
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    MALLOC_ARENA_MAX=2 VIPS_CONCURRENCY=2 \
    MM_LIBRARY_ROOT=/library MM_DATA_DIR=/data \
    MM_FFMPEG=/usr/bin/ffmpeg MM_FFPROBE=/usr/bin/ffprobe
USER mm
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/api/v1/health', timeout=4)"]
CMD ["python", "-m", "backend.core.cli", "serve"]

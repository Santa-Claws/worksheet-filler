FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/shared/python:/app/services/worker TMPDIR=/data/tmp
RUN apt-get update && apt-get install -y --no-install-recommends libreoffice-writer bubblewrap util-linux fonts-liberation fonts-dejavu-core && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home app && mkdir -p /data/tmp && chown -R app:app /data && chmod 700 /data /data/tmp
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY shared/python ./shared/python
COPY services/worker ./services/worker
USER app
CMD ["python", "-m", "app.main"]

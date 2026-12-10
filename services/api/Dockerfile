FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/shared/python:/app/services/api TMPDIR=/data/tmp
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates && rm -rf /var/lib/apt/lists/* \
    && useradd --system --uid 10001 --create-home app && mkdir -p /data/tmp && chown -R app:app /data && chmod 700 /data /data/tmp
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY shared/python ./shared/python
COPY services/api ./services/api
USER app
EXPOSE 8080
CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080"]

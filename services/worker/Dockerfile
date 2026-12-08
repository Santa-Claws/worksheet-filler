FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app/shared/python:/app/services/worker
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/* && useradd --system --create-home app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY shared/python ./shared/python
COPY services/worker ./services/worker
USER app
CMD ["python", "-m", "app.main"]

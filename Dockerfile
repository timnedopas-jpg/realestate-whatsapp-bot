FROM python:3.12-slim
WORKDIR /app

# Dependencies first: this layer is reused from cache while only the code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY tools ./tools

# Do not run as root inside the container.
RUN useradd --create-home appuser && mkdir -p /data && chown appuser /data
USER appuser

ENV DB_PATH=/data/bot.db
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

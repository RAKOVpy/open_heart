FROM python:3.13-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/data BIND_HOST=0.0.0.0
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && mkdir -p /data && chown 10001:10001 /data
COPY server.py export.py reset.py index.html style.css main.js open-heart-2027.ics ./
COPY assets/ ./assets/
COPY templates/ ./templates/
USER 10001:10001
EXPOSE 8080
CMD ["python", "server.py"]

FROM python:3.13-alpine
RUN apk add --no-cache ffmpeg
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py stations.json ./
USER nobody
EXPOSE 8100
HEALTHCHECK --interval=60s --timeout=5s CMD wget -qO- http://127.0.0.1:8100/health || exit 1
CMD ["python", "-u", "app.py"]

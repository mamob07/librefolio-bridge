FROM python:3.12-slim

WORKDIR /app
COPY bridge.py /app/bridge.py

RUN useradd --system --no-create-home bridge
USER bridge

EXPOSE 6050
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:6050/healthz', timeout=4)"

CMD ["python3", "/app/bridge.py"]

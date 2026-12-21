# ---------- Stufe 1: Agents für Linux, Windows & macOS bauen
FROM golang:1.26-alpine AS agents
WORKDIR /src
COPY agent/ .
COPY VERSION /VERSION
RUN mkdir -p /out && V=$(cat /VERSION) && \
    for t in linux/amd64 linux/arm64 windows/amd64 darwin/amd64 darwin/arm64; do \
      os=${t%/*}; arch=${t#*/}; ext=""; [ "$os" = windows ] && ext=.exe; \
      CGO_ENABLED=0 GOOS=$os GOARCH=$arch go build -trimpath -ldflags "-s -w -X main.Version=$V" -o /out/bbs-agent-$os-$arch$ext . ; \
    done

# ---------- Stufe 2: Server
FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Europe/Berlin \
    BBS_DATA_DIR=/data BBS_DOWNLOADS=/app/downloads
RUN apt-get update && apt-get install -y --no-install-recommends tzdata && rm -rf /var/lib/apt/lists/* \
 && useradd -r -u 1000 -d /app bbs
WORKDIR /app
COPY server/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server/app ./app
COPY VERSION CHANGELOG.md ./
COPY --from=agents /out ./downloads
RUN mkdir -p /data && chown -R bbs:bbs /data /app
USER bbs
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/healthz')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 TZ=Asia/Shanghai

RUN (sed -i "s@deb.debian.org@mirrors.aliyun.com@g" /etc/apt/sources.list 2>/dev/null || true) && \
    (sed -i "s@deb.debian.org@mirrors.aliyun.com@g; s@security.debian.org@mirrors.aliyun.com@g" /etc/apt/sources.list.d/debian.sources 2>/dev/null || true) && \
    apt-get update && apt-get install -y --no-install-recommends tzdata ca-certificates && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements-server.txt /app/requirements-server.txt
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple -r /app/requirements-server.txt grpcio-tools

COPY . /app/
RUN python -m grpc_tools.protoc -I proto --python_out=proto proto/net.proto || true

RUN mkdir -p /app/data /app/logs

EXPOSE 25565 25566

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 CMD python -c "import os,urllib.request;urllib.request.urlopen(\"http://127.0.0.1:%s/\" % os.environ.get(\"HTTP_PORT\",\"25565\"))" || exit 1

CMD ["python", "main.py"]
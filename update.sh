#!/usr/bin/env bash
# 服务器一键更新：拉代码 -> 重建镜像 -> 重启容器
#
# 用法（在服务器上，仓库根目录）：
#   bash update.sh              # 常规更新
#   CLEAN=1 bash update.sh      # 额外清掉仓库里已删除的旧文件（不动 data/logs/.env）
#   BRANCH=dev bash update.sh   # 换分支
#
# 前提：本文件所在目录就是 git 仓库根，且已有 .env（首次从 .env.example 复制并改好）。
set -euo pipefail

cd "$(dirname "$0")"
BRANCH="${BRANCH:-main}"
STAMP="$(date +%Y%m%d-%H%M%S)"

echo "==> 0/5 检查 .env"
if [ ! -f .env ]; then
  echo "!! 缺少 .env，先执行： cp .env.example .env  然后编辑端口/域名/密码" >&2
  exit 1
fi
BK="${HOME}/ofps.env.${STAMP}"
cp -a .env "$BK"
echo "    已备份 .env -> $BK"

echo "==> 1/5 记录当前版本"
OLD="$(git rev-parse --short HEAD 2>/dev/null || echo none)"
echo "    当前 ${OLD}"

echo "==> 2/5 拉取 origin/${BRANCH}"
git fetch origin "$BRANCH"
git reset --hard "origin/${BRANCH}"

if [ "${CLEAN:-0}" = "1" ]; then
  echo "==> 2.5 清理未跟踪文件（保留 data/ logs/ .env）"
  git clean -fd -e data -e logs -e .env -e '*.log' || true
fi

# .env 是这台机器的部署配置（端口/域名/后台密码），无论仓库里有没有它，
# 拉完代码都用备份覆盖回去，避免被模板默认值（PUBLIC_IP=0.0.0.0 等）冲掉。
cp -a "$BK" .env
echo "    已还原 .env（来自备份）"
NEW="$(git rev-parse --short HEAD)"
echo "    更新到 ${NEW}"

echo "==> 3/5 重建镜像并重启（代码是 COPY 进镜像的，restart 不够）"
docker compose up -d --build

echo "==> 4/5 等待容器起来"
sleep 5
docker compose ps

echo "==> 5/5 端口自检（端口取自 .env）"
HTTP_PORT="$(grep -E '^HTTP_PORT=' .env | tail -1 | cut -d= -f2 | tr -d ' ' || true)"
ADMIN_PORT="$(grep -E '^ADMIN_PORT=' .env | tail -1 | cut -d= -f2 | tr -d ' ' || true)"
curl -fsS -o /dev/null -w "    dispatch ${HTTP_PORT:-25565} -> %{http_code}\n" "http://127.0.0.1:${HTTP_PORT:-25565}/" || true
curl -fsS -o /dev/null -w "    admin    ${ADMIN_PORT:-8081} -> %{http_code}\n" "http://127.0.0.1:${ADMIN_PORT:-8081}/shop/list" || true

echo "==> 完成：${OLD} -> ${NEW}"
echo "    回滚： git reset --hard ${OLD} && docker compose up -d --build"
echo "    .env 备份： ${BK}"

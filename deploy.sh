#!/usr/bin/env bash
# 小企业财务记账系统 —— Ubuntu 一键部署脚本
set -euo pipefail

cd "$(dirname "$0")"

GREEN='\033[0;32m'; RED='\033[0;31m'; YELLOW='\033[1;33m'; NC='\033[0m'
info() { echo -e "${GREEN}[部署]${NC} $1"; }
warn() { echo -e "${YELLOW}[警告]${NC} $1"; }
err()  { echo -e "${RED}[错误]${NC} $1"; }

diagnose_docker_hub_ipv6() {
  command -v curl >/dev/null 2>&1 || return 0
  if curl -4 -fsS --connect-timeout 8 --max-time 15 https://registry-1.docker.io/v2/ >/dev/null 2>&1; then
    return 0
  fi
  local v4_rc=$?
  if curl -6 -fsS --connect-timeout 8 --max-time 15 https://registry-1.docker.io/v2/ >/dev/null 2>&1; then
    return 0
  fi
  local v6_rc=$?
  if [ "$v4_rc" = "22" ] && [ "$v6_rc" != "22" ]; then
    warn "检测到 Docker Hub IPv4 可达但 IPv6 访问异常,本地构建拉取 node/python 基础镜像可能失败。"
    warn "建议优先使用 GHCR 预构建镜像;若必须本地构建,请在服务器网络层临时禁用 Docker 到 Docker Hub 的 IPv6 或配置可审计的 IPv4 优先策略后重试。"
  fi
}

# 1. 检查 Docker
if ! command -v docker >/dev/null 2>&1; then
  err "未检测到 Docker。请先安装:curl -fsSL https://get.docker.com | sh"
  exit 1
fi

# 兼容 docker compose 插件 与 docker-compose 独立版
if docker compose version >/dev/null 2>&1; then
  DC="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  DC="docker-compose"
else
  err "未检测到 docker compose,请安装 Docker Compose 插件。"
  exit 1
fi
info "使用:$DC"

# 2. 准备 .env
if [ ! -f .env ]; then
  cp .env.example .env
  # 自动生成随机数据库密码(用临时文件改写,兼容 GNU/BSD sed)
  RAND_PWD=$(openssl rand -hex 16 2>/dev/null || date +%s%N | shasum -a 256 | head -c 32)
  awk -v pwd="$RAND_PWD" \
    '/^POSTGRES_PASSWORD=/{print "POSTGRES_PASSWORD=" pwd; next} {print}' \
    .env > .env.tmp && mv .env.tmp .env
  info "已生成 .env(数据库密码已随机化)。可编辑后重新运行。"
else
  info "已存在 .env,沿用现有配置。"
fi

# 已有部署统一由持久安全状态机处理；禁止绕过原生备份/隔离恢复门槛。
if [ -f .deployed_sha ]; then
  err "已有部署请使用 ./upgrade.sh --release vX.Y.Z --check / --start。"
  exit 1
fi
VERIFIED_INSTALL=0
if [ -n "${CW_VERIFIED_INSTALL_PLAN:-}" ]; then
  python3 - "$CW_VERIFIED_INSTALL_PLAN" <<'PYINSTALL'
import json,os,subprocess,sys
from pathlib import Path
p=Path(sys.argv[1])
if p.is_symlink() or p.stat().st_mode&0o077:raise SystemExit('首次安装计划须为受限普通文件')
d=json.loads(p.read_text());head=subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip()
if not d.get('isolated_five_workers_restart') or d.get('commit')!=head:raise SystemExit('首次安装固定身份/隔离门槛不符')
for component,image in d['images'].items():
 v=json.loads(subprocess.check_output(['docker','image','inspect',image['config']]))[0]
 if v['Id']!=image['config'] or v['Config'].get('Labels',{}).get('org.opencontainers.image.revision')!=head:raise SystemExit('首次安装缓存镜像身份不符')
PYINSTALL
  VERIFIED_INSTALL=1
fi
[ "$VERIFIED_INSTALL" = "1" ] || { err "首次安装请使用固定RELEASE的install.sh，先完成隔离验证。"; exit 1; }

# 优先使用当前提交的不可混淆镜像标签。正式 Release 使用 vX.Y.Z，
# 其他提交使用 CI 的 sha-XXXXXXX。已固定的旧镜像不得冒充本次源码部署。
HEAD_SHA="$(git -c "safe.directory=$(pwd)" rev-parse HEAD 2>/dev/null || true)"
if [ -z "$HEAD_SHA" ]; then
  err "无法确定仓库提交，不能安全固定镜像；请在 CW2.0 Git 仓库中部署。"
  exit 1
fi
export CW_BUILD_COMMIT="$HEAD_SHA"
if [ -n "$HEAD_SHA" ]; then
  IMAGE_TAG="sha-${HEAD_SHA:0:7}"
  if [ -f VERSION ]; then
    RELEASE_TAG="v$(cat VERSION)"
    TAG_SHA="$(git -c "safe.directory=$(pwd)" rev-parse -q --verify "refs/tags/${RELEASE_TAG}^{commit}" 2>/dev/null || true)"
    if [ -z "$TAG_SHA" ] && [ "${ALLOW_UNRELEASED_BUILD:-0}" != "1" ]; then
      # 版本提交可能早于标签被本机取到；只补取该不可变标签，不改变工作分支。
      timeout 30 git -c "safe.directory=$(pwd)" fetch --quiet --no-tags origin \
        "refs/tags/${RELEASE_TAG}:refs/tags/${RELEASE_TAG}" >/dev/null 2>&1 || true
      TAG_SHA="$(git -c "safe.directory=$(pwd)" rev-parse -q --verify "refs/tags/${RELEASE_TAG}^{commit}" 2>/dev/null || true)"
    fi
    if [ "$TAG_SHA" = "$HEAD_SHA" ]; then
      IMAGE_TAG="$RELEASE_TAG"
    elif [ "${ALLOW_UNRELEASED_BUILD:-0}" != "1" ]; then
      err "当前提交尚无匹配的 ${RELEASE_TAG} 发布标签；请等待自动版本提交/CI/镜像/Release完成后同步仓库。"
      err "隔离开发测试才可显式使用 ALLOW_UNRELEASED_BUILD=1，正式升级不应部署中间源码提交。"
      exit 1
    fi
  fi
  for service in BACKEND FRONTEND; do
    variable="${service}_IMAGE"
    expected="ghcr.io/lsgoodlionel/cw2-${service,,}:${IMAGE_TAG}"
    if [ "$VERIFIED_INSTALL" = "1" ]; then
      expected="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["images"][sys.argv[2]]["ref"])' "$CW_VERIFIED_INSTALL_PLAN" "${service,,}")"
    fi
    explicit="${!variable:-}"
    pinned="$(grep -E "^${variable}=" .env | tail -1 | cut -d= -f2- || true)"
    if [ -n "$explicit" ] && [ "$explicit" != "$expected" ]; then
      err "${variable} 环境变量与当前提交不符，请移除该覆盖后重试。"
      exit 1
    fi
    if [ "$VERIFIED_INSTALL" != "1" ] && [ -n "$pinned" ] && [[ ! "$pinned" =~ ^ghcr\.io/lsgoodlionel/cw2-${service,,}:(sha-[0-9a-f]{7}|v[0-9]+\.[0-9]+\.[0-9]+)$ ]]; then
      err "${variable} 为非本仓库管理的镜像，已停止自动升级。"
      exit 1
    fi
    export "${variable}=${expected}"
  done
fi

command -v python3 >/dev/null 2>&1 || { err "缺少 python3,无法验证数据库认证。"; exit 1; }
python3 scripts/check-db-auth.py || { err "数据库预检失败,未切换应用容器。"; exit 1; }

# 保存旧容器镜像。仅对已有服务回退,不触及数据库卷。
OLD_BACKEND_ID=""; OLD_FRONTEND_ID=""
BACKEND_CID="$($DC ps -q backend 2>/dev/null || true)"
FRONTEND_CID="$($DC ps -q frontend 2>/dev/null || true)"
[ -z "$BACKEND_CID" ] || OLD_BACKEND_ID="$(docker inspect --format '{{.Image}}' "$BACKEND_CID" 2>/dev/null || true)"
[ -z "$FRONTEND_CID" ] || OLD_FRONTEND_ID="$(docker inspect --format '{{.Image}}' "$FRONTEND_CID" 2>/dev/null || true)"
if [ -n "$OLD_BACKEND_ID" ] && [ -n "$OLD_FRONTEND_ID" ]; then
  docker tag "$OLD_BACKEND_ID" cw2-backend:pre-deploy-local
  docker tag "$OLD_FRONTEND_ID" cw2-frontend:pre-deploy-local
fi
DB_CID="$($DC ps -q db 2>/dev/null || true)"
UP_ARGS=(up -d)
[ -z "$DB_CID" ] || UP_ARGS=(up -d --no-deps)
RAW_PORT=$(grep -E '^HTTP_PORT=' .env | cut -d= -f2 || echo 8080)
RAW_PORT=${RAW_PORT:-8080}
PORT="${RAW_PORT##*:}"          # 支持 127.0.0.1:18080 等回环绑定

rollback() {
  [ -n "$OLD_BACKEND_ID" ] && [ -n "$OLD_FRONTEND_ID" ] || return 0
  warn "部署验证失败,恢复升级前的前后端镜像。"
  BACKEND_IMAGE=cw2-backend:pre-deploy-local FRONTEND_IMAGE=cw2-frontend:pre-deploy-local \
    $DC up -d --no-deps --force-recreate --no-build backend frontend || true
  local i
  for i in $(seq 1 18); do
    if curl -fsS --max-time 5 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
      warn "旧版服务已恢复健康; .deployed_sha 保持原值。"
      return 0
    fi
    sleep 2
  done
  err "旧版服务未恢复健康,请检查备份与后端日志。"
}

# 3. 仅使用已由固定发布元数据和隔离运行核验的本地镜像，禁止隐式构建。
$DC up -d --no-build --pull never backend frontend || { rollback; exit 1; }

# 4. 健康检查
info "等待服务就绪..."
for i in $(seq 1 30); do
  if curl -fsS --max-time 5 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then break; fi
  sleep 2
done
if ! curl -fsS --max-time 5 "http://127.0.0.1:${PORT}/api/health" >/dev/null 2>&1; then
  rollback
  err "健康检查超时,部署记录未更新。请查看后端日志。"
  exit 1
fi

BACKEND_CID="$($DC ps -q backend)"; FRONTEND_CID="$($DC ps -q frontend)"
BACKEND_RUNNING="$(docker inspect --format '{{.Image}}' "$BACKEND_CID")"
FRONTEND_RUNNING="$(docker inspect --format '{{.Image}}' "$FRONTEND_CID")"
mapfile -t IMAGE_REFS < <($DC config --format json | python3 -c 'import json,sys; s=json.load(sys.stdin)["services"]; print(s["backend"]["image"]); print(s["frontend"]["image"])')
BACKEND_EXPECTED="$(docker image inspect --format '{{.Id}}' "${IMAGE_REFS[0]}")"
FRONTEND_EXPECTED="$(docker image inspect --format '{{.Id}}' "${IMAGE_REFS[1]}")"
if [ "$BACKEND_RUNNING" != "$BACKEND_EXPECTED" ] || [ "$FRONTEND_RUNNING" != "$FRONTEND_EXPECTED" ]; then
  rollback
  err "运行镜像与目标镜像不一致,部署记录未更新。"
  exit 1
fi
EXPECTED_VERSION="$(cat VERSION)"
EXPECTED_RELEASED="$(python3 -c 'import json; print(json.load(open("frontend/public/version.json"))["released"])')"
if [ "$(docker exec "$BACKEND_CID" python -c 'from app.version import APP_VERSION; print(APP_VERSION)' 2>/dev/null)" != "$EXPECTED_VERSION" ] || \
   ! docker exec "$FRONTEND_CID" grep -q "适用系统版本 v${EXPECTED_VERSION}" /usr/share/nginx/html/manual.html; then
  rollback
  err "容器版本与仓库 VERSION 不一致,部署记录未更新。"
  exit 1
fi
if [ "$(docker exec "$BACKEND_CID" python -c 'from app.version import build_commit; print(build_commit())')" != "$HEAD_SHA" ] || \
   [ "$(docker exec "$BACKEND_CID" python -c 'from app.version import RELEASE_DATE; print(RELEASE_DATE)')" != "$EXPECTED_RELEASED" ] || \
   ! docker exec "$FRONTEND_CID" sh -c 'cat /usr/share/nginx/html/build-info.json' | \
      python3 -c 'import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get("build_commit")==sys.argv[1] and d.get("version")==sys.argv[2] and d.get("released")==sys.argv[3] else 1)' "$HEAD_SHA" "$EXPECTED_VERSION" "$EXPECTED_RELEASED"; then
  rollback
  err "前后端构建提交与仓库不一致,部署记录未更新。"
  exit 1
fi
# 仅在健康、镜像 ID 和版本均验证通过后写入固定标签。之后单独运行
# docker compose 也会继续使用本次验证过的镜像，而非回退到 latest。
if ! python3 scripts/pin-compose-images.py .env "$BACKEND_IMAGE" "$FRONTEND_IMAGE"; then
  err "服务已健康，但镜像固定配置写入失败；请先核对 .env 再执行 Compose。"
  exit 1
fi
if [ -n "$HEAD_SHA" ]; then
  printf '%s\n' "$HEAD_SHA" > .deployed_sha.tmp
  mv .deployed_sha.tmp .deployed_sha
fi
info "✅ 部署成功!访问:http://<服务器IP>:${PORT}"

#!/usr/bin/env bash
# CW2.0 固定发布首次安装。已有部署由 scripts/safe-upgrade.py 接管。
# 先准备 Python3.12+/Git/curl/GNU timeout/Docker Compose 与PG基础镜像。
# RELEASE=vX.Y.Z APP_DIR=/opt/cw2 DEPLOY_MODE=saas CW_ALLOW_PRERELEASE=1 bash install.sh
# 新装默认HTTP_PORT=127.0.0.1:8080，关闭访客注册；不隐式下载系统依赖或本地构建。
set -euo pipefail
umask 077

REPO_SLUG="lsgoodlionel/CW2.0"
REPO_URL="${REPO_URL:-https://github.com/${REPO_SLUG}.git}"
APP_DIR="${APP_DIR:-$HOME/CW2.0}"

GREEN='\033[0;32m'; RED='\033[0;31m'; YELLOW='\033[1;33m'; NC='\033[0m'
info() { echo -e "${GREEN}[部署]${NC} $1"; }
warn() { echo -e "${YELLOW}[警告]${NC} $1"; }
err()  { echo -e "${RED}[错误]${NC} $1"; }

# ---------- sudo ----------
SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  if command -v sudo >/dev/null 2>&1; then SUDO="sudo"
  else err "当前非 root 且无 sudo,请用 root 运行或先安装 sudo。"; exit 1; fi
  if ! sudo -n true >/dev/null 2>&1 && [ ! -t 0 ]; then
    err "当前为非交互终端且 sudo 需要密码,无法安全继续。请使用交互终端运行,例如 ssh -t <host> 'curl -fsSL https://raw.githubusercontent.com/${REPO_SLUG}/main/install.sh | bash',或先在服务器交互登录后执行脚本。"
    exit 1
  fi
fi

GT=""; command -v timeout >/dev/null 2>&1 && GT="timeout 120"
[ -n "$GT" ] || { err "需要GNU timeout以限定网络及部署等待时间。"; exit 1; }

# docker compose(自动 sudo 兜底,兼容插件版与独立版)
dc() {
  local s=""; docker info >/dev/null 2>&1 || s="$SUDO"
  if docker compose version >/dev/null 2>&1; then $s docker compose "$@"
  else $s docker-compose "$@"; fi
}

# ---------- 依赖:git / docker / compose ----------
install_prereqs() {
  local missing=0 tool
  for tool in curl git python3 docker; do
    if ! command -v "$tool" >/dev/null 2>&1; then err "缺少基础运行工具 $tool，请按官方说明安装后重试。"; missing=1; fi
  done
  [ "$missing" = "0" ] || return 1
  docker compose version >/dev/null 2>&1 || { err "需要 Docker Compose 插件。"; return 1; }
}

# ---------- 定位已部署目录(用于识别升级) ----------
repo_git() {
  local dir="$1"; shift
  if git -c "safe.directory=$dir" -C "$dir" rev-parse HEAD >/dev/null 2>&1; then
    $GT git -c "safe.directory=$dir" -C "$dir" "$@"
  else
    $SUDO $GT git -c "safe.directory=$dir" -C "$dir" "$@"
  fi
}
_is_our_repo() {
  [ -n "$1" ] && [ -f "$1/docker-compose.yml" ] && [ -d "$1/.git" ] && \
    repo_git "$1" remote get-url origin 2>/dev/null | grep -q "$REPO_SLUG"
}
_find_repo_dir() {
  _is_our_repo "$APP_DIR" && { echo "$APP_DIR"; return 0; }
  _is_our_repo "$PWD" && { echo "$PWD"; return 0; }
  local sd; sd="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
  _is_our_repo "$sd" && { echo "$sd"; return 0; }
  # 运行中的 compose 栈配置路径(最可靠)
  local json cf d
  json="$(dc ls --all --format json 2>/dev/null || true)"
  if [ -n "$json" ]; then
    for cf in $(echo "$json" | grep -o '"ConfigFiles":"[^"]*"' | sed 's/.*:"//; s/"$//' | tr ',' ' '); do
      d="$(dirname "$cf")"; _is_our_repo "$d" && { echo "$d"; return 0; }
    done
  fi
  local c
  for c in "$HOME/CW2.0" "$HOME/cw" /opt/cw2 /opt/CW2 /root/CW2 /srv/CW2; do
    _is_our_repo "$c" && { echo "$c"; return 0; }
  done
  return 1
}

# ---------- .env 参数透传 ----------
set_env() {
  local key="$1" val="$2"
  grep -v "^${key}=" .env > .env.tmp 2>/dev/null || true
  printf '%s=%s\n' "$key" "$val" >> .env.tmp
  mv .env.tmp .env
}
warn_existing_env_ignored() {
  local key="$1"
  [ "${!key+x}" = "x" ] || return 0
  warn "检测到已有 .env,忽略外部 ${key} 参数；如需修改,请先编辑部署目录 .env 后重新运行升级。"
}
apply_env_overrides() {
  local fresh=0
  if [ ! -f .env ]; then
    cp .env.example .env
    set_env POSTGRES_PASSWORD "$(python3 -c 'import secrets;print(secrets.token_hex(24))')"
    fresh=1
  fi
  if [ "$fresh" = "0" ]; then
    warn_existing_env_ignored HTTP_PORT
    warn_existing_env_ignored POSTGRES_USER
    warn_existing_env_ignored POSTGRES_PASSWORD
    warn_existing_env_ignored POSTGRES_DB
    warn_existing_env_ignored DEPLOY_MODE
    warn_existing_env_ignored ALLOW_SELF_REGISTRATION
    warn_existing_env_ignored ADMIN_PASSWORD
    warn_existing_env_ignored PIP_INDEX_URL
    return 0
  fi
  [ -n "${HTTP_PORT:-}" ] && { set_env HTTP_PORT "$HTTP_PORT"; info "对外端口:$HTTP_PORT"; }
  [ -n "${POSTGRES_USER:-}" ] && set_env POSTGRES_USER "$POSTGRES_USER"
  [ -n "${POSTGRES_PASSWORD:-}" ] && set_env POSTGRES_PASSWORD "$POSTGRES_PASSWORD"
  [ -n "${POSTGRES_DB:-}" ] && set_env POSTGRES_DB "$POSTGRES_DB"
  if [ -n "${DEPLOY_MODE:-}" ]; then
    set_env DEPLOY_MODE "$DEPLOY_MODE"; info "部署模式:$DEPLOY_MODE"
    # SaaS 首次安装默认不预置管理员(首登页面自设);升级不动已有 ADMIN_PASSWORD
    if [ "$DEPLOY_MODE" = "saas" ] && [ "$fresh" = "1" ] && [ -z "${ADMIN_PASSWORD+x}" ]; then
      set_env ADMIN_PASSWORD ""
      info "SaaS:未预置管理员,请在首次访问时于页面设置超级管理员。"
    fi
  fi
  [ -n "${ALLOW_SELF_REGISTRATION:-}" ] && set_env ALLOW_SELF_REGISTRATION "$ALLOW_SELF_REGISTRATION"
  [ "${ADMIN_PASSWORD+x}" = "x" ] && set_env ADMIN_PASSWORD "${ADMIN_PASSWORD}"
  [ -n "${PIP_INDEX_URL:-}" ] && set_env PIP_INDEX_URL "$PIP_INDEX_URL"
  return 0            # 避免末行条件为假使函数返回非零,叠加 set -e 导致脚本提前退出
}

run_deploy() {
  if docker info >/dev/null 2>&1; then bash deploy.sh; else $SUDO env CW_VERIFIED_INSTALL_PLAN="${CW_VERIFIED_INSTALL_PLAN:-}" bash deploy.sh; fi
}

# ---------- 升级 ----------
do_upgrade() {
  local dir="$1"
  err "已有部署请在 $dir 使用固定发布安全升级：./upgrade.sh --release vX.Y.Z --check，再 --start。首次先 --init 登记本机/项目/卷。"
  return 1
}

# ---------- 首次安装 ----------
do_install() {
  [ -n "${RELEASE:-}" ] && [[ "$RELEASE" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { err "首次安装请指定固定 RELEASE=vX.Y.Z；禁止直接安装移动main。"; return 1; }
  info "有界核验官方代码源与可选同提交镜像源 ..."
  local source before result best="" best_ms="" started elapsed
  before="$( $GT git ls-remote "$REPO_URL" "refs/tags/$RELEASE" 2>/dev/null)"
  [ -n "$before" ] || { err "固定标签不存在或官方源不可用。"; return 1; }
  # 候选仅由部署人显式提供；同标签对象严格一致才择快，不写入生产Git默认源。
  for source in "$REPO_URL" ${CW_GIT_CANDIDATES:-}; do
    started="$(python3 -c 'import time;print(time.monotonic())')"
    result="$( $GT git ls-remote "$source" "refs/tags/$RELEASE" 2>/dev/null || true)"
    elapsed="$(python3 -c 'import time,sys;print(int((time.monotonic()-float(sys.argv[1]))*1000))' "$started")"
    if [ "$result" = "$before" ] && { [ -z "$best_ms" ] || [ "$elapsed" -lt "$best_ms" ]; }; then best="$source"; best_ms="$elapsed"; fi
  done
  [ -n "$best" ] || { err "没有通过固定标签核验的代码源。"; return 1; }
  $GT git clone --branch "$RELEASE" --depth 1 "$best" "$APP_DIR" || { err "固定版本获取失败；保留现场。"; return 1; }
  cd "$APP_DIR"
  git remote set-url origin "$REPO_URL"
  apply_env_overrides
  set_env HTTP_PORT "${HTTP_PORT:-127.0.0.1:8080}"
  set_env AUTH_SECRET "$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
  chmod 600 .env
  local prerelease_args=()
  [ "${CW_ALLOW_PRERELEASE:-0}" != "1" ] || prerelease_args=(--allow-prerelease)
  python3 scripts/safe-upgrade.py --prepare-install --release "$RELEASE" --app-dir "$APP_DIR" --project "${COMPOSE_PROJECT_NAME:-cw2}" "${prerelease_args[@]}"
  export CW_VERIFIED_INSTALL_PLAN="$APP_DIR/backups/install-verified.json"
  run_deploy
  info "固定发布首次安装完成；公网反代、负责人开户与业务签收另行验收。"
}

# ---------- 主流程 ----------
install_prereqs
FOUND="$(_find_repo_dir || true)"
if [ -n "$FOUND" ]; then
  do_upgrade "$FOUND"
else
  do_install
fi

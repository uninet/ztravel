#!/usr/bin/env bash
#
# deploy.sh · ztravel 生产部署脚本（用于腾讯云轻量服务器）
#
# 前置：已把本 ztravel 目录整体传到服务器某路径（如 /opt/ztravel），再执行：
#   bash /opt/ztravel/deploy.sh            # 交互确认后部署
#   bash /opt/ztravel/deploy.sh --yes      # 跳过确认（自动化/CI 用）
#   --write-caddyfile                      # 允许用仓库模板覆盖已存在的 /etc/caddy/Caddyfile（默认不覆盖）
#
# 设计要点（安全优先）：
#   1) 绝不复用本地开发 .env（含 macOS 路径 + DSH_AUTH_DISABLED=true）。
#      本脚本基于本地 .env 中的 DEEPSEEK_* 派生一份「生产 .env」，并强制：
#         DSH_AUTH_DISABLED=false   # 鉴权必须开启
#         DSH_LOG_FORMAT=json
#         DSH_PERMISSION_MODE=read-only
#      容器路径(DH_HOME/DSH_WORKSPACE/TRAVEL_SKILL_ROOT/TRAVEL_PATCH)由
#      docker-compose.yml 的 environment: 覆盖，生产 .env 不写本地路径。
#   2) DSH_API_TOKEN 若未提供则随机生成强令牌（openssl rand -hex 24）。
#   3) DEEPSEEK_API_KEY 缺失则报错退出（必填）。
#   4) compose 用 env_file: .env —— 我们直接把生产 .env 写入 .env（服务器副本，不影响本地开发）。
#
# Docker 安装多源容错：Debian 原生 docker.io → 腾讯云 Docker CE 镜像 → 官方脚本。
#
set -euo pipefail
export LC_ALL=C LANGUAGE=C LANG=C

APP_DIR="${ZT_DIR:-/opt/ztravel}"
[[ -d "$APP_DIR" ]] || { echo "ERROR: $APP_DIR 不存在，请先 scp 本目录到服务器" >&2; exit 1; }
cd "$APP_DIR"

ROTATE_TOKEN=0
ASSUME_YES=0
WRITE_CADDYFILE=0
for arg in "$@"; do
  case "$arg" in
    --yes) ASSUME_YES=1 ;;
    --rotate-token) ROTATE_TOKEN=1 ;;
    --write-caddyfile) WRITE_CADDYFILE=1 ;;
    *) echo "未知参数：$arg（可用：--yes --rotate-token --write-caddyfile）" >&2; exit 2 ;;
  esac
done

if [[ "$ASSUME_YES" -ne 1 ]]; then
  read -r -p "将在 $APP_DIR 安装 Docker 并部署 ztravel(8000)，继续? [yes/No] " ans
  [[ "$ans" == "yes" ]] || { echo "已取消"; exit 0; }
fi

ensure_compose() {
  if docker compose version >/dev/null 2>&1; then
    echo "✅ docker compose 插件已就绪"
    return 0
  fi
  echo "安装 docker compose 插件..."
  if apt-get install -y docker-compose-plugin 2>/dev/null && docker compose version >/dev/null 2>&1; then
    echo "✅ docker-compose-plugin 安装成功"; return 0
  fi
  if apt-get install -y docker-compose 2>/dev/null && docker compose version >/dev/null 2>&1; then
    echo "✅ docker-compose 安装成功"; return 0
  fi
  # 最后：从 GitHub 下载 compose v2 二进制
  echo "尝试从 GitHub 下载 compose 二进制..."
  local ARCH; ARCH=$(uname -m)
  case "$ARCH" in x86_64) ARCH=amd64;; aarch64) ARCH=arm64;; esac
  local VER; VER=$(curl -fsSL https://api.github.com/repos/docker/compose/releases/latest 2>/dev/null | grep -o '"tag_name": *"[^"]*"' | head -1 | sed 's/.*"v//;s/"//')
  if [[ -n "$VER" ]]; then
    mkdir -p /usr/local/lib/docker/cli-plugins
    if curl -fsSL "https://github.com/docker/compose/releases/download/v${VER}/docker-compose-linux-${ARCH}" -o /usr/local/lib/docker/cli-plugins/docker-compose 2>/dev/null; then
      chmod +x /usr/local/lib/docker/cli-plugins/docker-compose
      docker compose version >/dev/null 2>&1 && { echo "✅ compose 二进制安装成功"; return 0; }
    fi
  fi
  echo "⚠️ docker compose 未能安装（部署将无法使用 docker compose）"
  return 1
}

install_docker() {
  if command -v docker >/dev/null 2>&1; then
    echo "Docker 已存在: $(docker --version)"
    ensure_compose
    return 0
  fi
  # 清理可能残留的坏源，避免毒化后续 apt
  rm -f /etc/apt/sources.list.d/docker.list 2>/dev/null

  echo "Docker 未安装，尝试安装..."

  # 方法1：Debian 原生 docker.io（Debian 镜像源可达，无需外部密钥，最稳）
  echo "尝试 Debian 原生 docker.io..."
  apt-get update -y
  if apt-get install -y docker.io 2>/dev/null && command -v docker >/dev/null 2>&1; then
    echo "✅ docker.io 安装成功"
    ensure_compose
    return 0
  fi

  # 方法2：腾讯云 Docker CE 镜像（需外部密钥，signed-by 显式指定）
  echo "⚠️ docker.io 失败，尝试腾讯云镜像..."
  install -m 0755 -d /etc/apt/keyrings
  if curl -fsSL --retry 3 https://mirrors.cloud.tencent.com/docker-ce/linux/debian/gpg -o /etc/apt/keyrings/docker.asc 2>/dev/null; then
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://mirrors.cloud.tencent.com/docker-ce/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list
    if apt-get update -y 2>/dev/null && apt-get install -y docker-ce docker-ce-cli containerd.io 2>/dev/null && command -v docker >/dev/null 2>&1; then
      echo "✅ 腾讯云镜像安装成功"
      ensure_compose
      rm -f /etc/apt/sources.list.d/docker.list
      return 0
    fi
    rm -f /etc/apt/keyrings/docker.asc /etc/apt/sources.list.d/docker.list
  fi

  # 方法3：官方脚本
  echo "⚠️ 腾讯云镜像失败，尝试官方脚本..."
  if curl -fsSL --retry 3 https://get.docker.com 2>/dev/null | sh 2>/dev/null && command -v docker >/dev/null 2>&1; then
    echo "✅ 官方脚本安装成功"
    ensure_compose
    return 0
  fi

  echo "❌ Docker 安装失败，请手动安装后重试"
  return 1
}

echo "==> [1/6] 检查/安装 Docker"
install_docker || exit 1
systemctl enable --now docker 2>/dev/null || service docker start 2>/dev/null || true
sleep 2
if ! docker info >/dev/null 2>&1; then
  echo "❌ Docker 守护进程未运行" >&2
  exit 1
fi

# 配置 Docker Hub 镜像加速器（腾讯云/DaoCloud）：国内直连 Docker Hub 常超时
echo "==> 配置 Docker 镜像加速器"
mkdir -p /etc/docker
if ! grep -q "registry-mirrors" /etc/docker/daemon.json 2>/dev/null; then
  cat > /etc/docker/daemon.json <<'JSON'
{
  "registry-mirrors": ["https://mirror.ccs.tencentyun.com", "https://docker.m.daocloud.io"]
}
JSON
  systemctl restart docker 2>/dev/null || service docker restart 2>/dev/null || true
  sleep 3
  echo "已写入 /etc/docker/daemon.json 并重启 Docker"
  docker info >/dev/null 2>&1 || { echo "⚠️ 重启后 Docker 仍不可用"; }
fi

echo "==> [2/6] 生成生产 .env（强制鉴权开启，剥离本地路径）"
# 只用「显式解析」读既有 .env，不 source：避免特殊字符/宿主环境变量干扰
# 导致 DSH_API_TOKEN 被意外重置（重置会让已配置的客户端全部 401）。
read_env() { [[ -f .env ]] && sed -n "s/^$1=//p" .env | tail -1; }
OLD_TOKEN="$(read_env DSH_API_TOKEN)"
OLD_KEY="$(read_env DEEPSEEK_API_KEY)"
OLD_BASE="$(read_env DEEPSEEK_BASE_URL)"
OLD_MODEL="$(read_env DSH_MODEL)"
OLD_WEB_SEARCH="$(read_env DSH_WEB_SEARCH_AVAILABLE)"

TOKEN_SRC="继承既有"
if [[ "$ROTATE_TOKEN" -eq 1 ]]; then
  # 显式轮换：旧令牌已经进过部署输出（历史版本会把完整令牌 echo 出来），
  # 属于已泄露凭据，必须换新。换新之后，所有配着旧令牌的客户端会全部 401，
  # 所以轮换与「在客户端写入新令牌」必须同批完成。
  DSH_API_TOKEN="$(openssl rand -hex 24)"
  TOKEN_SRC="轮换生成"
elif [[ -z "${DSH_API_TOKEN:-}" ]]; then
  DSH_API_TOKEN="$OLD_TOKEN"
  [[ -n "$DSH_API_TOKEN" ]] || { DSH_API_TOKEN="$(openssl rand -hex 24)"; TOKEN_SRC="新生成"; }
else
  TOKEN_SRC="外部传入"
fi
if [[ -z "${DEEPSEEK_API_KEY:-}" ]]; then
  DEEPSEEK_API_KEY="$OLD_KEY"
fi
if [[ -z "${DEEPSEEK_API_KEY:-}" ]]; then
  echo "ERROR: 未找到 DEEPSEEK_API_KEY，请通过环境变量提供或写入 .env" >&2
  exit 1
fi
DEEPSEEK_BASE_URL="${DEEPSEEK_BASE_URL:-${OLD_BASE:-https://api.deepseek.com}}"
# 模型 ID 与端点必须成对：按端点域名派生默认模型，避免「SiliconFlow 端点 + 官方模型 ID」。
case "$DEEPSEEK_BASE_URL" in
  *siliconflow*) DERIVED_MODEL="deepseek-ai/DeepSeek-V4-Flash" ;;
  *api.deepseek.com*) DERIVED_MODEL="deepseek-v4-flash" ;;
  *) DERIVED_MODEL="deepseek-v4-flash" ;;
esac
DSH_MODEL="${DSH_MODEL:-${OLD_MODEL:-$DERIVED_MODEL}}"
# Preserve (or explicitly pass) the web-verification switch across redeploys.
DSH_WEB_SEARCH_AVAILABLE="${DSH_WEB_SEARCH_AVAILABLE:-${OLD_WEB_SEARCH:-false}}"

# 拒绝含空白/换行/引号等字符的凭据，防止写 .env 时破坏格式
safe_env_value() {
  local name="$1" value="$2"
  case "$value" in
    *[[:space:]]*|*'"'*|*'`'*|*'$'*|*'\'*)
      echo "ERROR: $name 含有空白或特殊字符（空白/引号/反引号/\$/反斜杠），请更换为安全字符集" >&2
      exit 1
      ;;
  esac
}
safe_env_value DSH_API_TOKEN "$DSH_API_TOKEN"
safe_env_value DEEPSEEK_API_KEY "$DEEPSEEK_API_KEY"

# 逐行 printf 写入，避免 heredoc 展开凭据里的 $、反引号或反斜杠
{
  printf 'DSH_API_TOKEN=%s\n' "$DSH_API_TOKEN"
  printf 'DEEPSEEK_API_KEY=%s\n' "$DEEPSEEK_API_KEY"
  printf 'DEEPSEEK_BASE_URL=%s\n' "$DEEPSEEK_BASE_URL"
  printf 'DSH_MODEL=%s\n' "$DSH_MODEL"
  printf 'DSH_WEB_SEARCH_AVAILABLE=%s\n' "$DSH_WEB_SEARCH_AVAILABLE"
  printf 'DSH_AUTH_DISABLED=false\n'
  printf 'DSH_LOG_FORMAT=json\n'
  printf 'DSH_PERMISSION_MODE=read-only\n'
} > .env
chmod 600 .env
echo "已写入生产 .env（TOKEN 来源=${TOKEN_SRC}，尾号 ${DSH_API_TOKEN: -4}；KEY 尾号 ${DEEPSEEK_API_KEY: -4}）"

echo "==> [2.5/6] 模型端点探活（端点与模型 ID 是否成对）"
if ! curl -fsS -m 10 -H "Authorization: Bearer ${DEEPSEEK_API_KEY}" "${DEEPSEEK_BASE_URL%/}/models" >/dev/null 2>&1; then
  echo "❌ 模型端点探活失败：${DEEPSEEK_BASE_URL}（请检查 DEEPSEEK_API_KEY 是否与该端点匹配、DSH_MODEL=${DSH_MODEL} 是否为该端点提供的模型 ID）" >&2
  exit 1
fi
echo "✅ 模型端点可访问：${DEEPSEEK_BASE_URL}（模型 ${DSH_MODEL}）"

echo "==> [3/6] 构建并拉起服务（国内源加速，可用 ZT_PIP_INDEX_URL / ZT_APT_MIRROR 覆盖）"
# 实测：国内服务器直连 pypi.org 单次索引请求约 12s，构建会卡死 10 分钟以上；
# 腾讯云 PyPI 镜像 0.16s、清华 0.45s，故默认走腾讯云镜像。
PIP_INDEX_URL="${ZT_PIP_INDEX_URL:-https://mirrors.cloud.tencent.com/pypi/simple}"
APT_MIRROR="${ZT_APT_MIRROR:-mirrors.cloud.tencent.com}"

# 【镜像 tag = 部署的 commit 短 hash】
# 目的：线上跑的是哪份代码有唯一答案，且可按版本回滚（原先 build: . 无 tag，
# 每次 build 都是匿名镜像，旧镜像变 dangling —— 这正是 ADR-001 §2.4 说的「不可回滚」）。
# 取值优先级：外部传入 ZT_IMAGE_TAG > 服务器上 .deployed-commit > git HEAD > dev
ZT_IMAGE_TAG="${ZT_IMAGE_TAG:-}"
if [[ -z "$ZT_IMAGE_TAG" ]]; then
  if [[ -f .deployed-commit ]]; then
    ZT_IMAGE_TAG="$(cat .deployed-commit | tr -d '[:space:]' | cut -c1-7)"
  elif git rev-parse --short HEAD >/dev/null 2>&1; then
    ZT_IMAGE_TAG="$(git rev-parse --short HEAD)"
  else
    ZT_IMAGE_TAG="dev"
  fi
fi
export ZT_IMAGE_TAG
echo "镜像 tag: ztravel:${ZT_IMAGE_TAG}"

docker compose build \
  --build-arg PIP_INDEX_URL="$PIP_INDEX_URL" \
  --build-arg APT_MIRROR="$APT_MIRROR"
docker compose up -d --remove-orphans

# 落 commit 标记：让「服务器上跑的是哪份代码」在服务器本地可查（不依赖 git）
# 写的是实际使用的 tag，不猜来源。
printf '%s\n' "$ZT_IMAGE_TAG" > .deployed-commit
chmod 644 .deployed-commit
echo "容器状态："
docker compose ps

echo "==> [4/6] 健康检查 /readyz"
ready=0
for i in $(seq 1 40); do
  if curl -fsS http://127.0.0.1:8000/readyz >/dev/null 2>&1; then ready=1; break; fi
  sleep 3
done
if [[ $ready -eq 1 ]]; then
  echo "✅ 服务就绪：$(curl -fsS http://127.0.0.1:8000/readyz)"
else
  echo "❌ /readyz 未通过，请查看日志：docker compose logs --tail=80" >&2
  exit 1
fi

echo "==> [5/6] 防火墙提示（这一步决定安全边界）"
echo "后端现在只监听 127.0.0.1:8000，公网打不到它。请到腾讯云轻量服务器控制台「防火墙」："
echo "  - 【必须】删除 TCP 8000 的放行规则（之前放行过的话）"
echo "  - 【必须】保留/新增 TCP 80 与 443（给 Caddy 做 TLS 签发与跳转）"
echo "  - 不要放行 0.0.0.0/0 的 8000 —— 那等于把一个长期有效、无过期机制的 Bearer 凭证"
echo "    挂在公网明文通道上，任何能抓包或做中间人的一方截获一次就永久有效。"
echo ""
echo "==> [6/6] 反向代理（Caddy / HTTPS）"
if command -v caddy >/dev/null 2>&1 && [[ -f "$APP_DIR/reverse-proxy/Caddyfile" ]]; then
  if [[ -f /etc/caddy/Caddyfile && "$WRITE_CADDYFILE" -ne 1 ]]; then
    echo "ℹ️ 检测到已有 /etc/caddy/Caddyfile：保留现有配置，不用仓库模板覆盖。"
    echo "   仓库里的 reverse-proxy/Caddyfile 只是占位示例（YOUR_DOMAIN），手工改过的线上配置才是权威。"
    echo "   确需覆盖请重跑并加 --write-caddyfile（覆盖前会自动备份 .bak-时间戳）。"
    echo "   当前状态：$(systemctl is-active caddy 2>/dev/null || echo unknown)；409/443 监听：$(ss -lnt 2>/dev/null | grep -cE ':(80|443) ') 个"
  else
    if [[ -f /etc/caddy/Caddyfile ]]; then
      cp -a /etc/caddy/Caddyfile "/etc/caddy/Caddyfile.bak-$(date +%Y%m%d-%H%M%S)"
    fi
    install -m 0644 "$APP_DIR/reverse-proxy/Caddyfile" /etc/caddy/Caddyfile
    if caddy validate --config /etc/caddy/Caddyfile >/dev/null 2>&1; then
      # 首次安装时 Caddy 没在跑，reload 会失败，所以要分支处理
      if systemctl is-active caddy >/dev/null 2>&1; then
        systemctl reload caddy && echo "✅ Caddyfile 已安装并重载"
      else
        systemctl enable caddy >/dev/null 2>&1 && systemctl restart caddy && echo "✅ Caddyfile 已安装并启动"
      fi
      sleep 3
      if ! systemctl is-active caddy >/dev/null 2>&1; then
        echo "❌ Caddy 启动失败，日志：journalctl -u caddy -n 30 --no-pager"
        exit 1
      fi
      echo "   已监听：$(ss -lnt 2>/dev/null | grep -cE ':(80|443) ') 个 80/443 端口"
      echo "   ⚠️ 若证书尚未签下来：到云控制台防火墙放行 TCP 80 与 443，然后 systemctl restart caddy。"
    else
      echo "❌ Caddyfile 校验失败，未重载（当前 Caddy 仍在跑旧配置）"
      exit 1
    fi
  fi
else
  echo "⚠️ 未检测到 caddy 或 Caddyfile，跳过反代部署。"
  echo "   手动部署步骤见 reverse-proxy/README.md。"
  echo "   注意：反代没装好之前 8000 也不该放行 —— 这是有意的，不是故障。"
fi
echo ""
echo "验证调用示例（走公网 HTTPS；令牌请在服务器上取，不要写进日志或聊天窗口）："
echo "  TOKEN=\$(grep '^DSH_API_TOKEN=' $APP_DIR/.env | cut -d= -f2)"
echo "  curl -H \"Authorization: Bearer \$TOKEN\" -X POST https://YOUR_DOMAIN/v1/travel-itinerary/turns \\"
echo "    -d '{\"session_id\":null,\"message\":\"测试\",\"roadbook_format\":\"json\"}'"
echo "  （YOUR_DOMAIN 替换为反代配置的业务域名）"
echo ""
echo "本次部署的调用令牌尾号：${DSH_API_TOKEN: -4}"
echo "（完整值只保存在 $APP_DIR/.env，不回显到部署输出里）"
echo "完成。"

# ztravel HTTPS 反代方案

面向 43.142.47.9（腾讯云轻量，Debian 13 trixie）的落地手册。读完这一篇，能自己把反代装起来并验证通过。

---

## §0 结论先行

| 项 | 结论 |
|---|---|
| 主推方案 | Caddy 2（自动签发 + 自动续期，Debian 13 装法最简） |
| 备选方案 | nginx + certbot（服务器若已装 nginx，或团队只熟 nginx 时用） |
| 后端监听 | 必须改为 `127.0.0.1:8000`，不留给反代以外的任何来源 |
| 腾讯云防火墙 | 放行 80 / 443；**删除** 8000 的放行规则 |
| 鉴权归属 | 保持在后端 `require_api_token`，不在反代层重复实现 |
| 健康端点 | `/readyz`（不是 `/healthz`，发布报告里写错过，以代码为准） |
| 当前是否要装 | 不急。ztravel 不在小程序主链路上，装反代属于「为将来接入铺路」 |

### ⚠️ 交付提示：本目录在父仓库的版本控制之外

父仓库 `知北旅行` 的 `.gitignore` 第 19 行有 `ztravel/`，整棵目录不纳入父仓库跟踪。
所以这三个文件：

- **不会**出现在父仓库的 `git log` 里，也**不会**随父仓库的提交分发；
- 它们实际归属 `ztravel/` 自己的嵌套 git 仓库（`ztravel/.git`），需要**在嵌套仓库里单独提交**；
- 交付给别人时，必须连同 `ztravel/` 目录一起打包，不能只给父仓库的 diff。

**动作**：在 `ztravel/` 目录内执行 `git add reverse-proxy/ && git commit`，
否则这份方案会随本地目录一起丢失。同理，`ztravel/Dockerfile` 与 `ztravel/deploy.sh`
目前也是嵌套仓库里的未提交状态（`M Dockerfile`、`?? deploy.sh`），
而它们是服务器部署的实际依据——**这三样必须一起提交才算落地**。

---

## §1 为什么必须同时解决 TLS 和鉴权，不能只做一半

这是本方案最容易做错的地方，单独说清楚。

### 只修 TLS，不改鉴权，会得到什么

一个**加密的匿名公共接口**。TLS 解决的是「传输途中不被窃听、不被篡改」，它完全不解决「谁有资格调用这个接口」。

现在的鉴权只有一层：`Authorization: Bearer <DSH_API_TOKEN>`。而这个 Token 躺在 `/opt/ztravel/.env` 里，权限 600，但：

- 部署脚本 `deploy.sh` 结束时会**把完整 Token 打印到 stdout**（`echo "  ${DSH_API_TOKEN}"`）。这行输出会进 `deploy.sh` 的执行日志、进 CI 日志、进任何重定向到文件的 `nohup` 输出。Token 一旦出现在日志里，TLS 保护不了它——攻击者不需要抓包，直接翻日志就行。
- Token 尾号已经出现在交付记录 `24-ztravel服务器部署交付记录` 里，出现在本次交付给团队的对话里。**凡是写进文档的尾号，都是已经泄露的边角。**

更要命的是：模型走的是付费通道（`DEEPSEEK_API_KEY`，硅基流动/DeepSeek 余额）。一个匿名可调用的付费模型接口，等于把钱包敞口开给全网。而 `DSH_RATE_LIMIT_PER_MINUTE` 默认 60 次/分钟——**限流是按 IP 的**（`app/routes/travel.py` 的 `_rate_limit` 用 `request.client.host` 做键），攻击者只要从多个 IP 出口轮换，就能把限流阈值直接乘以 N。

### 只修鉴权，不修 TLS，会得到什么

Token 以明文在公网传输。任何能做 DNS 劫持、ARP 欺骗、在链路上做中间人的一方，截获一次 `Authorization` 头就拿到了长期有效的调用凭证。这个 Token 没有过期机制、没有轮换机制、绑不了 IP——拿到就是永久有效。

### 两者一起做，才闭环

```
TLS        → 防窃听：Token 不在链路上裸奔
鉴权      → 防滥用：没 Token 的人拿不到付费模型
回环绑定  → 防绕过：8000 不在公网，无法绕开反代直连打后端
路径收敛  → 防信息泄露：/metrics /docs /openapi.json 不对外
```

缺任何一环，上面的攻击路径就还开着。**这是四层，不是一层**——只上 Caddy 证书而保留 `ports: - "8000:8000"`，等于给后端开了个绕过 TLS 的后门。

### 落地时必须同步改的两处

1. `ztravel/docker-compose.yml`：
   ```yaml
   ports:
     - "127.0.0.1:8000:8000"   # 原来是 "8000:8000"，绑全网卡
   ```
2. 腾讯云轻量控制台 → 防火墙 → **删除** TCP 8000 的放行规则。

只做其中一件，8000 依然公网可达。改完 compose 要 `docker compose up -d` 重建容器才生效。

---

## §2 为什么主推 Caddy

| 维度 | Caddy 2 | nginx + certbot |
|---|---|---|
| 证书签发 | 内置，装完即用 | 需另装 certbot |
| 证书续期 | 自动，无需 cron | 需 certbot timer / cron |
| Debian 13 安装 | 官方 apt 源，一条命令 | 需装 nginx + certbot + python3-certbot-nginx |
| 常驻内存 | 约 30–50 MB | 约 10–20 MB（仅主站配置） |
| 限流能力 | 需第三方插件（caddy-ratelimit） | 原生 `limit_req_zone`，开箱即用 |
| 配置复杂度 | 一份文件读完 | 站点 + 证书 + 续期钩子，三处 |
| 生态熟悉度 | 相对小众 | 资料多、排障路径长 |

决定性因素是**续期**。Let's Encrypt 证书 90 天有效，续期失败会让 `build.ztour.site` 静默过期——对一个「当前不在主链路上、但要长期备着」的服务，这是典型的「没人盯着就烂掉」。Caddy 把这件事变成默认正确。

选择 nginx 的唯一实质理由：**服务器上已经装了 nginx**。本次实测服务器**没有** nginx（只有 Docker 26.1.5 + Compose v2.26.1），所以 Caddy 是更省事的选择。

Caddy 有两个坑要避开，都是实测踩到的：

1. **不要在全局块里写 `admin off`**。写了之后 `caddy reload` 和证书续期都会失效，配置文件只能靠重启生效。保持默认（管理端点仅监听 `127.0.0.1:2019`）即可。
2. **不要把 site 级 `respond` 和 `handle` 混用**。Caddy 的指令顺序由内置指令表决定，不由书写顺序决定。实测中，site 级的 Host 判定 `respond` **完全没有命中**，伪造 Host 的请求直接打到了后端。正确写法是把路由收进 `route { ... }` 块，`route` 内部严格按书写顺序执行。

nginx 侧也有一个坑：`log_format` 只能在 `http` 块定义，放 `server` 块里 `nginx -t` 直接报错。所以 `nginx.conf.example` 自带 `http { }` 包裹，是一份完整配置，直接放 `conf.d/` 即可。

---

## §3 安装步骤（Caddy 主推路径）

以下命令在服务器上执行。

### 3.1 装 Caddy

```bash
# Debian 13 官方源
apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' \
  | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' \
  > /etc/apt/sources.list.d/caddy-stable.list
apt-get update
apt-get install -y caddy

caddy version
```

### 3.2 先把后端收进回环（关键：顺序不能反）

先改后端，再开反代。反过来会出现「反代已上线但 8000 还敞着」的空窗。

```bash
cd /opt/ztravel

# 备份 compose（回滚用）
cp docker-compose.yml docker-compose.yml.bak.$(date +%Y%m%d-%H%M%S)

# 把 8000 改绑到回环
sed -i 's|"8000:8000"|"127.0.0.1:8000:8000"|' docker-compose.yml

# 确认改动
grep -n '8000' docker-compose.yml

# 重建容器使端口映射生效
docker compose up -d

# 验证：本机通、外网不通
curl -s -o /dev/null -w "local=%{http_code}\n" http://127.0.0.1:8000/readyz
```

### 3.3 放行防火墙

**腾讯云轻量控制台 → 防火墙 → 规则**：

| 方向 | 协议端口 | 来源 | 动作 | 原因 |
|---|---|---|---|---|
| 入 | TCP 80 | 0.0.0.0/0 | 放行 | ACME HTTP-01 校验 + HTTP→HTTPS 跳转 |
| 入 | TCP 443 | 0.0.0.0/0 | 放行 | 业务主入口 |
| 入 | TCP 8000 | — | **删除** | 只允许 127.0.0.1 访问 |

轻量服务器控制台的防火墙是**网络层**的，机器内部的 `ports` 绑定是**主机层**的，两层都要收。只收一层都还有洞。

### 3.4 装配置

```bash
# 上传 Caddyfile 到服务器（本地执行）
# scp /Users/yelon/WorkBuddy/知北旅行/ztravel/reverse-proxy/Caddyfile \
#     root@43.142.47.9:/etc/caddy/Caddyfile

# 服务器上执行
caddy validate --config /etc/caddy/Caddyfile   # 语法预检，不动运行中的实例
systemctl enable --now caddy
systemctl reload caddy
systemctl status caddy --no-pager
```

若 `caddy validate` 报证书相关错误，说明 ACME 还没跑通——Caddy 首次启动会自己申请证书，端口 80/443 放行后重试即可。

### 3.5 兜底：首次签发失败时手动排障

```bash
# 确认 80/443 从外网可达
curl -sI -m 8 http://build.ztour.site | head -1

# 看 Caddy 日志里的 ACME 结果
journalctl -u caddy -n 80 --no-pager | grep -iE "acme|certificate|error"

# 确认 DNS 指向本机
dig +short A build.ztour.site    # 期望 43.142.47.9
```

DNS 侧确认：本次实测 `build.ztour.site` 的 NS 指向 DNSPod（`clam.dnspod.net` / `melon.dnspod.net`），A 记录已是 `43.142.47.9`，**解析本身没问题**，不需要动 DNS。超时纯粹是 80/443 没放行 + 没有服务在监听。

---

## §4 验证命令序列

按顺序跑，全绿才算完成。**注意第 3 步与第 4 步必须都做**——第 3 步只验证「无 Token 被拒」，第 4 步验证「有 Token 能通」，缺一不可。

```bash
# ── 1. 证书是否有效 ─────────────────────────────────
# 看证书颁发对象与到期时间
echo | openssl s_client -connect build.ztour.site:443 -servername build.ztour.site 2>/dev/null \
  | openssl x509 -noout -subject -issuer -dates

# 期望：subject 含 build.ztour.site，dates 里 notAfter 约 90 天后
# TLS 1.2/1.3 都要能握手
curl -sI -m 10 --tlsv1.2 --tls-max 1.2 https://build.ztour.site/ -o /dev/null -w "tls12=%{http_code}\n"
curl -sI -m 10 --tlsv1.3 https://build.ztour.site/ -o /dev/null -w "tls13=%{http_code}\n"

# ── 2. /readyz 返回 200 ─────────────────────────────
# 走公网 HTTPS，验证整条链路
curl -s -m 15 -o /dev/null -w "readyz=%{http_code}\n" https://build.ztour.site/readyz

# 看 7 项检查是否全 true
curl -s -m 15 https://build.ztour.site/readyz | python3 -m json.tool

# ── 3. 无 Token 必须 401 ────────────────────────────
# 注意：/readyz 与 /healthz 不带鉴权也能过（它们在 health 路由上，没有挂
# require_api_token）。要验鉴权必须打 /v1/** 下的受保护路径。
curl -s -m 15 -o /dev/null -w "no_token=%{http_code}\n" \
  -X POST https://build.ztour.site/v1/travel-itinerary/tasks \
  -H "Content-Type: application/json" -d '{"session_id":null,"message":"ping"}'

# 期望 401，响应体 {"detail":"Missing bearer token"}

# 顺带确认反代的路径收敛生效
curl -s -m 10 -o /dev/null -w "metrics=%{http_code}\n"    https://build.ztour.site/metrics
curl -s -m 10 -o /dev/null -w "docs=%{http_code}\n"       https://build.ztour.site/docs
curl -s -m 10 -o /dev/null -w "openapi=%{http_code}\n"     https://build.ztour.site/openapi.json
# 期望三者都是 404

# ── 4. 带 Token 必须 200 ────────────────────────────
# Token 从服务器上的 .env 读，不落本地、不进命令行历史
TOKEN=$(sudo grep '^DSH_API_TOKEN=' /opt/ztravel/.env | cut -d= -f2-)
curl -s -m 20 -o /dev/null -w "with_token=%{http_code}\n" \
  -X POST https://build.ztour.site/v1/travel-itinerary/tasks \
  -H "Authorization: Bearer ${TOKEN}" \
  -H "Content-Type: application/json" -d '{"session_id":null,"message":"ping"}'
unset TOKEN

# 期望 200，返回 {"task_id":"...","status":"pending",...}

# ── 5. 8000 已从公网收回 ────────────────────────────
# 从本地机器执行（不是服务器上）
nc -z -G 5 43.142.47.9 8000 && echo "FAIL: 8000 仍可公网直连" || echo "OK: 8000 已收回"
curl -s -m 8 --noproxy '*' -o /dev/null -w "direct8000=%{http_code}\n" http://43.142.47.9:8000/readyz
# 期望：连接失败 / 超时
```

### 验证结果速查表

| # | 检查项 | 期望值 | 不达标时的排查方向 |
|---|---|---|---|
| 1 | TLS 证书 | subject 含域名，notAfter 约 90 天 | ACME 失败看 `journalctl -u caddy` |
| 2 | `/readyz` | 200 + 7 项全 true | 后端容器状态、`.env` 变量 |
| 3 | 无 Token | 401 | 反代绕过后端鉴权，或 `DSH_AUTH_DISABLED=true` |
| 4 | 带 Token | 200 | Token 不一致；`/opt/ztravel/.env` 与客户端是否同源 |
| 5 | 8000 收敛 | 公网连不上 | compose 未改绑 或 防火墙未删规则 |

第 3 项有个隐蔽陷阱：`/opt/ztravel/.env` 里 `DSH_AUTH_DISABLED` 必须是 `false`。本地开发用的 `ztravel/.env` 是 `DSH_AUTH_DISABLED=true`（无 Token 本地直连），**服务器上的生产 `.env` 是 `deploy.sh` 生成的独立文件，强制 `false`**。别把本地 `.env` 传到服务器覆盖生产配置。

### 本地实测记录（2026-10-21）

两份配置都在容器里跑过真实请求，不是纸面推演。测试方法：起一个回显后端
（把收到的请求头原样返回），反代指过去，用 `curl --resolve` 定向到本机端口。

**Caddyfile**（`caddy:2` 官方镜像）：

| 场景 | 结果 |
|---|---|
| 正确 SNI + 正确 Host | 200，请求确实代理到后端 |
| 正确 SNI + 伪造 Host 头 | 404，**未打到后端** |
| IP 直连（无匹配 SNI） | 握手阶段失败，请求未进业务逻辑 |
| `GET /metrics` `/docs` `/openapi.json` `/` | 全部 404，未透传后端 |
| 客户端伪造 `X-Forwarded-For: 6.6.6.6` | 后端实际看到的是直连对端 IP |

**nginx.conf.example**（`nginx:1.31.7-alpine`，`nginx -t` 通过）：

| 场景 | 结果 |
|---|---|
| 正确 Host | 200，代理到后端 |
| `GET /metrics` `/docs` `/openapi.json` `/` | 全部 404 |
| 伪造 Host 头 | 落到 `default_server`，404，未代理 |
| HTTP 请求 | 301 跳转到 HTTPS |

**实测中改掉的两个真问题**（不实测就会带着走）：

1. **Caddy 指令顺序**：最初写成 site 级 `respond @notours` + `handle` 混用，
   实测伪造 Host 的请求**直接打到了后端**。`caddy adapt` 出的 JSON 显示，
   host 匹配器已在外层 route 生效，内层 `not host` 分支不可达。
   改用 `route { ... }` 后行为才符合预期。
2. **nginx `log_format` 位置**：`log_format` 只能在 `http` 块定义，
   放在 `server` 块里 `nginx -t` 直接报
   `"log_format" directive is not allowed here`。
   现文件自带 `http { }` 包裹，是一份完整配置，直接放 `conf.d/` 即可。

---

## §5 回滚

| 场景 | 动作 |
|---|---|
| Caddy 起不来 | `systemctl stop caddy && systemctl disable caddy`；服务回到「无反代」状态，8000 仍按第 3.2 步回环绑定，不影响 ztravel 自身 |
| 需要临时恢复 8000 公网直连 | `cp docker-compose.yml.bak.<时间戳> docker-compose.yml && cd /opt/ztravel && docker compose up -d`，并同步在轻量控制台加回 8000 放行规则 |
| 证书签不出来 | 看 `journalctl -u caddy -n 80`；确认 80 端口未被占用（`ss -lntp | grep :80`）；`caddy validate` 先过语法 |
| 整体放弃反代 | 删 `/etc/caddy/Caddyfile` 对应站点、`systemctl disable --now caddy`、控制台删 80/443 规则。**注意 8000 的回环绑定要一并回滚**，否则 ztravel 就没有任何对外入口了 |

**回滚顺序与安装相反**：先停反代，再恢复后端绑定。顺序反了会出现「后端已放开公网但反代还占着 443」的错配状态。

---

## §6 已知遗留

| 级别 | 项 | 说明 |
|---|---|---|
| P1 | `deploy.sh` 末尾把完整 Token 打到 stdout | 令牌会进部署日志。修法：改成只打印尾号 4 位（脚本里 `deploy.sh` 已有 `${DSH_API_TOKEN: -4}` 的用法，末尾那行 `echo "  ${DSH_API_TOKEN}"` 应删掉）。属应用侧改动，本次未执行 |
| P1 | Token 无过期、无轮换机制 | 泄露后只能手工 `openssl rand -hex 24` 重生成并同步客户端。建议加轮换流程 |
| P2 | 限流键失真 | `app/routes/travel.py` 的 `_rate_limit` 用 `request.client.host` 做键。接反代后 uvicorn 看到的都是 `127.0.0.1`，限流会退化成「全局 60 次/分钟」，且真实来源 IP 丢失。修法见 `docs/ops-hardening.md` |
| P2 | 80 端口长期开放在公网 | ACME 校验需要。收敛办法是改用 DNS-01 挑战（`caddy-dns/dnspod` 插件）后可关 80，但插件需自编译，成本高于收益，本版不做 |
| P3 | 单机无冗余 | 服务器宕机则反代与后端同时不可用。当前 ztravel 不在主链路上，影响可接受 |

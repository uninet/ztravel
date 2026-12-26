# DeepSeek Harness 旅行规划 API 接口文档

- 服务版本：`0.2.0`
- Base URL：`http://127.0.0.1:8000`
- 文档更新时间：2026-10-17
- Swagger UI：`/docs`
- OpenAPI JSON：`/openapi.json`

当前服务只提供旅行攻略规划能力，不再提供通用对话入口。

## 1. 通用约定

### 鉴权

```http
Authorization: Bearer <DSH_API_TOKEN>
```

可通过下面的接口确认是否需要鉴权：

```http
GET /authz
```

本地体验模式可能返回：

```json
{
  "auth_required": false
}
```

生产环境建议开启鉴权。

### 会话归属（多用户部署）

可选请求头 `X-Session-Owner: <用户或租户标识>`（`[A-Za-z0-9_.:@|-]{1,128}`）：

- 首次使用某个 `session_id` 时把该会话绑定到该归属；其他归属再用同一 `session_id` 返回 `403`；
- `/v1/sessions*` 带该头时只返回/允许操作本归属的会话，越权读取或删除按不存在处理（`404`）；
- 异步任务查询/取消（`/v1/travel-itinerary/tasks/{task_id}`）同样按归属隔离：越权按不存在处理（`404`），任务失败时 `error` 为通用错误文案，不含内部异常原文；
- 服务端开启 `DSH_SESSION_OWNER_REQUIRED=true` 时，历史接口与异步任务接口不带该头返回 `403`。

### 会话

- `session_id` 必须是 UUID；
- 不传时服务端自动生成；
- 相同 `session_id` 串行处理；
- 不同 `session_id` 可并发；
- 空闲会话按 `DSH_SESSION_IDLE_TTL_SECONDS` 回收。

### 攻略路书输出格式

请求字段：

```json
{
  "roadbook_format": "both"
}
```

| 值 | 返回内容 |
|---|---|
| `json` | 只返回结构化 `roadbook`，不返回 `roadbook_markdown` |
| `markdown` | 只返回 `roadbook_markdown`，不返回 `roadbook` |
| `both` | 同时返回结构化 `roadbook` 和 `roadbook_markdown` |

默认值是 `both`。

当某个字段不适用、尚未生成，或因输出格式被排除时，响应中不会返回该字段。

---

## 2. 系统接口

### 2.1 前端页面

```http
GET /
```

返回内置 HTML 页面。

### 2.2 存活检查

```http
GET /healthz
```

响应：

```json
{
  "status": "ok"
}
```

### 2.3 就绪检查

```http
GET /readyz
```

响应示例：

```json
{
  "ready": true,
  "checks": {
    "api_token_configured": true,
    "deepseek_api_key_configured": true,
    "dsh_home_writable": true,
    "workspace_writable": true,
    "travel_skill_present": true,
    "travel_patch_present": true,
    "harness_available": true
  }
}
```

### 2.4 鉴权状态

```http
GET /authz
```

响应：

```json
{
  "auth_required": false
}
```

---

## 3. 旅行规划

### 3.1 同步规划

```http
POST /v1/travel-itinerary/turns
```

#### 请求体

| 字段 | 类型 | 必填 | 默认值 | 说明 |
|---|---|---|---|---|
| `session_id` | string \| null | 否 | `null` | UUID；不传则自动生成 |
| `message` | string | 是 | - | 用户旅行需求 |
| `roadbook_format` | string | 否 | `both` | `json` / `markdown` / `both` |

#### 请求示例

```json
{
  "session_id": null,
  "message": "帮我规划成都 3 天 2 晚行程，2 个人，逛吃休闲为主",
  "roadbook_format": "both"
}
```

#### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `session_id` | string | 会话 ID |
| `message` | string | 给用户展示的自然语言回复 |
| `phase` | string | 当前规划阶段 |
| `roadbook_format` | string | 本次请求选择的输出格式 |
| `roadbook` | object | 从路书 Markdown 解析出的结构化数据（`intro/overview/days/confirmations/tips`，另含解析告警 `warnings`）；`roadbook_format=markdown` 或解析失败时不返回；`roadbook_format=json` 且 `phase=delivered` 时 `roadbook` 与 `structured_days` 都缺失则返回 502 |
| `structured_days` | array | 可选。模型在 `delivered` 时直出的逐日结构化条目：`[{day, title, items:[{time,type,title,durationMin,note}]}]`；`time/type` 不确定时为 null、`durationMin` 缺失为 0（不虚构）；缺失时客户端应回退读取 `roadbook` |
| `roadbook_markdown` | string | Markdown 路书；`roadbook_format=json` 或尚未生成时不返回 |
| `warnings` | array[string] | 待确认、未核实或风险提示 |

#### `phase` 取值

| 值 | 含义 |
|---|---|
| `intake` | 需求采集 |
| `interest_discovery` | 兴趣发现 |
| `daily_planning` | 逐日规划 |
| `confirmation` | 确认行程 |
| `delivered` | 已交付文字路书 |

#### 响应示例：两者都返回

```json
{
  "session_id": "c9f0a1b2-2222-4333-8444-555566667777",
  "message": "已生成成都 3 天 2 晚逛吃行程。",
  "phase": "delivered",
  "roadbook_format": "both",
  "roadbook": {
    "intro": null,
    "overview": [{"day": "Day 1", "region": "成都", "summary": "宽窄巷子、人民公园"}],
    "days": [{"day": "Day 1", "title": "成都吃逛", "items": [{"time": "09:00", "text": "宽窄巷子"}]}],
    "confirmations": ["博物馆周一闭馆需核对"],
    "tips": ["清晨人流较少"]
  },
  "roadbook_markdown": "## 行程 Overview\n...",
  "warnings": ["确认博物馆开放时间"]
}
```

#### 响应示例：仅 JSON

```json
{
  "session_id": "c9f0a1b2-2222-4333-8444-555566667777",
  "message": "已生成结构化行程。",
  "phase": "delivered",
  "roadbook_format": "json",
  "roadbook": {
    "intro": null,
    "overview": [{"day": "Day 1", "region": "成都", "summary": "宽窄巷子"}],
    "days": [],
    "confirmations": [],
    "tips": []
  },
  "warnings": []
}
```

#### 响应示例：仅 Markdown

```json
{
  "session_id": "c9f0a1b2-2222-4333-8444-555566667777",
  "message": "已生成文字路书。",
  "phase": "delivered",
  "roadbook_format": "markdown",
  "roadbook_markdown": "## 行程 Overview\n...",
  "warnings": []
}
```

#### 示例命令

```bash
curl -X POST http://127.0.0.1:8000/v1/travel-itinerary/turns \
  -H "Content-Type: application/json" \
  -d '{
    "message": "帮我规划成都 3 天 2 晚行程，2 个人，逛吃休闲为主",
    "roadbook_format": "both"
  }'
```

如果鉴权开启：

```bash
curl -X POST http://127.0.0.1:8000/v1/travel-itinerary/turns \
  -H "Authorization: Bearer $DSH_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "message": "帮我规划成都 3 天 2 晚行程，2 个人，逛吃休闲为主",
    "roadbook_format": "both"
  }'
```

### 3.2 流式规划

```http
POST /v1/travel-itinerary/turns/stream
```

请求体与同步接口一致。

响应类型：

```http
Content-Type: text/event-stream
```

#### SSE 事件

进度事件（服务端已把 Harness 原始事件翻译为稳定的进度负载）：

```text
event: progress
data: {"kind":"step","phase":"researching","label":"正在搜索并筛选：","detail":"成都博物馆 开放时间 预约 周一闭馆","tool":"web_search","step_no":2,"elapsed_ms":3210}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `kind` | string | `phase` / `step` / `done` |
| `phase` | string | 当前规划阶段：`intake` / `researching` / `verifying` / `writing`；`done` 事件沿用最近阶段 |
| `label` | string | 用户可读的阶段标题或动作摘要 |
| `detail` | string | 可选；`web_search` 为搜索词摘要（最多 2 条），`web_fetch` 为来源域名，其余工具不返回 |
| `tool` | string | 可选；仅 `kind=step` 时返回，如 `skill` / `web_search` / `web_fetch` |
| `step_no` | integer | 单调递增的动作序号 |
| `elapsed_ms` | integer | 自本次请求开始以来的毫秒数 |

阶段推进顺序：

| 阶段 | 触发 | 含义 |
|---|---|---|
| `intake` | `turn/start` | 理解需求 |
| `researching` | 首次 `web_search` | 搜索景点、美食与玩法 |
| `verifying` | 首次 `web_fetch` | 核验开放时间与实时信息 |
| `writing` | 研究后出现无工具调用的模型回复 | 编排逐日行程 |
| `done` | `turn/end` | 行程要点整理完成 |

> 安全说明：`progress` 事件只包含翻译后的摘要，**不包含**模型原始思考原文、系统提示、内部文件路径、工具脚本名或抓取到的网页正文。

最终结果：

```text
event: result
data: {"session_id":"...","message":"...","phase":"...","roadbook_format":"both","roadbook":{},"roadbook_markdown":"...","warnings":[]}
```

错误事件：

```text
event: error
data: {"code":"STREAM_FAILED","message":"..."}
```

### 3.3 异步规划（长任务）

```http
POST /v1/travel-itinerary/turns/async
```

请求体与同步接口一致。适合长耗时规划：提交后立即返回 `task_id`，通过轮询获取结果。

#### 提交响应

```json
{
  "task_id": "a1b2c3d4...",
  "status": "pending",
  "session_id": "...",
  "poll_url": "/v1/travel-itinerary/tasks/a1b2c3d4..."
}
```

#### 查询任务

```http
GET /v1/travel-itinerary/tasks/{task_id}
```

```json
{
  "task_id": "...",
  "status": "completed",
  "session_id": "...",
  "created_at": 1730000000.0,
  "updated_at": 1730000080.0,
  "result": { "session_id": "...", "message": "...", "phase": "...", "roadbook": {}, "roadbook_markdown": "...", "warnings": [] },
  "error": null,
  "progress": [{"kind": "phase", "phase": "intake", "label": "正在理解你的旅行需求"}]
}
```

`status` 取值：`pending` / `running` / `completed` / `failed` / `cancelled`。已完成任务默认保留 1 小时（`DSH_TASK_TTL_SECONDS`）。

#### 取消任务

```http
POST /v1/travel-itinerary/tasks/{task_id}/cancel
```

成功返回 `{"cancelled": true}`；任务已结束返回 `409`；任务不存在返回 `404`。

#### 并发上限

同时 pending/running 的任务数默认上限 10（`DSH_MAX_CONCURRENT_TASKS`），超限返回 `429`。

---

## 4. 历史会话

### 4.1 会话列表

```http
GET /v1/sessions?namespace=travel
```

当前只支持 `namespace=travel`。

#### 响应示例

```json
[
  {
    "namespace": "travel",
    "session_id": "4589954d-3b05-461d-9f41-262e9cd16287",
    "title": "帮我规划成都市区 2 天 1 晚行程",
    "created_at": "2026-10-16T10:08:51.882000+00:00",
    "updated_at": "2026-10-16T10:12:39.844000+00:00",
    "turn_count": 1
  }
]
```

### 4.2 单个会话历史

```http
GET /v1/sessions/travel/{session_id}/history
```

#### 响应字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `namespace` | string | 固定为 `travel` |
| `session_id` | string | 会话 ID |
| `title` | string | 会话标题 |
| `created_at` | string / null | 创建时间 |
| `updated_at` | string / null | 最后更新时间 |
| `turns` | array | 历史轮次 |

#### 历史轮次字段

| 字段 | 类型 | 说明 |
|---|---|---|
| `turn` | integer | 轮次编号 |
| `user_message` | string | 用户输入 |
| `assistant_message` | string / null | 原始模型输出 |
| `message` | string / null | 解析后的用户可读回复 |
| `phase` | string / null | 规划阶段 |
| `roadbook` | object / null | 从路书 Markdown 解析出的结构化数据 |
| `roadbook_markdown` | string / null | Markdown 路书 |
| `warnings` | array[string] | 提示或待确认项 |

#### 示例

```bash
curl "http://127.0.0.1:8000/v1/sessions/travel/4589954d-3b05-461d-9f41-262e9cd16287/history"
```

### 4.3 删除会话

```http
DELETE /v1/sessions/{namespace}/{session_id}
```

删除指定会话的历史记录（含 Harness 会话文件与会话工作区）。若该会话有正在运行的运行时，会先关闭再删除。

#### 响应

| 状态码 | 说明 |
|---|---|
| 200 | 删除成功，返回 `{"deleted": true}` |
| 404 | 会话不存在 |
| 422 | namespace 或 session_id 不合法 |

#### 示例

```bash
curl -X DELETE "http://127.0.0.1:8000/v1/sessions/travel/4589954d-3b05-461d-9f41-262e9cd16287"
```

---

## 5. 用量统计

```http
GET /v1/usage/summary
```

返回历史累计的 token 用量与联网调用次数（来自 Harness 事件采集，存储于本地 SQLite）。

```json
{
  "turns": 12,
  "sessions": 5,
  "input_tokens": 45230,
  "output_tokens": 18220,
  "reasoning_tokens": 9800,
  "total_tokens": 73250,
  "web_calls": 64
}
```

---

## 6. 指标监控

```http
GET /metrics
```

Prometheus 文本格式，应用层不校验令牌；部署时应由反代屏蔽公网访问（参考 `reverse-proxy/Caddyfile`）。`/internal/active-sessions` 需要 Bearer 令牌，`/authz` 保持匿名供登录前探测。核心指标：

| 指标 | 类型 | 说明 |
|---|---|---|
| `dsh_requests_total` | counter | 请求数（endpoint/method/status） |
| `dsh_request_duration_seconds` | histogram | 请求耗时 |
| `dsh_tool_calls_total` | counter | Agent 工具调用次数（web 等） |
| `dsh_tokens_total` | counter | token 消耗（input/output/reasoning） |
| `dsh_rate_limited_total` | counter | 被限流请求数 |
| `dsh_guardrail_blocks_total` | counter | 被护栏拦截数（input/output） |
| `dsh_tasks_total` | counter | 异步任务结果数 |
| `dsh_active_tasks` | gauge | 进行中异步任务数 |
| `dsh_active_sessions` | gauge | 活跃运行时会话数 |

---

## 7. 状态码

| 状态码 | 说明 |
|---|---|
| 200 | 成功 |
| 401 | Token 缺失或无效 |
| 400 | 输入被护栏拦截（提示注入等） |
| 404 | 会话或任务不存在 |
| 413 | 输入超过 `MAX_INPUT_CHARS` |
| 422 | 参数校验失败 |
| 403 | 会话归属不匹配或缺少必需的 `X-Session-Owner` |
| 429 | 超过最大活跃 session 数、限流或并发任务上限 |
| 500 | 服务内部错误 |
| 502 | DeepSeek Harness 或模型调用失败 |
| 503 | 服务未就绪 |
| 504 | 请求超时 |

---

## 8. 生产化配置

| 环境变量 | 默认值 | 说明 |
|---|---|---|
| `DSH_REQUEST_TIMEOUT_SECONDS` | 300 | Harness 单轮超时 |
| `DSH_RATE_LIMIT_ENABLED` | true | 是否启用限流 |
| `DSH_RATE_LIMIT_PER_MINUTE` | 60 | 每「令牌摘要 + 会话标识」桶每分钟请求数上限 |
| `DSH_RATE_LIMIT_MAX_KEYS` | 10000 | 限流表最大键数，超出淘汰空闲键 |
| `DSH_WEB_SEARCH_AVAILABLE` | false | 联网核验开关；关闭时系统提示禁用 web 调用且进度不出现「核验」步骤 |
| `DSH_SESSION_OWNER_REQUIRED` | false | 为 true 时 `/v1/sessions*` 必须携带 `X-Session-Owner` |
| `DSH_CORS_ORIGINS` | `*` | 允许的 CORS 来源（逗号分隔） |
| `DSH_GUARDRAILS_ENABLED` | true | 是否启用输入/输出护栏 |
| `DSH_MAX_CONCURRENT_TASKS` | 10 | 异步任务并发上限 |
| `DSH_TASK_TTL_SECONDS` | 3600 | 已结束任务的保留时长 |
| `DSH_API_DB` | data/api.db | 任务与用量 SQLite 路径 |
| `DSH_LOG_FORMAT` | json | 日志格式（json/text） |

输入护栏会拦截常见提示注入（覆盖指令、索取系统提示/密钥等），返回 400；输出护栏检测内部信息泄露并附加 warning。

---

## 9. 已移除接口

以下通用对话接口已移除，请求会返回 `404`：

```http
POST /v1/chat/turns
POST /v1/chat/turns/stream
```

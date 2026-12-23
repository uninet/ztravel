# DeepSeek Harness 旅行规划 API

这个项目把 DeepSeek Harness Python SDK 包装成 HTTP API，当前只提供旅行攻略规划能力。

## 文档

- **[Agent 说明文档](AGENT.md)** — 智能体能力、使用方式、生产化能力
- **[API 接口参考](API.md)** — 完整接口定义

## 功能

- 多轮旅行攻略规划；
- 基于本地 `travel-itinerary-planner` skill；
- 支持 SSE 进度流；
- 支持结构化输出：模型在 `delivered` 时同时输出 `structured_days`（逐日条目：时间/类型/标题/时长/备注，缺失字段留空不虚构），并保留 `roadbook`（由 Markdown 路书解析出的派生视图，作回退）；
- 支持 Markdown 文字路书；
- 可通过入参控制只返回 JSON、只返回 Markdown 或两者都返回；
- 保存并可查询历史会话（可选按 `X-Session-Owner` 做归属隔离，见下）。

> 输出契约：`delivered` 阶段必须带可用的路书；结构化 `roadbook` 是从 Markdown 路书确定性解析出的视图，字段为 `intro / overview / days / confirmations / tips`（不含坐标、地图角色等字段）。技能目录里的 `validate-itinerary.mjs` 是离线结构校验实验，不参与线上请求。多阶段渐进确认流程面向交互式宿主；HTTP API 为单轮交付，两者口径差异见 `travel-itinerary-planner/SKILL.md` 顶部说明。

## 本地运行

```sh
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# 编辑 .env
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

本地运行至少设置：

```env
DSH_API_TOKEN=your-service-token
DEEPSEEK_API_KEY=sk-your-deepseek-key
TRAVEL_SKILL_ROOT=/absolute/path/to/this/project   # 指向“包含 travel-itinerary-planner 目录”的父目录（容器内为 /app/skills）
TRAVEL_PATCH=/absolute/path/to/this/project/config/travel.patch.yml
```

`TRAVEL_SKILL_ROOT` 下必须能直接看到 `travel-itinerary-planner/` 子目录；`/readyz` 会检查该路径。

## Docker 运行

```sh
cp .env.example .env
docker compose up --build
```

## 页面

```text
http://127.0.0.1:8000/
```

页面右上角可以查看历史会话。

## API

创建旅行规划：

```http
POST /v1/travel-itinerary/turns
```

流式规划：

```http
POST /v1/travel-itinerary/turns/stream
```

请求体示例：

```json
{
  "session_id": null,
  "message": "帮我规划成都 3 天 2 晚行程，2 个人，逛吃休闲为主",
  "roadbook_format": "both"
}
```

`roadbook_format` 可选值：

- `json`：只返回结构化 `roadbook`（`delivered` 阶段解析失败时返回 502）；
- `markdown`：只返回 `roadbook_markdown`；
- `both`：两者都返回。

历史会话：

```http
GET /v1/sessions?namespace=travel
GET /v1/sessions/travel/{session_id}/history
```

多用户部署（例如由 BFF 代理多个终端用户共用一把服务令牌）时，建议开启 `DSH_SESSION_OWNER_REQUIRED=true` 并让调用方在请求头带 `X-Session-Owner: <用户或租户标识>`：会话首次使用时绑定归属，历史列表/详情/删除仅对归属者可见，越权返回 404，跨归属复用同一 `session_id` 返回 403。

完整接口说明见 [API.md](API.md)。

## 测试

```sh
pytest -q
node travel-itinerary-planner/scripts/test-validate-itinerary.mjs
```

## 安全边界

- API 服务使用 Bearer Token 鉴权；
- DeepSeek API Key 只保存在服务端；
- travel profile 禁用 shell、后台任务、subagent、文件写入和编辑；
- 旅行 skill 不处理酒店、机票、订单或网页生成；
- 通用对话入口已移除；
- `/internal/active-sessions` 需要 Bearer 令牌；`/metrics`、`/docs`、`/openapi.json` 建议由反代层屏蔽；
- 令牌比较使用常量时间比较；CORS 来源可用 `DSH_CORS_ORIGINS` 收敛（默认 `*` 便于本地体验页）。

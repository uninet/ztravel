# DeepSeek Harness 旅行规划 API

这个项目把 DeepSeek Harness Python SDK 包装成 HTTP API，当前只提供旅行攻略规划能力。

## 文档

- **[Agent 说明文档](AGENT.md)** — 智能体能力、使用方式、生产化能力
- **[API 接口参考](API.md)** — 完整接口定义

## 功能

- 多轮旅行攻略规划；
- 基于本地 `travel-itinerary-planner` skill；
- 支持 SSE 进度流；
- 支持结构化 `journey` JSON；
- 支持 Markdown 文字路书；
- 可通过入参控制只返回 JSON、只返回 Markdown 或两者都返回；
- 保存并可查询历史会话。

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
TRAVEL_SKILL_ROOT=/absolute/path/to/this/project
TRAVEL_PATCH=/absolute/path/to/this/project/config/travel.patch.yml
```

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

- `json`：只返回结构化 `journey`；
- `markdown`：只返回 `roadbook_markdown`；
- `both`：两者都返回。

历史会话：

```http
GET /v1/sessions?namespace=travel
GET /v1/sessions/travel/{session_id}/history
```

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
- 通用对话入口已移除。

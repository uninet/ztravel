# 依赖与本地校验

这个技能没有必需的外部 API。规划质量依赖宿主 Agent 的当前能力：

| 能力 | 状态 | 用途 |
|---|---|---|
| 联网搜索 / 网页抓取 | 可选 | 发现目的地、活动、餐饮、交通和官方规则 |
| 浏览器控制 | 可选 | 打开官方页面核验内容 |
| 地图或路线工具 | 可选 | 判断顺路性、通勤时间和关键接驳 |
| 专业子 Agent | 可选 | 分工研究目的地、路线、餐饮和叙事 |

没有联网或地图能力时，不得声称信息实时、顺路或已核实。可以继续基于用户资料和已确认事实做草稿，并把不确定项标为待确认。

## 本地校验

`scripts/validate-itinerary.mjs` 只校验技能内部使用的旅程 JSON：

- `title` 必填；
- `days[].id` 唯一；
- 每个 activity 有稳定 `id`、正整数 `order` 和 `title`；
- `map_role` 必须是 `poi` 或 `event`；
- `poi` 必须有具名 `location.name`；
- `event.location_ref` 只能引用已存在的 `poi`。

运行测试：

```bash
node scripts/test-validate-itinerary.mjs
```

运行校验：

```bash
node scripts/validate-itinerary.mjs --input <journey.json>
```

脚本不联网、不调用模型、不校验预订、附件或任何网页生成字段。

# Agent 接入协议 v2

Agent 数据面使用 `Authorization: Bearer tevt_...` 与请求中声明的 `user_id`。服务端从租户 Key 确定租户，从租户有效配置确定 OpenViking Account。持有租户 Key 的调用方可以代表该租户内任意用户，不需要 Agent 注册或用户映射。控制台账号与 Agent 接入相互独立。

日常开发客户端 `te-connect` 复用租户 Key；原来已签发的 `tevc_` 客户端凭证仍按其原权限及有效期处理。详见[开发 Agent 接入](./04-developer-agents.md)。

## 身份

唯一主体为 `(tenant_id, user_id)`。`user_id` 规则：

- 非空字符串，经 NFKC 规范化并去除首尾空白后为 1–160 个字符。
- 只允许字母、数字和 `_`、`-`、`.`、`@`。
- 不能是 `.`、`..`，不能包含 `..`。

违反规则返回 `400 USER_ID_INVALID`，缺失返回 `400 USER_ID_REQUIRED`。不同租户中的同名用户彼此隔离。客户端不能覆盖租户或 Account；`X-Tenant-Id` 与 Key 所属租户不同返回 403。

## 数据面

| 接口 | 身份字段 | 用途 |
| --- | --- | --- |
| `POST /ingest_session` | Body `runtime_context.user_id` | 上报 Session |
| `GET /internal/agents/context/describe` | Query `user_id` | Context 能力与作用域 |
| `GET /internal/agents/context/skills` | Query `user_id` | Skill 列表与引用 |
| `POST /internal/agents/context/resolve`、`read`、`remember`、`forget` | Body `user_id` | 检索、读取、个人 Memory 写入与删除 |
| `POST /internal/agents/context/sessions/start`、`append`、`commit` | Body `user_id` | Context Session |
| `GET /sync/skills` | Query `user_id` | 团队 Skill bundle |
| `GET /api/session-intake/push-status` | Query `user_id`、`external_id` | 读取当前租户的上报回执 |

`runtime.type` 用于分析、展示和回放，不参与鉴权。租户 Key 用于 Agent 接入；控制台和运维操作使用各自的管理员权限。

## 接入顺序

在「设置 → 接入中心 → Runtime 主动上报」取目标租户 Key，选定稳定的 `user_id`，发送 [最小请求](../api/01-session-ingest.md#最小请求)，再在同一页按 Session ID 核对归档。之后按需增加 Skill 拉取、Context 和回放。

## Schema

- [Session v2](../../schemas/agent-session-v2.schema.json)
- [Context 请求 v2](../../schemas/agent-context-request-v2.schema.json)
- [Context 结果 v2](../../schemas/agent-context-result-v2.schema.json)
- [Context 快照 v2](../../schemas/agent-context-snapshot-v2.schema.json)

## 边界与约束

- Session envelope 只接受 `schema_version=teamevolver.agent-session.v2` 与 `protocol_version=2.0`；`runtime.integration_id`、`runtime_context.external_subject` 属于已退役的 Agent 注册协议，出现即返回 400。
- 通用 Agent 通过 `GET /sync/skills` 获取团队 Skill。
- 便携客户端每轮的 `injected_skills` 表示可见，不代表使用。`skill_refs` 区分团队版本目录（`source: configured`、`used: false`）和实际调用或读取（`source: skill-tool` 或 `tool-path`、`used: true`，并带原生事件 ID）。缺少团队 ID 或显式 `version: null` 时，不用同名或当前发布版本补猜。
- 轮次或子线程可用 `capture` 区分原生轨迹和部分轨迹。`unpaired_tool_calls` 统计已观察但没有结果的调用；在 Skill 补报里，计数为零也不保证完整。`gaps` 的 `delegated-trace-unavailable` 表示未取得已知子轨迹，`tool-result-unattributed` 表示工具回执不能可靠配对，`tool-content-truncated` 表示保留了调用与结果 ID 但截短了工具正文，`desktop-completion-unconfirmed` 表示已取得稳定的本机轨迹视图、未取得匹配的原生完成事件。未声明覆盖情况的来源可省略此字段。
- 通过原生 ID 验证过的子 Agent 轨迹放在父轮次的 `agent_threads`。`parent_tool_call_id` 指向此轮中的委派调用；如由另一子线程委派，`parent_session_thread_id` 指向之前列出的子线程，调用 ID 必须在该线程中。`agent_id` 指向运行时图中的子 Agent。子线程不会增加独立 Session 或用户轮次计数。
- 便携客户端可在轮次标记 `evolution_eligible: false`。只要对话中有一轮退出，TE 仍归档、分析 Session，但不会把该对话选为团队 Skill 自进化 Evidence。省略字段兼容旧客户端；字段不授予上报权限或租户权限。
- 写入只允许个人 Memory；团队 Memory、团队 Skill 与团队 Resource 对 Agent 只读。
- Context 引用 15 分钟后过期，只能由签发时的 `(tenant_id, user_id)` 使用。

参考 [Session 上报](../api/01-session-ingest.md)、[Agent Context](../api/02-context-workspace.md)、[Skill 拉取](../api/04-skill-sync.md) 与 [Replay Adapter](../api/03-replay-branch.md)。

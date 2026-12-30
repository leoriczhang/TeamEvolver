# 配置 TeamEvolver

## 启动设置

API 和 Worker 启动时读取环境变量；可用 `TEAMEVOLVER_CONFIG_FILE` 指定只读 YAML。环境变量优先。修改启动设置后重启相应服务，用 `teamevolver config show` 查看脱敏后的结果。

| 配置 | 用途 |
| --- | --- |
| `TEAMEVOLVER_PG_DSN`、`TEAMEVOLVER_PG_SCHEMA` | PostgreSQL 连接和应用 Schema；Schema 默认 `teamevolver`。示例见 [环境变量模板](../../../.env.example)。 |
| `TEAMEVOLVER_ENV`、`TEAMEVOLVER_ROLE` | 运行环境与角色；`all` 仅用于 `local`。 |
| `TEAMEVOLVER_API_HOST`、`TEAMEVOLVER_API_PORT` | API 监听地址与端口；默认 `0.0.0.0:52127`。 |
| `TEAMEVOLVER_API_TLS_CERT_FILE`、`TEAMEVOLVER_API_TLS_KEY_FILE` | 同时设置后 API 监听端口直接提供 HTTPS（不再提供 HTTP）；证书与私钥文件路径。 |
| `TEAMEVOLVER_ROOT_API_KEY`、`TEAMEVOLVER_SECRET_MASTER_KEY` | 前者用于管理 API；后者加密已保存的凭证，未设置时使用 Root Key。 |
| `TEAMEVOLVER_LLM_BASE_URL`、`TEAMEVOLVER_LLM_MODEL`、`TEAMEVOLVER_LLM_API_KEY` | 分析模型的服务默认值，可由租户模型配置覆盖。 |
| `TEAMEVOLVER_OV_ENDPOINT`、`TEAMEVOLVER_OV_API_KEY` | 使用 OpenViking 功能时配置服务地址及 Root Key。 |
| `TEAMEVOLVER_SELF_REGISTRATION_ENABLED` | 是否开放控制台自主注册；由部署方按访问策略设置。 |

## 控制台设置

- 「接入中心」管理 MA、数据源和 Runtime 上报。首次接入 MA 可在同一页测试模型、发现资源并开启自动进化。
- 「进化设置」集中配置运行策略、进化链路、阶段模型、回放与发布。自动进化、自动验证和自动发布分别配置。
- 「租户与用户」管理当前租户成员和可选的执行容量。TE 不限制租户的并发会话数或每日进化次数。平台管理员还可管理平台账号和租户。

「租户与用户 → 租户执行限制」可选填 `llm_rpm` 和 `llm_tpm`。两项是同一个租户 Worker 进程内每个模型、端点、凭据组合的滚动 60 秒预算；留空不额外限速。TPM 按文本输入估算加声明的最大输出计算，不含媒体 Token，不能替代供应商配额。模型返回 HTTP 429 时，按响应的 `Retry-After` 延迟同一组合的后续请求；其他能执行的模型不必等它。不同租户或进程共用供应商配额时，仍需上游或共享限流器统一协调。

部署或恢复数据时保留加密主密钥；密钥变化后旧凭证无法解密。租户 Key 只交给对应 Agent，不要当作模型 Key 或服务 Root Key。

## 常见问题

### 经验提炼的三种触发方式有什么区别

在目标租户打开「设置 → 进化设置 → 运行策略」，选择「经验提炼触发方式」，再点「保存运行策略」。

| 选项 | 什么时候会启动 |
| --- | --- |
| 跟随自动进化（默认） | 开启「自动 Skill 进化」时，后台按经验提炼自己的间隔检查已归档会话；关闭时，后台不再自动发起提炼。提炼不用等完整进化跑完，也不使用自动进化的间隔。 |
| 仅手动提炼 | 后台不自动发起提炼。在「Agent 上下文 → 经验库 → 从历史会话提炼」选择目标 Skill 和会话，再启动提炼。 |
| 独立定时提炼 | 后台按经验提炼间隔检查已归档会话，即使「自动 Skill 进化」关闭也会检查。有符合条件的会话才会启动。 |

两种自动提炼模式都使用页面上的「独立经验提炼间隔（秒）」，有符合条件的已归档会话才会启动。如果希望持续沉淀经验，但只在需要时手动发起完整进化，关闭「自动 Skill 进化」，选择「独立定时提炼」。

提炼出有价值的经验后，TE 将其并入对应 Skill 的待发布候选。验证和发布按各自的策略处理。

### 如何处理记录不全的会话

会话详情的「归档证据」列出未配对调用与结果、截断、空白或省略的结果和失败信号。没有工具记录也可能是纯文本任务。会话中的 Skill 链接代表用户点名。对于带路径分隔行的循环读取，TE 还会核对命令、调用 ID 和返回文档的名称。旧归档中的线索不会改写使用记录或版本。

在「经验库 → 从历史会话提炼」中选取目标 Skill，按合并后的会话核对线索。短会话仍需满足原有的用户认可条件。自动提炼继续要求当前版本的使用证据。新客户端对已托管的循环读取可核对安装历史和文档摘要，只有唯一匹配才会上报版本。

### 如何开启方舟 MA 云端研究

在「设置 → 进化设置 → 运行策略」中打开「深度研究」。每个租户默认关闭。原有本地研究授权不会自动升级为云端授权。部署时同时更新 API、Worker 和控制台，不需要新增数据库表、浏览器或研究专用媒体处理依赖。

1. 打开「深度研究」，使用默认的「自动创建或复用」，填写已开通北京区域 MA 管理和调用权限的 Ark API Key，点击「保存运行策略」。也可选择本租户已启用的北京 MA 连接，仅复用它的调用凭证。原已绑定的 Agent 和 Environment 仍使用「手动指定已有资源」。
2. 自动模式下，Worker 查询本租户专用的研究 Agent 和云环境，缺少时创建并回读。页面显示准备进度与结果。TE 通过租户随机标识、名称、用途和权限核对资源，不接管无关的业务 Agent。新 Agent 只启用方舟网页搜索和读取工具，云沙箱使用 limited 网络策略，不挂载业务凭证。保存配置不发起模型研究。如准备失败，核对授权或资源后使用「重新检查」。停用不删除云端资源。
3. 「研究模型」可选填支持的方舟模型 ID 或接入点 ID。自动模式留空默认使用 doubao-seed-evolving，手动模式留空沿用原 Agent 模型。切换模型仅影响之后创建的研究 Session，不改写基础 Agent。候选模型不等于当前 Key 已授权。参见[模型列表](https://ark.volcengine.com/region:cn-beijing/docs/model-parameter-support)与[创建会话](https://ark.volcengine.com/region:cn-beijing/docs/create-session-api)。
4. 「目标与验收标准」支持 1000 字以内的自然语言。例如「客户看完前 10 秒就能说出新旧方案的差异，换一组素材后也能看懂」。留空时按会话反馈推导。MA 自主拆分检索问题，报告围绕实际差距、改进办法和可观察的达标条件展开。Skill 规划也会参考该目标，目标本身不计入团队证据。更改目标或模型后请启动新研究，原报告保留旧版本的设置。
5. 可选公开网页、开源项目、论文和会话参考链接。标准模式最多保留三条建议，深入模式要求补查和对照，最多保留五条。覆盖范围受工具和配额限制。目标或追问中可直接贴公开的 HTTP 和 HTTPS 链接，MA 会优先参考。开启「会话参考链接」后，MA 还可使用会话中用户提供的公开网址。请勿提供内网、带登录凭证或签名的链接。系统自动把已授权的常见图片和视频直链作为方舟多模态输入，按需分析。普通网页链接仍按网页处理。能否读取画面取决于所选模型和素材是否可访问。
6. 资源就绪后，可先保持自动 Skill 进化关闭，在「研究报告」中选择同一连接的 1–10 个合规历史会话，点击「开始研究」。开启自动进化后，单条纠正或参考案例即可触发独立研究。研究和追问可能产生费用。

TE 向 MA 发送有限的脱敏任务和回复片段、目标与验收标准、Skill 名称、可复用方法、追问及已授权的参考链接。不会转发原始会话、工具日志、本地文件或附件内容。脱敏无法保证识别所有敏感业务信息，请按数据授权选择合规会话。链接只做本地格式检查，网络隔离和工具许可依赖云端配置。

Worker 在短任务中提交和核对状态，等待时让出执行名额。TE 只在确认本轮结束后读取结果，以本轮工具回执核对出处与文字引文。视觉观察须对应本轮媒体输入或工具画面回执，仍需人工核对描述准确性。研究 Agent 应在主线程完成关键取证，按每轮请求返回结构化 JSON。工具未暴露相应回执、输出缺字段或无法取证时，可能没有可用建议。可以在最新独立报告中点击「继续研究」，沿用同一个 MA Session 并保留每一轮结果。手动试跑不消费会话、不发布 Skill。正式进化仍需独立会话共证，外部资料不参与回放出题，使用研究建议的候选本轮保留人工发布。

关闭或修改授权后，旧任务在后续检查时停止提交或采纳结果。已经送达的请求无法撤回，云端可能继续运行并计费。需要停止时请在方舟核对并处理对应 Session。标准与深入模式的本地等待上限分别约为 15 与 30 分钟。方舟不可用时不回退到本地搜索、网页渲染或抽帧。

管理员通过 `GET /api/skill-evolution/settings` 获取版本，再以 `PUT /api/skill-evolution/settings` 提交 `revision` 和 `evolve` 补丁。字段包括 `research_enabled`、`research_agent_id`、`research_environment_id`、`research_connection_id`、仅写入的 `research_api_key`、`research_sources`（web、projects、papers、references）、`research_binding`（auto、manual）、`research_model_id`、`research_goal`、`research_depth`（standard、deep）。自动模式不需提交 Agent 和环境 ID。返回 202 时，轮询设置中的 `research_setup.status`（pending、ready 或 failed），可用 `research_recheck: true` 重新检查。凭证省略保留、空字符串清除。服务器需配置加密密钥。用 `POST /api/skill-evolution/research` 提交 `revision`、`session_ids` 和可选 `target_skill`，或提交 `revision`、`previous_job_id`、`instruction` 发起追问。重试同一提交时复用 Idempotency-Key。用 `GET /api/skill-evolution/research` 查看结果。

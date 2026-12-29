# 接入日常开发 Agent

在 Agent 实际运行的机器上使用 `te` 和 `te-connect` Skill。TE 的 API、Worker 和 PostgreSQL 只在中心实例运行，不需要改 Agent 源码、业务仓库或另外安装 TE 服务。

## 1. 准备中心 TE

1. 部署同一版本的 API 与 Worker，先应用 Schema 再升级两种角色。用可达的 HTTPS 地址；如果服务只监听 HTTP，可以用 SSH 端口转发后连接 `http://127.0.0.1:52127`，不能通过明文 HTTP 跨机发送凭证或 Session。
2. 选一个试点租户，给你的控制台账号开通成员权限，并确认该租户有 Account ID、分析模型的实际调用测试已成功。个人试点可在「进化设置 → 运行策略」把不同用户门槛设为 1，保留至少两条独立 Session；同一人跨机器或跨框架仍是一个用户。已有 MA 证据范围的租户建议先使用独立试点租户，不改变 MA 策略。
3. 开启自动 Skill 进化，保持发布模式为手动。是否自动验证独立设置；普通 Agent 需要单独绑定 [Replay Adapter](../api/03-replay-branch.md) 才能执行真实回放。不要把无回放记录当成验证通过。

## 2. 安装并引导式配置 Skill

**普通成员**：选择所属租户，打开「工作台 → 我的 Agent」，下载本页的 `te-connect` 并生成个人 Key。在本机配置向导中填入页面显示的 TE 地址、租户 ID、Agent 用户 ID 和个人 Key，选择 Runtime 后保存。回到「我的 Agent」刷新列表，核对机器和 Runtime。个人 Key 仅授权本人在当前租户接入，默认 90 天，也可在生成时选择「长期有效」。两种 Key 都能在同页单独撤销。下文「接入中心」的租户 Key 路径供管理员使用。

优先使用 `te-connect.zip`，其中包含 Skill 和同版本的客户端，不需要另装 CLI、配置 PATH 或安装 TE 服务端依赖。接入机需有 Python 3.10+。离线发布包 `app.tar` 包含该 ZIP，也可以在 TE 仓库构建：

```bash
python3 scripts/te_client_zipapp.py te.pyz --skill-zip te-connect.zip
```

同一台机器可接入多个 TE 实例或租户。在本机配置窗口选择「新增连接」，或运行
`te --profile NAME configure`。每个连接独立保存地址、租户和 Key。自动上报优先使用最具体的项目范围；
同等范围命中多个连接时暂停上报。用 `te connections --project /绝对项目路径 --runtime trae`
查看实际目标。多个连接可以共用工具的 Skills 目录。同名 Skill 会分别安装，后安装的一份会显示带连接名的本地名称，例如 `workflow-my-team`。

在运行 Codex 的机器上解压 ZIP，得到 `~/.agents/skills/te-connect/SKILL.md`；Claude Code 可使用 `~/.claude/skills/`，Trae 使用 `~/.trae-cn/skills/te-connect/SKILL.md`（`TRAE_SKILLS_DIR` 可覆盖目录）。如果已安装过 `te-connect`，更新原来的安装位置。

- **WorkBuddy**：在桌面端「[专家·技能·连接器 → 技能 → 添加技能 → 上传技能](https://www.workbuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Skills-Market)」导入 ZIP，或将解压后的 `te-connect` 放入代码项目的 `.codebuddy/skills/`。TE 的用户级安装和同步目录默认为 `~/.codebuddy/skills`。会话由本地会话 JSONL 自动采集（`~/.workbuddy/projects`、`~/.workbuddy-ai/projects`、`~/.codebuddy/projects`），无需 Skill 上报；可用 `te capture source-root --runtime workbuddy DIR` 覆盖默认根目录。
- **豆包工作**：在「[插件·技能·伙伴 → 技能 → 添加 → 上传技能](https://www.doubao.com/work/docs/zh-cn/articles/081010973544-skills)」导入解压后的整个 `te-connect` 文件夹，选择「本地电脑」，在新任务里用 `/` 或 `@` 调用。同步到普通目录后仍需在客户端导入团队 Skill。客户端自动读取独立版及 LarkShell 版的 workspace `.sessions`。在受支持的 LarkShell 版上，须由本地任务请求把原生会话 ID 与项目路径匹配，进入空闲窗口后才上报；不从时间或工具输出猜项目。在受支持的独立版上，用本机工作区操作日志核对项目和轮次，保留滚动轨迹丢掉的轮次。传输日志没有保留完成包时，核对应用本机日志中同一次运行的成功接收、派发和队列清空事件来确认完成；这些事件不代替工具回执。上报前持久排队，断网恢复不用重新手报。需要覆盖目录时用 `te capture source-root --runtime doubao-work DIR`。

**管理员分发**：在当前租户的「设置 → 接入中心 → Runtime 主动上报 → 链接智能体」点「下载租户接入包」，发给成员。包里已带入 TE 地址、租户名称和 ID、现有租户 Key、以及部署已配置的证书指纹。「查看 Agent 接入信息」仍提供手工复制方式。成员安装收到的包后，新开 Agent 会话说：

> 安装并配置 TE Skill。

Skill 会运行自带客户端的 `configure` 命令，打开本机配置窗口。使用租户接入包时，已有账号的成员选「使用已有账号」，输入原来的 Agent 用户 ID 和密码。没有账号的成员选「注册新账号」，填写未被占用的 ID，设置并确认自己的密码（8 到 128 个字符）。没有系统初始密码。换电脑时，打开同一团队的接入包，用这组账号和密码接入；旧账号没设过密码，请管理员在原账号上设置。首次配置默认勾选 Trae、Codex、豆包工作，默认自动同步已发布的团队 Skill。能识别当前项目时，只在该项目自动上报新会话（工具内容会脱敏）并参与自进化；没有项目时，默认关闭自动上报和自进化参与。系统从运行向导的电脑识别本地目录；有特殊需求可在「可选设置」调整：

- Agent Runtime：支持多选，见下方各运行时的接入方式。只有所选范围内的新会话可自动上报；
- 会话上报方式：关闭自动上报（仍可手动上报）/ 仅手动上报 / 自动上报新会话；选自动上报时再选「当前项目」或「本机所有项目」；
- 团队 Skill 同步：关闭 / 按需手动同步 / 自动同步已发布的团队 Skill；
- 团队 Skill 自进化：不参与 / 参与（仅当前项目会话作为进化证据）/ 参与（本机所有项目会话作为进化证据）。

窗口提交时会校验地址、证书、租户、用户 ID 和 Key。注册和验证密码都使用接入包预填的地址，内网部署可使用 HTTP；客户端不保存密码。注册时遇到已占用的 ID 会提示使用已有账号或换一个 ID。已有 TE 账号也可用个人 Key 接入。Key 不回显、不写入页面状态、Skill 或业务仓库。保存时在已知的 Skills 目录安装或更新 `te-connect`，豆包工作通过客户端导入。偏好终端或无浏览器环境可运行 `configure --terminal` 使用交互式问答；重新运行 `configure` 或 `te ui` 可管理已保存的配置。不同租户或独立连接使用不同的 `--profile`（放在子命令前）。配置完成后可运行 `te status` 查看已启用的能力、Runtime、作用范围与 `skill_reporting`（不输出密钥）。

开源包不预填任何部署信息。客户端只用 HTTP 查公开接入提示（`GET /api/agent-connect`），不在该连接上发密码、Key 或 Session。TE 在同一主机公布 HTTPS 时，客户端会自动探测。受信 HTTPS 不需要证书文件或指纹。对于内网 IP 上的自签证书，管理员可为受信网络启用首次人工确认；用户只在终端确认一次，不必把证书或指纹发给 Agent。更严格的环境请用管理员通过可信渠道提供的 `--fingerprint` 或公开 CA PEM（`--certificate`），在运行 `configure` 时传入。客户端不会自动信任变更后的证书。若没有可用 HTTPS，请管理员按[部署指南](../guides/02-deployment.md#为-agent-提供-https-入口)开启并公布入口；也可用已建立的本机 SSH 隧道。

配置后，同一机器的项目共用连接；自动上报只在配置窗口选择 `auto` 并确认的范围内生效，不补传历史。若 Codex 提示 Hook 待审阅，在 Codex CLI 的 `/hooks` 中审阅并信任 TE 的 `Stop` Hook，再开新会话。若重启后采集进程停止，可以请 Agent 再执行一次 `configure` 或 `te ui` 重新打开配置窗口；不会安装开机服务。租户的「自动 Skill 进化」是独立设置，由管理员在「进化设置 → 运行策略」中开启，不会随接入或上报自动打开。原有显式命令 `setup --url ... --tenant ...` 与 `capture enable ...` 仍可用于脚本或单项目授权。下文的 `te` 可替换为 `python3 /绝对路径/te.pyz`。

中心只替换 `te-connect.zip` 时，下载入口会提供新版。要让已安装的客户端自动更新，管理员还需[发布签名版本并接入更新渠道](../guides/07-client-updates.md)。接入后，采集进程或 Agent 执行 `te status` 时会定期后台检查；已校验版本会在下次启动时生效，运行中的采集进程会完成当前轮再切换。旧版首次升级需手动替换 `te-connect.zip` 内的文件或重新导入；原连接配置独立保存，无需重填 Key。团队 Skill 自动同步仍只更新团队库发布的 Skill。

团队 Skill 与本机同名时，如果整个目录与团队发布版一致，同步会恢复托管，不改文件也不做备份。内容不同时默认保留本机副本。若明确要改用团队版本，先运行 `te --profile PROFILE skills sync --replace-local --preview`；确认预览后去掉 `--preview`。也可以在向导「可选设置 → 团队 Skill 同步」里一次性勾选「同名 Skill 使用团队版本」。被替换的副本会备份，其他连接管理的 Skill 不受影响。

在已订阅签名渠道的机器上验证未签名的本机开发包时，用单独的 `TEAMEVOLVER_CLIENT_HOME` 启动它，并在其中配置本机测试连接；不要停用现有渠道或复用它的凭证。自动采集只授权新建的验证目录，避免误传生产项目或历史会话。

## 3. 逐项目开启后台采集

自动安装 Hook 当前支持 Linux/macOS；其他环境可以使用标准 Session v2 文件导入。已有连接、明确授权一个项目后，Agent 可直接执行：

```bash
te capture enable --project /absolute/path/to/project --runtime codex --tenant pilot
```

Claude Code 使用 `--runtime claude-code`。此命令只在所选项目的 `.claude/settings.local.json` 安装 Hook，不修改用户级 `settings.json`。审阅 Hook，若界面提示工作区信任，由用户确认。新的授权只覆盖所选 Runtime 下的该项目目录及其子目录，不改变已有授权。也可以手动分步配置：

```bash
te capture allow /absolute/path/to/project
te capture install --runtime codex
te capture install --runtime claude-code
te capture run
```

按本机实际使用的 Agent 安装 Hook。Codex 在交互会话用 `/hooks` 审阅并信任 TE 的 `Stop` Hook；仅写入配置不会执行。根据运行时提示启用后打开新会话。Codex 与 Claude Code 的 Hook 只记本地接入标记；后台进程负责读取并上报。保持 `te capture run` 运行，可交给本机进程管理器。`te capture flush` 可单次处理到期标记。Codex 按已完成轮次并在空闲约五分钟后上报；Claude Code 正常结束时可提前处理，未退出时也走空闲窗口。不采集授权前的轮次、未授权目录或尚未完成的轮次。Antigravity、Codex、Claude Code、DeepSeek Harness 和 TRAE CLI 可在验证父调用与本机子轨迹后，附上已完成子 Agent。无法证明关联的子会话不会当作独立 Session 上报。网络或服务暂不可用时重试；不反复投递不支持的格式。`te capture deny /absolute/path/to/project` 停止该范围的新采集和待上报；已上传的记录不受影响。`te capture uninstall --runtime RUNTIME` 只移除该配置中由当前客户端登记的 Hook。

默认上报经本地规则脱敏的用户输入、回复、工具调用和结果；不发送附件、模型推理和原始 Session 文件。若项目不允许发送工具正文，可选 `--tool-content omit`，仍保留调用与结果的对应关系、失败状态和已识别的 Skill 使用证据。脱敏不是保密证明；不要给无权转交内容的项目开启自动采集。可先用 `te session preview` 或 `te session preview-import` 在本地核对，再用 `te session submit` 确认。团队 Skill 目录反映轮次开始时已核验的安装版本；如果轮中同步了新版本，实际使用版本仍由原生加载或读取的正文和安装记录共同核验。正文对应多个版本时保留「版本未知」，不用开场或当前版本补猜。可用 `te status --runtime RUNTIME` 查看该运行时已经核验的团队 Skills。单项正文有脱敏及长度限制，超大批次按完成轮次拆发；单轮超限见 `te capture gaps`。

### 对账及补齐历史轮次

会话页默认按原会话分页展示。展开查看各批正文、发生和入库时间；切到「按归档批次」可以导出或建数据集。旧数据没有可验证的原会话标识就单列；没有逐轮标识的合计显示为「各批合计」。

Codex 和 Claude Code 的后台进程每五分钟检查曾经由已授权 Hook 记录、现已空闲的原文件。如果授权仍有效且文件仍在，只补服务端尚未接收的授权内轮次。旧版游标只有与现有授权和原文件精确匹配才接管。这两类文件的断网待发标记不会因超过 72 小时被丢弃。`te capture gaps` 查看本机观察到的授权前轮数及需要复查的异常；这些数字不是服务器掌握的总轮数。

在原电脑上运行以下命令。只对账时不写 `--preview-dir`；要预览授权起点之前的缺口，额外加 `--include-history`。对账和创建预览均不会上传正文。

```bash
te session reconcile --source-id 原会话指纹 --preview-dir ./te-review --include-history
te session submit ./te-review/实际生成的预览文件.json
te session reconcile --source-id 原会话指纹
```

也可用 `te session reconcile 原文件 --runtime codex --id 原生会话ID` 指定来源。`accepted` 表示已受理，`archived` 表示轮次已在归档中核对到；`before_authorization` 不会自动补传，`needs_review` 不会猜测覆盖范围。提交前会再次检查是否已受理，部分重叠须重新对账。来源文件已删除、授权已撤销，或服务端不可达时不宣告补齐。

### 无 Hook 的工具：任务结束后自动上报

Trae、DeepSeek Harness 和千问办公在没有原生采集时使用 `te-connect` 的任务收尾检查；WorkBuddy 与豆包工作由本地轨迹自动采集。向导为不支持原生 Hook 的 Trae 版本保留收尾规则。其余工具由 Agent 通过支持的设置导入 Skill、添加并核对收尾规则。Skill 补报在归档里标记为「部分轨迹」；缺少工具回执不等于没有发生调用。TRAE IDE 的本地项目也可能由云端 Agent 执行，不保证触发本地 Hook。客户端不会因只看到原生启动事件就丢掉补报：先本地排队，有原生受理回执时不重传，否则按已观察内容补报。

如果 `.trae/hooks.json` 已存在，但「设置 → Hooks → 项目」仍只显示「创建」，在该项目窗口运行「开发人员: 重新加载窗口」，再回到「项目」页审阅并开启「已配置的 Hooks」开关。「创建」会尝试新建文件，并不等于启用已有配置。无需覆盖文件或关闭沙箱。`te capture recent` 会在新受理回执中列出部分轨迹轮数与未配对调用数；如果 IDE 没有发出某次调用的结束回调，TE 保留真实的调用并标记部分轨迹，不伪造回执。

新开本地会话后，Agent 在实质任务收尾时按实际工具和项目确认授权，只把尚未上报的已完成交互写入私有临时 JSON，并按选定连接执行：

```bash
python3 /绝对路径/te-connect/scripts/te.pyz --profile PROFILE session report \
  --runtime RUNTIME --project /absolute/path/to/project --file /tmp/te-report.json
```

`session report` 只在当前 profile 的 `capture.mode` 为 `auto`、Runtime 已配置、项目在授权范围内时接受上报，自动丢弃授权时间之前的轮次，沿用本地脱敏和 `tool_content` 策略，不补传历史，也不接受凭摘要编造的记录。`te status` 的 `skill_reporting` 会列出当前由 Skill 自主上报的 Runtime。

千问办公使用 `--runtime qwenwork`。先在客户端的新本地任务里运行 `te status`，确认可访问同一份本机配置，再用新任务的 Session 受理回执核对渠道。即使工作区已有多个 Session，混合补报也会跳过已由授权原生轨迹覆盖的轮次。保留 Runtime 提供的原生 `session_id`、`turn_id` 和轮次时间；未暴露则不编造。云端任务不会继承本机配置。

### 其他桌面与终端 Agent

在 `configure` 中选对应 Runtime，先授权一个项目并打开新会话。Linux/macOS 可自动安装本地 Hook 和插件。

| 运行时 | 接入入口和范围 |
| --- | --- |
| Trae `trae` | TRAE CLI 从 `$TRAECLI_HOME/sessions`（默认 `~/.trae/cli/sessions`）采集已完成的原生轮次；后台进程使用不同环境时，执行 `te capture source-root --runtime trae DIR`。支持本地 Hook 的 IDE/Agent 可用 `capture enable` 把 Hook 写入所授权项目的 `.trae/hooks.json`，也支持用户目录下的 `hooks.json`。在 [TRAE 设置 → Hooks](https://docs.trae.cn/ide_automate-actions-with-hooks) 中审阅并启用对应配置；项目级 Hook 还要求该目录受信任。保留现有运行方式，不为上报关闭沙箱。仅写入文件不代表会触发。开新任务并回读实际入库，未收到事件时保留 Skill 补报。 |
| Antigravity `antigravity` | App、CLI 或 IDE 使用[原生 Hook](https://antigravity.google/docs/hooks)。向导在 `~/.gemini/config/hooks.json` 加独立的命名 Hook，团队 Skill 默认为 `~/.gemini/config/skills`。新开已授权的本机会话；客户端按 Hook 和原生 JSONL 配对完成轮次、工具事件与已核实的子 Agent，也识别 `/skill` 的原生激活。不会读取私有会话库或改变运行时的信任设置。 |
| OpenCode `opencode` | 使用 [OpenCode 2](https://opencode.ai/v2/docs/) 桌面版或 CLI。`capture enable --runtime opencode --project ABSOLUTE_PATH --tenant TENANT` 只在该项目的 `.opencode/plugins/` 安装服务端插件。重新打开项目；未加载时重启 OpenCode 服务（包括共享后台服务）。插件采集正常完成的本地轮次；由父任务和原生导出共同确认的已完成子 Agent 附在父轮次。不采集 1.x、Fork 或独立子会话。 |
| Cursor `cursor` | 使用 [Cursor Desktop Agent Chat](https://cursor.com/docs/agent/hooks) 单目录工作区，并允许本地用户 Hook。按会话和生成 ID 配对输入、答复和工具结果。仅在原生生命周期事件和工具 ID 能验证子 Agent 及其答复时才附上子轨迹；缺失的子轨迹标为不完整，不把完成摘要当答复。不采集 Tab 或 Cloud Agent。 |
| 千问办公 `qwenwork` | 已验证的桌面 Flash 本地任务使用原生 SQLite 轨迹，只读 `~/.qwenworkcn/.harness/flash-cli/qwenwork/qwenwork.db` 中已授权工作区的新完成轮次。剥离桌面注入的上下文；能与父工具调用匹配的已完成子 Agent 附在父轮次，不读取桌面账号库。不同目录可用 `te capture source-root --runtime qwenwork DIR` 显式指定。已配置企业 HTTP Hook 时优先用 Hook；无法核验原生来源时保留部分轨迹补报。在桌面端「[技能](https://help.aliyun.com/zh/qwenwork/skills-3)」导入 ZIP 可使用 Skill 工作流。 |
| Qoder `qoder` | Qoder 桌面版读取原生轨迹的活动分支，按原生用户轮和工具调用关联并行回执。[Qoder CLI](https://docs.qoder.com/cli/hooks-reference) 使用生命周期 Hook，按提示信任项目。若 CLI 用了 `--config-dir DIR`，用 `te capture install --runtime qoder --config DIR/settings.json` 安装到同一目录，并通过 `te capture source-root --runtime qoder DIR/projects` 选择记录目录。`DIR` 使用绝对路径。此适配器不覆盖 QoderWork。 |
| Hermes Agent `hermes-agent` | 在向导所用的同一个 `HERMES_HOME` 或 CLI profile 下执行 `hermes plugins enable teamevolver-default`（将 `default` 换成 TE profile 名），在授权项目开新 CLI 会话。不采 Gateway 或由另一 CLI 进程续开的历史会话。 |
| Pi Agent `pi-agent` | 使用 [Pi Agent 扩展](https://docs.pi.dev/latest/extensions)，重启或重载扩展。只采 `agent_settled` 时活动分支的已完成轮次；识别已观察到的 `/skill:NAME` 激活，但不把展开的 Skill 正文作为用户输入上报。 |
| ZCode `zcode` | 使用 [ZCode 4.2.1](https://zcode.z.ai/cn/changelog) 或随包 Agent。匹配授权工作区的桌面 Session 以 `~/.zcode/cli/db/db.sqlite` 的原生完成记录为准，只读采集；前台和后台子 Agent 的回执、Skill 使用也按原始父调用归档。即使已安装 [Hook](https://zcode.z.ai/cn/docs/hooks) 也不双采；`~/.zcode/cli/config.json` 的 Hook 用于不属于该会话库的 Session。TE 不读取模型请求日志。 |
| Kimi Code `kimi-code` | 桌面端只读监听 `$KIMI_CODE_HOME/sessions`（默认 `~/.kimi-code/sessions`）的本机主 Agent 日志。先启动 TE 采集进程，再在已授权项目开新任务；不补传桌面历史。[Kimi Code CLI 2.10.1](https://moonshotai.github.io/kimi-code/zh/release-notes/changelog.html) 仍用 `$KIMI_CODE_HOME/config.toml` 的 `Stop` Hook，安装需 Python 3.11+。若采集进程使用不同的 Kimi 目录，先执行 `te capture source-root --runtime kimi-code ABSOLUTE_SESSIONS_DIR`。 |

后台采集用 `te capture recent` 查回执，再用 `te session status EXTERNAL_ID` 查归档状态。`te capture gaps` 中的 `turn_unavailable` 表示收到轮次完成标记，但无法匹配可上报轮次。千问办公个人版补报使用 `session report` 返回的回执。

### 千问办公企业 Hook 接收器

先给千问办公授权指定的测试项目，再运行 `te --profile PROFILE capture qwenwork-hook-config` 和 `te --profile PROFILE capture qwenwork-hook-serve`，同时保持普通采集 worker 运行。前一个命令返回私有配置文件的位置，企业管理员将对应事件的数组配置到[企业 Hook 设置](https://help.aliyun.com/zh/qwenwork/hooks-integration)。文件包含独立的回环回调密钥，不是 TE Key；不要复制进聊天或项目仓库。仅在企业客户端的现有策略允许它访问同机回环接收器时使用，不要为此更改信任或网络控制。接收器不是公网转发器。管理员须用新任务核对实际入库；生成配置或启动监听都不代表企业客户端已交付事件。

### DeepSeek Harness

开启 `auto` 后默认扫描 `$DSH_HOME/sessions`（默认 `~/.dsh/sessions`）下的明文 `session*.jsonl` 与 `session*.jsonl.zstd`；后者需要本机 `zstd` 可执行文件。不会改写 Harness 的原始存储。文件 Skill 提供器默认兼容 `$DSH_AGENTS_HOME/skills`（默认 `~/.agents/skills`）；自定义 provider 时选实际目录。可显式指定另一个会话根目录：

```bash
te capture source-root --runtime deepseek-harness /absolute/path/to/plain-session-root
te capture allow /absolute/path/to/project
te capture run
```

已存在 Session 续聊时，只发送授权后的新轮次。SQLite 仍需逻辑 JSONL 导出、标准 Session v2 导入或 Skill 自主上报；兼容的 Codex/Claude Hook 不替代原生记录。可用 `te session preview ... --runtime deepseek-harness --id ID --out PREVIEW` 检查明文或可解压的原生文件。

## 4. 双机验收和日常操作

1. 在两台机器的授权项目中各完成一次真实任务。用 `te capture recent` 查看本地受理回执，`te session status EXTERNAL_ID` 核对中心是否分析归档。等待期间看 `te doctor` 的最近轮询和退避结果。相同任务重试不应重复受理，同一运行时 Session 的后续轮次不会增加独立 Session 门槛计数。
2. 在控制台或用 `te manage evolution preview` 核对证据与候选，不把受理或归档误认为进化通过。用 `te manage candidate show --id ID` 审阅来源、差异和候选修订。管理员可查看命令帮助并用独立登录操作；候选发布必须显式确认。
3. 发布后，在各机器执行 `te skills pull --runtime codex --name SKILL --preview`，再去掉 `--preview` 安装；Claude Code 换对应 runtime，Harness 指定目的目录。核对相同版本和 `tree_sha256`，在新 Agent 会话使用新版本。客户端不覆盖手写、本地修改或其他配置管理的 Skill；不会自动删除本机副本。

`te manage --help` 覆盖 Session、进化、候选、Skill 版本、数据集、回放、Memory、挖掘、任务、统计、MA 和设置的命名工作流。命令输出 JSON；`--preview` 只列调用目标和请求字段，不表示服务端验证通过；`--wait` 查询任务结果状态，仍需核对具体业务结果。服务部署、Schema、Root Key 和可信 Replay Adapter 源码由运维独立管理。跨运行时隔离 True Replay 不会随采集入口自动开启。

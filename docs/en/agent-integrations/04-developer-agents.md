# Connect everyday coding Agents

Install `te` and the `te-connect` Skill on the Agent's execution host. The central TE instance runs the API, Worker, and PostgreSQL. You don't need to modify Agent source code or your project repository, or install another TE server.

## 1. Prepare the central TE instance

1. Apply the Schema before upgrading both roles to the same version. Use a reachable HTTPS URL. For a server listening on HTTP, forward its port over SSH and use `http://127.0.0.1:52127`; do not send credentials or Sessions over cross-machine plaintext HTTP.
2. Choose a pilot tenant, grant the console user membership, and verify the tenant Account ID and a successful live test of the analysis model. For a solo pilot, set the distinct-user minimum to 1 under **Evolution Settings → Runtime Policy** while retaining at least two independent Sessions. One person remains one user across runtimes and machines. Use a separate pilot tenant rather than changing existing MA evidence ranges.
3. Enable automatic Skill evolution and keep publication manual. Automatic validation is a separate switch. Real execution for a custom Agent needs an independently configured [Replay Adapter](../api/03-replay-branch.md). Do not treat a missing Replay result as a passing validation.

## 2. Install and configure the Skill with the guided wizard

**Members:** Select your tenant and open **Workspace → My Agents** (我的 Agent). Download the bundled Skill and generate a personal Key. In the local configuration wizard enter the TE address, tenant ID, Agent user ID and personal Key shown on the page. Select runtimes, save, then refresh the connected list to verify your machine and runtimes. The Key is bound to your tenant and user. It expires after 90 days by default, or you can choose **No expiration** when creating it. Each Key can be revoked on the same page. The Integration Center tenant Key flow below is for administrators.

Use `te-connect.zip` to get both the Skill and its client without installing a separate CLI, changing `PATH`, or installing TE server dependencies. The execution host needs Python 3.10+. The offline `app.tar` release includes the ZIP, or you can build it from the TE repository:

```bash
python3 scripts/te_client_zipapp.py te.pyz --skill-zip te-connect.zip
```

To connect this machine to more than one TE instance or tenant, select **新增连接**
in the local settings window or run `te --profile NAME configure`. Each
connection stores its own address, tenant and Key. Automatic reporting picks
the most specific project scope and pauses on ties. To check the destination,
run `te connections --project /absolute/project --runtime trae`. Connections can
share a Skill directory. Same-named Skills install side by side; later copies
get a distinct local name such as `workflow-my-team`.

On the Codex execution host, extract the ZIP so `~/.agents/skills/te-connect/SKILL.md` exists. For Claude Code, use `~/.claude/skills/`; for Trae, `~/.trae-cn/skills/te-connect/SKILL.md` (override the directory with `TRAE_SKILLS_DIR`). If already installed, update the existing installation.

- **WorkBuddy:** In the desktop app, use [Experts · Skills · Connectors → Skills → Add Skill → Upload Skill](https://www.workbuddy.cn/docs/workbuddy/From-Beginner-to-Expert-Guide/Function-Description/Skills-Market) to import the ZIP, or put the unpacked `te-connect` under `.codebuddy/skills/` in a code project. TE defaults to `~/.codebuddy/skills` for user-level installation and sync. Sessions are captured automatically from local session JSONL (`~/.workbuddy/projects`, `~/.workbuddy-ai/projects`, `~/.codebuddy/projects`) with no Skill report needed; override the default root with `te capture source-root --runtime workbuddy DIR`.
- **Doubao Work:** Under [插件·技能·伙伴 → 技能 → 添加 → 上传技能](https://www.doubao.com/work/docs/zh-cn/articles/081010973544-skills), import the unpacked `te-connect` folder. Select **本地电脑** (local computer) and invoke the Skill with `/` or `@` in a new task. Files synced to a generic folder still require in-app import. The client watches workspace `.sessions` in both standalone Doubao Work and LarkShell. On supported LarkShell builds it matches the actual conversation ID to the local task request's project and waits for the idle window. It does not infer the project from timing or tool output. For the supported standalone build it reads locally logged workspace operations to verify the project and turn. If the transport no longer retains the completion packet, matching local receipt, dispatch and queue-drain events confirm completion for that same run. These events do not supply missing tool results. Completed packets are queued before transmission; a transient outage does not require another report. `te capture source-root --runtime doubao-work DIR` overrides discovery.

**Administrator distribution:** Under **Settings → Integration Center → Runtime push → Connect Agents**, choose **Download tenant package** and share it with members. It includes the TE address, tenant name and ID, the current tenant Key, and the configured certificate fingerprint, if any. The manual copy option remains available. After installing the received package, members open a new Agent Session and say:

> Install and configure the TE Skill.

The Skill runs the bundled client's `configure` command. With a tenant package, choose **使用已有账号** and enter an existing Agent user ID and password, or choose **注册新账号**, enter an unused ID, and set and confirm a password of 8 to 128 characters. There is no initial password. On another computer, open the same team's package and use the same ID and password. If your account has no password, ask the administrator to set one on your existing account. New browser configurations preselect Trae, Codex, and Doubao Work. Published team Skills sync automatically by default. When a project is known, new Session reporting with redacted tool details and participation in team Skill evolution default to that project only. Without a project, both are off by default. The wizard gets the local directories from the computer running it. Change the defaults under **可选设置** if a project needs a narrower scope:

- Agent runtime (multi-select): choose the runtimes you use and follow their setup steps below. Only new Sessions in the authorized scope are eligible for automatic reporting;
- Session reporting: off (manual reporting still available), manual only, or automatic reporting of new Sessions; automatic reporting then asks for current project only or all projects on this machine;
- team Skill sync: off, manual on demand, or automatic sync of published team Skills;
- team Skill self-evolution: do not participate, participate with current-project Sessions as evidence, or participate with all projects on this machine as evidence.

The window verifies the address, certificate, tenant, user ID, and Key before saving. Account setup uses the address in the package, including HTTP for internal deployments. The client never stores the password. Existing users can also connect with a personal Key. Keys are never echoed or stored in the Skill or repository. Re-running `configure` or `te ui` manages the same profile; use a different `--profile` before the subcommand for another connection. After configuration, run `te status` to inspect enabled capabilities, `skill_reporting` runtimes, and scopes without printing secrets.

The open-source bundle contains no deployment settings. HTTP is used only for the public hint (`GET /api/agent-connect`), never for a password, key, or Session. The client probes HTTPS advertised on the same host. Normally trusted HTTPS needs no certificate file or fingerprint. For a self-signed certificate on a private IP, an operator can enable first-use confirmation on a trusted network. The user confirms in their terminal without sharing a certificate or fingerprint with the Agent. For stricter environments, pass `--fingerprint` or a public CA PEM (`--certificate`) obtained from the operator over a trusted channel to `configure`. Changed certificates are not accepted automatically. If there is no usable HTTPS, [ask the operator to enable and advertise it](../guides/02-deployment.md#expose-https-for-agents), or use an existing localhost SSH forward.

After configuration, projects on the same machine reuse the connection; automatic reporting applies only to the scope selected and confirmed in the wizard, without backfilling history. If Codex requests Hook review, review and trust the TE `Stop` Hook in the Codex CLI's `/hooks` and start a new Session. If the process stops after a reboot, ask the Agent to rerun `configure`; no system service is installed. Automatic Skill evolution is a separate tenant policy an admin can enable under **Evolution Settings → Runtime Policy**, not something enabled by connecting or reporting. The legacy explicit `setup --url ... --tenant ...` and `capture enable ...` commands remain available for automation or single-project authorization. Substitute `python3 /absolute/path/te.pyz` for `te` in the following examples.

Replacing `te-connect.zip` updates the download link. For installed clients to update automatically, the operator must also [publish signed releases and enroll clients in the update channel](../guides/07-client-updates.md). After enrollment, the capture worker or an Agent running `te status` checks in the background. A verified release is used on the next launch; a running capture worker switches after its current cycle. Older installs need a one-time manual replacement or reimport of `te-connect.zip`. The saved connection is stored separately, so there is no need to reenter the Key. Team Skill sync still only updates Skills published to the team library.

When a same-named local Skill directory matches the verified team release exactly, sync restores its managed record without touching the files or making a backup. Copies that differ are kept by default. To explicitly replace them, first run `te --profile PROFILE skills sync --replace-local --preview`. Review the plan, then omit `--preview` to apply it. The setup window offers the same one-time choice under team Skill sync. Replaced copies are backed up; Skills managed by other connections are preserved.

On a machine enrolled in a signed channel, test an unsigned local development build under a separate `TEAMEVOLVER_CLIENT_HOME` with its own local connection. Do not disable the existing channel or reuse its credentials. Authorize only the new test project, not production projects or their history.

## 3. Opt projects into background collection

The automatic Hook installer supports Linux and macOS. Use Session v2 file import in other environments. With a saved connection and explicit authorization for one project, the Agent can run:

```bash
te capture enable --project /absolute/path/to/project --runtime codex --tenant pilot
```

Use `--runtime claude-code` for Claude Code. This command installs Claude Code's Hooks in the selected project's `.claude/settings.local.json` without changing the user-level `settings.json`. Review the Hooks and follow the runtime's workspace trust prompt, if shown. The new authorization covers that directory and its descendants for the selected runtime only. Existing authorizations remain unchanged. For manual, step-by-step setup:

```bash
te capture allow /absolute/path/to/project
te capture install --runtime codex
te capture install --runtime claude-code
te capture run
```

Install only the Hooks you need. In interactive Codex, use `/hooks` to review and trust the TE `Stop` hook; writing the configuration alone doesn't run it. Follow the runtime's trust prompts and start a new Session. The Codex and Claude Code Hooks write local markers; the worker reads transcripts and calls TE. Keep `te capture run` active, optionally under a process manager. `te capture flush` processes due markers once. Codex reports completed turns after roughly five minutes of inactivity. Claude Code can report earlier on normal exit and also uses the idle window if left open. Unfinished turns, unauthorized projects, and turns before opt-in are excluded. Antigravity, Codex, Claude Code, DeepSeek Harness, and TRAE CLI can attach completed child work when local records verify the delegation and both scopes. An unlinked child is never reported as an independent Session. Temporary network and service failures are retried. Invalid or unsupported content is not retried indefinitely. `te capture deny /absolute/path/to/project` stops new and pending collection for that scope, not records already submitted. `te capture uninstall --runtime RUNTIME` removes only the installed Hook command from the selected configuration.

By default, the client submits locally redacted prompts, replies, and tool calls and results. It omits attachments, reasoning, and raw transcript files. `--tool-content omit` drops tool bodies while keeping call/result IDs, failure status, and locally verified Skill evidence. Redaction is best effort; enable only projects whose content you can share. Use `te session preview` or `te session preview-import` to inspect what will be sent, then confirm with `te session submit`. The team catalog describes the verified installs at turn start. If a Skill changes during the turn, TE uses the native read or activation contents and the local install history to verify the version actually used. When observed contents match more than one version, TE keeps the actual version unknown rather than substituting the opening or current catalog version. Use `te status --runtime RUNTIME` to view the verified installs for one runtime. Text fields are bounded. Oversized batches are split by completed turn; inspect a single-turn overflow with `te capture gaps`.

### Verify and recover missing turns

The Sessions page groups client batches by original conversation. Expand a conversation to inspect each archive; switch to archive batches to export or select records for a dataset. Counts from legacy batches without native turn IDs are labeled as sums.

The Codex and Claude Code worker rechecks idle transcripts previously observed by an authorized hook every five minutes. It repairs only missing turns within the current authorization. It retains file-based pending markers across network outages longer than 72 hours. `te capture gaps` shows local evidence of gaps and pre-authorization turns. On the original computer, run `te session reconcile --source-id FINGERPRINT` to compare completed native turns with TE receipts. Add `--preview-dir ./review --include-history` to **prepare** missing authorized-project history locally. Review each preview and use `te session submit FILE` to confirm its transfer. Reconcile again to distinguish accepted turns from archived turns. A missing source, conflicting evidence or unavailable receiver does not count as a successful repair.

### Task completion reporting for tools without Hooks

Trae, DeepSeek Harness, and QwenWork use the completion check in `te-connect` as a fallback. Prefer native events when present. The wizard retains Trae's completion rule for builds that lack native hooks. A Skill fallback is marked as a partial trajectory in the archive; a missing tool result is not evidence that no tool ran.

A local TRAE IDE workspace can still run a cloud Agent, which may not emit a local Hook. If a native Hook has started but delivery is not confirmed, the client keeps the Skill report locally. It prefers a native receipt when it arrives and falls back to the observed partial report when no native delivery is pending.

If `.trae/hooks.json` already exists but **Settings → Hooks → Project** only shows **Create**, run **Developer: Reload Window** in that workspace and return to the **Project** tab. Review and enable the existing **Configured Hooks** switch. **Create** tries to make a new file; it does not activate the existing one. Do not overwrite the file or disable sandbox execution. `te capture recent` shows counts of partial turns and unpaired calls for newly accepted batches. If the IDE omits a tool's result callback, TE preserves the call and marks the turn partial instead of fabricating a result.

In a new local Session, the Agent checks authorization for the actual tool and project at task completion, and sends only completed, previously unreported turns from a private temporary JSON file:

```bash
python3 /absolute/path/te-connect/scripts/te.pyz --profile PROFILE session report \
  --runtime RUNTIME --project /absolute/path/to/project --file /tmp/te-report.json
```

Other coding Agents can use the same command. `session report` accepts uploads only when the profile uses `auto`, the runtime is configured, and the project is authorized; it drops turns older than the authorization, applies local redaction and `tool_content` policy, never backfills history, and rejects invented summaries. `te status` lists Skill-driven runtimes under `skill_reporting`.

Use `--runtime qwenwork` for QwenWork. Run `te status` from a new local task in the app to check access to the saved profile, then verify the receipt. The fallback skips turns already present in the authorized native journal, including in a mixed report from a reused workspace. Preserve the verified native `session_id`, `turn_id`, and turn start where available; never fabricate missing records. Cloud tasks do not inherit the local profile.

### Other desktop and terminal Agents

Select the runtime in `configure`, authorize a pilot project, and start a new Session. The local hook and plugin installer runs on Linux/macOS.

| Runtime | Setup and scope |
| --- | --- |
| Trae `trae` | TRAE CLI reports completed local rollouts from `$TRAECLI_HOME/sessions` (default `~/.trae/cli/sessions`). If the worker has a different environment, set `te capture source-root --runtime trae DIR`. For IDE/Agent builds with native Hooks, `capture enable` writes `.trae/hooks.json` in the authorized workspace; user-level `hooks.json` is also supported. Review and enable the selected configuration in [TRAE Settings → Hooks](https://docs.trae.cn/ide_automate-actions-with-hooks); project Hooks also require a trusted workspace. Keep the existing execution mode; do not disable the sandbox for reporting. Verify native delivery with a new task, not just a configured file; keep Skill fallback when native events are unavailable. |
| Antigravity `antigravity` | The App, CLI, and IDE use [native Hooks](https://antigravity.google/docs/hooks). The wizard adds a separate named hook in `~/.gemini/config/hooks.json`; the default Skill directory is `~/.gemini/config/skills`. Start a new authorized local conversation. The client correlates completed turns, tool events, verified child runs, and native slash-Skill activations against the JSONL. It does not read the private conversation database or change runtime trust settings. |
| OpenCode `opencode` | Use [OpenCode 2](https://opencode.ai/v2/docs/) on the desktop or CLI. `capture enable --runtime opencode --project ABSOLUTE_PATH --tenant TENANT` installs a server plugin only under that project's `.opencode/plugins/`. Reopen the project; if needed, restart the server, including a shared background service. The plugin reports successfully completed local turns and attaches verified completed children to their originating turn. V1, independent child Sessions, and forks are excluded. |
| Cursor `cursor` | Use [Cursor Desktop Agent Chat](https://cursor.com/docs/agent/hooks) in a single-folder workspace and permit local user Hooks. The adapter joins prompts, answers, and tool results by conversation and generation. It attaches delegated work only when the native lifecycle and tool IDs verify the child and its response. A missing child is marked as partial, not inferred from the completion summary. Tab and Cloud Agent are excluded. |
| QwenWork `qwenwork` | Supported desktop Flash tasks use the runtime's read-only local SQLite journal (`~/.qwenworkcn/.harness/flash-cli/qwenwork/qwenwork.db`), restricted to new completed turns in authorized workspaces. TE strips injected host context and attaches completed child Agents to the verified parent tool call. It does not read the account database. Override the journal directory with `te capture source-root --runtime qwenwork DIR`. Configured enterprise HTTP Hooks take precedence; the Skill fallback stays partial when no native source can be verified. Import the ZIP in [Skills](https://help.aliyun.com/zh/qwenwork/skills-3) for Skill workflows. |
| Qoder `qoder` | Qoder Desktop uses its native active-branch journal and joins parallel receipts by native prompt and tool call. For the [Qoder CLI](https://docs.qoder.com/cli/hooks-reference), trust the project when prompted. With `--config-dir DIR`, run `te capture install --runtime qoder --config DIR/settings.json` and `te capture source-root --runtime qoder DIR/projects` with absolute paths. QoderWork is outside this adapter. |
| Hermes Agent `hermes-agent` | In the same `HERMES_HOME` or Hermes profile chosen for setup, run `hermes plugins enable teamevolver-default` (replace `default` with the TE profile name), then start a new CLI Session in the authorized project. Gateway sessions and old sessions resumed by a different CLI process are excluded. |
| Pi Agent `pi-agent` | Use the [Pi extension API](https://docs.pi.dev/latest/extensions) and reload or restart after setup. The extension collects completed turns on the active branch at `agent_settled`, including observed `/skill:NAME` activations without copying the injected body into the prompt. |
| ZCode `zcode` | Use [ZCode 4.2.1](https://zcode.z.ai/en/changelog) or its bundled Agent runtime. TE reads `~/.zcode/cli/db/db.sqlite` read-only for matching authorized desktop Sessions. It attaches verified foreground and background child receipts and Skill use to the original parent call. The journal remains authoritative with user [Hooks](https://zcode.z.ai/en/docs/hooks) installed; lifecycle Hooks in `~/.zcode/cli/config.json` handle sessions not owned by it. TE does not read model request logs. |
| Kimi Code `kimi-code` | Desktop watches the local main Agent wire journal under `$KIMI_CODE_HOME/sessions` (default `~/.kimi-code/sessions`) read-only. Start TE's capture worker before opening a new authorized local task; Desktop history is not backfilled. [Kimi Code CLI 2.10.1](https://moonshotai.github.io/kimi-code/en/release-notes/changelog.html) uses a `Stop` hook in `$KIMI_CODE_HOME/config.toml`; installing it requires Python 3.11+. If the worker uses a different Kimi home, set `te capture source-root --runtime kimi-code ABSOLUTE_SESSIONS_DIR` before starting the task. |

Use `te capture recent` to find a background receipt, then `te session status EXTERNAL_ID` to check the archive. In `te capture gaps`, `turn_unavailable` means an observed completion marker could not be matched to a reportable turn. For the personal QwenWork fallback, use the `session report` receipt.

### QwenWork enterprise Hook receiver

After authorizing a QwenWork test project, run `te --profile PROFILE capture qwenwork-hook-config` and `te --profile PROFILE capture qwenwork-hook-serve`. Keep the ordinary capture worker running. The first command returns the location of a private file containing per-event arrays for the [enterprise Hook settings](https://help.aliyun.com/zh/qwenwork/hooks-integration). It has a separate loopback secret, not the TE Key. Do not copy it to chat or a repository. Use only when the enterprise client's existing policy permits callbacks to a same-machine loopback listener. This is not a public relay. An enterprise administrator must configure and verify delivery; an installed listener alone proves nothing about the client's events.

### DeepSeek Harness

With `auto`, the client watches plain `session*.jsonl` and `session*.jsonl.zstd` under `$DSH_HOME/sessions` (default `~/.dsh/sessions`). Compressed journals require the local `zstd` executable; the client does not change the Harness store. The default Skill destination is `$DSH_AGENTS_HOME/skills` (or `~/.agents/skills`); choose the actual directory for a custom Skill provider. To watch an alternate root:

```bash
te capture source-root --runtime deepseek-harness /absolute/path/to/plain-session-root
te capture allow /absolute/path/to/project
te capture run
```

Resumed Sessions contribute only newly authorized turns. SQLite still needs a logical JSONL export, verified Session v2 import, or Skill-triggered reporting. Compatibility Hooks cannot replace native journaling. Preview a selected plain or readable compressed file with `te session preview ... --runtime deepseek-harness --id ID --out PREVIEW`.

## 4. Verify the two-machine workflow

1. Finish a real task on each host in an opted-in project. Run `te capture recent` for local acceptance receipts and `te session status EXTERNAL_ID` to confirm central analysis and archive. Use `te doctor` for polling and failure details. Retries must not create another receipt for the same input; resumed turns do not increase the count of distinct original Sessions.
2. Check Evidence and candidates in the console or with `te manage evolution preview`. Acceptance or archiving does not establish that the Session qualified. Use `te manage candidate show --id ID` to review sources, differences and the candidate revision. Administrators operate under a separate interactive login and explicitly confirm publication.
3. Once released, run `te skills pull --runtime codex --name SKILL --preview`, then without `--preview` to install. Select the corresponding runtime for Claude Code or a destination for Harness. Compare version and `tree_sha256`, then use it in a new Agent Session. The client won't overwrite a handwritten, locally edited or differently managed Skill, or automatically remove an installed copy.

`te manage --help` enumerates named workflows for Sessions, evolution, candidates, Skill versions, datasets, replay, Memory, mining, jobs, statistics, MA, and settings. Commands return JSON. `--preview` describes the local request without running it; `--wait` checks the background job, not the domain outcome. Server deployment, Schema, Root Keys, and trusted Replay Adapter source remain operator-controlled. Capture does not turn on cross-runtime True Replay.

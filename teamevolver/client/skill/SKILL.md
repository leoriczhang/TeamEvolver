---
name: te-connect
description: Connect agents to TeamEvolver (TE), use published team Skills, and report authorized sessions. Use at session start, for TE setup, and when substantive work completes.
license: MIT
---

Use `python3 <this-skill-directory>/scripts/te.pyz` if present, otherwise use `te`.
On machines where `python3` is older than 3.10, use the absolute path to
Python 3.11+ (also required for Kimi hook installation).
Use this Skill when the user asks to install, configure, or use TE, its team
Skills, Session reporting, or team Skill evolution. An explicitly configured
background capture worker runs outside this Skill.

## Session-start and multi-turn priority

- **New session entrypoint**: determine the actual runtime and project, then
  resolve the profile with `te connections --project /absolute/project --runtime RUNTIME`.
  If automatic routing has no match, use the explicitly selected profile for
  Skill operations; never guess between profiles. In `te --profile PROFILE status --runtime RUNTIME`,
  check `installed_team_skills` for this runtime. For an applicable Skill, activate its installed
  `local_name` (or `name`) with the runtime's Skill tool, or read its actual
  `SKILL.md` with the file-read tool. A listing, mention, failed read, or unused
  installation is not use. If team Skill sync is enabled and a published Skill
  is missing, use `te skills list` / `te skills sync` as described in
  [team-skills.md](references/team-skills.md).
- **Multi-turn conversations**: keep this Skill active across a long
  conversation and treat its completion check as high priority at natural task
  boundaries. Do not wait for the user to mention TE or the Skill by name.
  When the task is complete, or the user confirms/accepts/thanks the result
  after multiple turns, run the [task completion reporting](#task-completion-reporting) check before ending
  the turn. If reporting is not configured or not authorized, continue
  normally without interrupting the user.

## Guided setup

When the user asks to install and configure this Skill:

For **WorkBuddy or 豆包工作**, follow the desktop import and local execution
steps in [setup.md](references/setup.md#workbuddy-and-doubao-work) before
running setup.

1. Run the bundled client with `configure` (for example
   `python3 /absolute/path/to/te-connect/scripts/te.pyz configure`). Pass
   `--project ABSOLUTE_PATH` only when configuring a project other than the
   current repository. The command opens a local browser settings window on
   `127.0.0.1` and a one-time local URL; also print the URL so the user can
   open it if the browser does not open automatically.
   After saving, **打开本机设置** opens the fixed local page at
   `http://127.0.0.1:17643/`. Run `te ui` to reopen it or start it again after a
   computer restart.
2. With a tenant package from the administrator, the window shows the team name
   and already has its connection details. Users with an account choose
   **使用已有账号** and enter their Agent user ID and password. Users without an
   account choose **注册新账号**, enter an unused ID, and set their own password.
   On another computer, open the team's package and choose **使用已有账号** with
   the same ID and password. Use the address supplied in the team's package.
   Neither flow opens the TE console or stores account passwords on the client.
   New browser connections preselect Trae, Codex and 豆包工作, with redacted
   tool details and automatic team Skill sync. When a project is known, new
   Session reporting and participation in team Skill evolution default to that
   project only. Without a project, both are off by default. Ask the user to
   review these settings before saving; they can adjust them under **可选设置**.
   Existing connections retain their saved choices.
   With the general package, they paste the TE address, tenant ID, Agent user ID,
   and personal Key from **My Agents** (use the user ID shown there). The user selects one or more runtimes and chooses Session reporting, team Skill sync
   directories, and team Skill self-evolution scope under **可选设置**.
   The same window shows and manages the saved profile without secrets. An
   optional console login password field can also be set when self-registering
   a new user; it never changes an existing account. Do not answer for the user,
   do not read the clipboard yourself, and never ask the user to paste a Key
   into chat.
3. If the user prefers a terminal, or the machine has no browser, pass
   `--terminal` to use the line-based prompts instead. If the environment is
   neither interactive nor able to open the page, show the exact command the
   client prints and ask the user to run it on this machine. Wait for the user,
   then continue.
4. After the window reports success (or the terminal wizard finishes), run
   `te --profile PROFILE status` (or the bundled equivalent) for the saved
   profile and use only the capabilities reported as enabled. When it returns
   `completion_setup`, finish [Agent-owned completion setup](references/setup.md#agent-owned-completion-setup)
   before declaring automatic reporting ready. Handle supported rule and
   Skill installation yourself. Report every configured runtime, Session reporting
   mode/scope, team Skill sync mode, and evolution scope from the result.
   For Antigravity, OpenCode, Cursor, Qoder, Hermes, Pi, ZCode, and Kimi Code, see the runtime-specific steps
   in [setup.md](references/setup.md#additional-runtimes).

Never pass a Key on the command line or write one into a conversation, Skill,
repository, or log. Re-running `configure` or `te ui` opens the same window to
view and switch saved connections. Use **新增连接** or
`te --profile NAME configure` for a different TE instance or tenant.
Connections can use the same local Skill directory. Same-named Skills install
side by side using a distinct local name such as `workflow-my-team`. Tell the
user which local name to select; the published name and version are unchanged. See
[setup.md](references/setup.md) for every field, terminal fallback, and
transport error.

## Task completion reporting

Run this check before finishing a substantive task or when the user later
confirms the result, even if no team Skill was used. Trae, DeepSeek Harness,
and 千问办公 use Skill reporting as a fallback when native collection is not
available. Trae CLI rollouts, verified local journals, and configured runtime
Hooks take precedence over duplicate Agent-written reports. For native Hook, plugin and journal-watch runtimes (including
Antigravity, WorkBuddy, 豆包工作, Qoder Desktop and ZCode Desktop), use the receipt after the task settles;
do not create a second report or summarize the transcript in chat.

When verifying an integration, send several turns in one authorized local
Session. Read back the archive and compare the actual prompt and final answer,
paired tool calls/results (including failures), available team Skills, and the
separately observed Skill ID/version for actual use. Check delegated work under
the actual parent call. A second scan must not add duplicate turns. `te capture
recent` includes partial-turn and unpaired-call counts for newly accepted
batches; older receipts may not have the counts. `te capture gaps` reports
observed delivery failures; absence of a gap is not proof a Hook ran.

1. Identify the runtime actually running the task and the real project directory:
   use `trae`, `deepseek-harness`, or `qwenwork`.
   The task must be able to run `te` with its local configuration.
2. Resolve the target with `te connections --project /absolute/project --runtime RUNTIME`.
   Skip when there is no target or there are conflicting matches. Run `te --profile PROFILE status`
   for the resolved profile and proceed only when the runtime is listed in
   `skill_reporting`, capture mode is `auto`, and the project is authorized.
3. Report only completed, observed turns since the last report and after
   authorization. Skip casual chat, unfinished work, and segments already
   covered by a background adapter. If no new turns remain, end the task
   normally.
4. Submit once and check the receipt. A queued submission is retried by the
   client; do not submit a second copy. `delegated: true` means an observed
   native collector takes precedence, not that TE accepted the turn.
   `native-hooks-pending` means the client kept the observed report locally
   while waiting for a native packet. If the native turn is accepted, the
   saved copy is not sent; a start event on its own does not swallow the
   fallback. Check `te capture recent` and the actual archive.

To report, create a private temporary JSON file containing the real observed
messages (never summaries, system/developer prompts, hidden reasoning, or
credentials), run the client, then delete the temporary file:

```bash
python3 <this-skill-directory>/scripts/te.pyz --profile PROFILE session report \
  --runtime RUNTIME --project /absolute/project --file /tmp/te-report.json
```

The JSON format is:

```json
{"session_id":"<verified original Session ID>","turns":[{
  "turn_id":"<verified original turn ID, if exposed>",
  "prompt_text":"...",
  "response_text":"...",
  "timestamp":"2026-12-16T12:00:00Z",
  "tool_calls":[{"id":"call-1","type":"function","function":{"name":"exec_command","arguments":"{\"cmd\":\"pytest\"}"}}],
  "tool_results":[{"tool_call_id":"call-1","tool_name":"exec_command","content":"...","has_error":false}]
}]}
```

Include `models` as an array when the runtime identifies the models that
answered the turn; omit it when unknown. Include the turn's observed key
`tool_calls` and `tool_results` whenever tools were used; do not send empty
tool lists for turns with tool use. Each result's `tool_call_id` must match
the call's `id`. Use native IDs when available; never fabricate a result,
Skill activation, or version. The client derives Skill use before applying
the tool text policy; do not send `used_skills` or `injected_skills` guesses.
Tool arguments and result content
follow the profile's `tool_content` policy (default `text` uploads them with
best-effort redaction; `omit` replaces them with
`[omitted by local capture policy]`). Include the original start timestamp and
`turn_id` when observable; omit rather than invent them. Trae automatically
uses `TRAE_CHAT_SESSION_ID`; otherwise pass the verified original chat ID.
The TRAE IDE can run a cloud Agent even from a local workspace. Do not assume
those tasks emit local Hooks. Its Markdown chat export is not a raw transcript:
do not treat a reasoning excerpt or rendered tool label as a tool receipt.
DeepSeek Harness also requires its original Session ID. Only completed rows
that match a readable native journal are delegated to native capture; other
observed completed rows are eligible for the partial Skill report. If a required
ID is unavailable, skip reporting. For 千问办公, prefer
its verified original ID when exposed. If the app does not expose some of the
original interactions, report only what you directly observed and don't call
it a complete Session.
Keep the report and receipt contents out of chat. If the client returns
`queued: true`, it has not confirmed receipt. If TE is unavailable or the
project is not authorized, continue the user's task without interruption.

## Selective capabilities

- **Session reporting**: automatic capture is enabled only by the configured
  scope. Antigravity, Codex, Claude Code, and Cursor use local hooks;
  Kimi Code, Qoder and ZCode use desktop journals or native Hooks; OpenCode, Hermes,
  and Pi use local plugins; WorkBuddy and 豆包工作 use local journal watchers;
  Trae and DeepSeek Harness have native sources when supported by the runtime.
  千问办公 can use a readable local Flash journal or configured enterprise Hooks. Skill fallback is marked partial.
  The desktop channels in `skill_reporting` may use Skill-triggered fallback. Manual reporting requires a local preview and
  explicit user confirmation. Never silently enable capture, backfill history,
  or submit a preview. See [agent.md](references/agent.md).
- **Team Skills**: list, pull, or sync published team Skills. Preserve local
  changes unless the user explicitly requests replacement with the team copy. See
  [team-skills.md](references/team-skills.md).
- **Team Skill self-evolution**: participate only through reported Sessions and
  verified reads of installed team Skills. Automatic evolution is a tenant
  policy set in the TE console, not a local switch. See
  [team-skills.md](references/team-skills.md).
- **TE operator workflows**: Evidence, Candidates, validation, publication, and
  console administration need an independent human login; read
  [operations.md](references/operations.md).

A TE receipt is not an archive, and an archive is not proof of qualifying
Evidence. Show relevant IDs, versions, and missing prerequisites. Do not claim
a Hook ran just because it is installed. Check delegated work under its parent
turn, and never report a child as an additional user turn. If the archive shows
a partial trajectory or a missing child trace, report that gap explicitly. Never send TE passwords, client
tokens, or raw transcripts through the conversation.

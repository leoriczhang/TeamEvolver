# Configure TeamEvolver

## Startup settings

The API and Worker read environment variables at startup. `TEAMEVOLVER_CONFIG_FILE` can point to a read-only YAML file. Environment variables take precedence. Restart the affected service after a change and use `teamevolver config show` to inspect redacted settings.

| Setting | Purpose |
| --- | --- |
| `TEAMEVOLVER_PG_DSN`, `TEAMEVOLVER_PG_SCHEMA` | PostgreSQL connection and application schema, which defaults to `teamevolver`. See the [environment template](../../../.env.example). |
| `TEAMEVOLVER_ENV`, `TEAMEVOLVER_ROLE` | Deployment environment and runtime role; `all` is available only in `local`. |
| `TEAMEVOLVER_API_HOST`, `TEAMEVOLVER_API_PORT` | API bind address and port; default `0.0.0.0:52127`. |
| `TEAMEVOLVER_API_TLS_CERT_FILE`, `TEAMEVOLVER_API_TLS_KEY_FILE` | Set both to serve HTTPS directly on the API port (HTTP is not served); paths to certificate and private key files. |
| `TEAMEVOLVER_ROOT_API_KEY`, `TEAMEVOLVER_SECRET_MASTER_KEY` | The first authenticates service management calls. The second encrypts saved credentials and falls back to the Root Key if unset. |
| `TEAMEVOLVER_LLM_BASE_URL`, `TEAMEVOLVER_LLM_MODEL`, `TEAMEVOLVER_LLM_API_KEY` | Service defaults for the analysis model. Tenants can override them. |
| `TEAMEVOLVER_OV_ENDPOINT`, `TEAMEVOLVER_OV_API_KEY` | OpenViking endpoint and Root Key when using its features. |
| `TEAMEVOLVER_SELF_REGISTRATION_ENABLED` | Controls self-registration in the console. Set it to match your access policy. |

## Console settings

- Use **Integration Center** for MA, data sources, and Runtime push. The first MA setup tests the model, discovers resources, and optionally enables automatic evolution on the same page.
- Use **Evolution Settings** for run policy, the pipeline, stage models, Replay, and publication. Automatic evolution, validation, and publication are separate settings.
- Use **Tenants and Users** to manage members and optional execution capacity. TE imposes no per-tenant quota on concurrent sessions or daily evolutions. Platform administrators can also manage platform accounts and tenants.

Under **Tenants and Users → Tenant execution limits**, optionally set `llm_rpm` and `llm_tpm`. Each is a rolling 60-second budget for each model, endpoint, and credential combination within one tenant Worker process. Leaving a field blank applies no additional rate limit. TPM uses an estimate of text input plus the declared maximum output; media tokens are not included, so this is not the provider quota. An HTTP 429 pauses subsequent requests to the same combination according to `Retry-After`, without delaying other eligible models. Provider quotas shared by tenants or processes still need upstream enforcement or a shared limiter.

Keep the encryption key when deploying or restoring data. Saved credentials cannot be decrypted with a changed key. Give the tenant key only to the corresponding Agent; model and service Root Keys serve different purposes.

## Frequently asked questions

### How do the three experience distillation modes differ?

Select the target tenant, then open **Settings → Evolution Settings → Run Policy**. Choose an experience distillation trigger mode and save the run policy.

| Mode | When distillation starts |
| --- | --- |
| Follow automatic evolution (default) | While **Automatic Skill Evolution** is on, the background scheduler checks archived Sessions on the distillation schedule. Turning off automatic evolution stops new automatic distillation runs. Distillation does not wait for a full evolution run to finish or use its interval. |
| Manual only | The background scheduler does not start distillation. Open **Agent Context → Experience Library → Distill from Historical Sessions**, choose the target Skill and Sessions, and start a run. |
| Independent schedule | The background scheduler checks archived Sessions on the distillation schedule even if **Automatic Skill Evolution** is off. It starts a run only if eligible Sessions are available. |

Both automatic modes use the experience distillation interval and start a run only when eligible archived Sessions are available. To keep collecting experience while starting full evolution runs manually, turn off **Automatic Skill Evolution** and choose **Independent schedule**.

TE adds useful notes to the target Skill's pending Candidate. Validation and publication follow their own policies.

### How do I review incomplete Sessions?

Session details show unmatched calls and results, truncated or missing output, and failure signals. A turn without tools may be text-only. A Skill link records a request. For looped reads with path delimiters, TE compares the command, call ID, and returned document name. These leads leave archived usage and version records unchanged.

Select the target Skill under **Experience Library → Distill from Historical Sessions** and inspect leads grouped by conversation. Short Sessions still require user approval evidence. Automatic distillation still requires evidence of current-version use. Updated clients compare managed loop reads with installation history and document digests and report a version only for a unique match.

### How do I enable cloud research with Ark Managed Agents?

Open **Settings → Evolution Settings → Run Policy → Deep research**. Each tenant starts with cloud research disabled. Previous local research settings grant no cloud access. Update API, Worker and console together. No new database tables, local browser or research media packages are required.

1. Enable deep research, keep automatic creation or reuse selected, enter an Ark API Key with Beijing MA management and execution permissions and save the policy. Alternatively, reuse only the credential of an enabled Beijing connection in the current tenant. Existing explicit Agent and Environment bindings stay in manual mode.
2. The Worker checks for a tenant-owned research Agent and cloud Environment and creates missing resources. It verifies names, a random tenant identifier, purpose and permissions. The new Agent enables only Ark web search and fetch. Its cloud sandbox uses limited networking with no business credentials. Saving does not start research. Check permissions or resources and use Recheck after a failure. Disabling does not delete cloud resources.
3. Optionally specify a supported model or endpoint ID. The automatic default is doubao-seed-evolving. An empty manual selection keeps the bound Agent model. Model overrides apply to new research Sessions without modifying the base Agent. Suggested models do not guarantee account access. See [supported models](https://ark.volcengine.com/region:cn-beijing/docs/model-parameter-support) and [Session creation](https://ark.volcengine.com/region:cn-beijing/docs/create-session-api).
4. Describe your desired outcome and acceptance criteria in up to 1,000 characters. For example, a new customer should be able to explain the change after the first ten seconds, even with a different sample. Leave this blank for MA to infer the goal from feedback. MA chooses queries and compares the evidence with the requested outcome. Skill planning uses the goal as guidance only. Changing goals or models requires a new study. Existing reports retain their original settings.
5. Choose public pages, projects, papers and Session references. Standard mode keeps up to three suggestions. In deep mode TE sets no overall cap on study duration, rounds, tool calls, findings or cost. You can paste public HTTP or HTTPS links directly into the goal or follow-up. The Session references option additionally enables public links supplied by users in archived Sessions. Do not include private, credential-bearing or signed URLs. TE automatically sends supported public image and video links as native multimodal inputs. Web pages remain web references. Visual analysis depends on model support and media accessibility.
6. Once ready, select eligible Sessions from one connection in Research reports (up to 10 in standard mode). Keep automatic Skill Evolution off for a manual trial. With automatic evolution enabled, a newly archived correction or reference can trigger a standalone study. Ark may charge for research and follow-ups.

**How does a deep study finish?**

1. The main MA Session identifies gaps and creates questions with acceptance criteria and alternative explanations. The Agent investigates each question using the supplied examples and original sources. Search snippets only help locate sources.
2. Each review uses a fresh Session of the same Agent to reread sources and identify counterexamples. TE checks both sets of receipts. Open research requires supporting evidence from a different hostname with a different quote and an explicit link between the claims. Distinct hosts alone cannot establish independent authorship. Reference-only studies may rely on a single supplied source and flag that limitation.
3. Once a suggestion passes review, further investigation requires a new question linked to that suggestion and distinct actions depending on the answer. The Agent revisits specific gaps until it has an answer, exhausts available sources or repeats a search without new evidence. Reports retain unresolved gaps. The main Session prioritizes only reviewed suggestions and explains the tradeoffs. Synthetic text comparisons check ordering and the presence or absence of text. Evaluate actual effects separately in Replay.

TE sends bounded redacted excerpts of the task and replies, desired outcome and acceptance criteria, Skill name, proposed methods, follow-up instructions and authorized reference links. During formal evolution, deep studies also include redacted Skill headings and a file count. TE omits full Skill packages, full transcripts, raw tool logs, local files and attachment contents. Redaction cannot detect every sensitive business fact. Select only authorized Sessions. Local checks validate URL syntax. Configure network and tool restrictions in the cloud.

The Worker submits a short request and yields its slot between status checks. TE reads results only when the current turn completes. It checks citations against that turn’s tool receipts. Visual observations require matching media input or tool evidence from the current turn and still need review. The Agent should gather key evidence on the main thread and follow the requested JSON format. Missing receipts or fields can yield an empty report. Continue from the latest standalone report to reuse the MA Session and retain all versions. Manual studies consume no evidence and publish nothing. Formal evolution still requires independent Sessions. Research is excluded from Replay Case generation and the cycle retains manual publication for research-assisted Candidates.

**How do I turn research into a Candidate?** For the latest standalone report targeting an existing Skill, select Preview Skill changes and confirm a new Candidate or merge into the open draft. Send `revision` and `job_id` to `POST /api/skill-evolution/research/candidate` for a preview, then include the returned `preview` fingerprint to confirm. Each report applies once. The Candidate's SKILL.md contains instructions and checks, with sources attached to the review points. Revising a draft clears its previous evaluation and leaves the published version unchanged. An administrator can stage a draft from one Session. Automatic evolution still requires independent Session evidence for the selected method and verified research rules. If MA is unavailable, stored Candidate snapshots remain reviewable. Restore the connection and verify the cloud version before evaluation or publication.

**Cost and cancellation**　Deep studies incur usage charges on Ark. Platform quotas, model context, request format and per-transfer safeguards still apply. Standard mode waits approximately 15 minutes per turn. Expand a job in Research reports and select Stop research. The Worker stops scheduling work and requests an interrupt only for the verified active turn. Disabling or changing the grant stops old jobs at the next permission check. Requests already delivered may keep running and incur charges. Check the Session on Ark if interruption is unconfirmed. A cloud failure never starts local search, rendering or video processing.

Administrators read `GET /api/skill-evolution/settings` then send `revision` and an `evolve` patch to `PUT /api/skill-evolution/settings`. Fields include `research_enabled`, `research_agent_id`, `research_environment_id`, `research_connection_id`, write-only `research_api_key`, `research_sources` (web, projects, papers, references), `research_binding` (auto or manual), `research_model_id`, `research_goal`, `research_depth` (standard or deep). Automatic setup needs no resource IDs. On a 202 response poll `research_setup.status` in settings (pending, ready, failed). Send `research_recheck: true` to check resources again. Omit a credential to retain it or send an empty string to remove it. Server-side encryption must be configured. Submit `revision`, `session_ids` and optional `target_skill` to `POST /api/skill-evolution/research`, or use `revision`, `previous_job_id`, and `instruction` to continue. Reuse the Idempotency-Key when retrying the same request. Submit only `stop_job_id` to the same endpoint to stop a study. Read progress, diagnosis, question outcomes and the final decision with `GET /api/skill-evolution/research`.

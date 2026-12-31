# Team Skills and self-evolution

When a local Skill's entire directory matches the verified team release, sync
restores its managed record without rewriting or backing up the files. This
also works after reconnecting. Copies with different contents are kept by
default. Check the per-Skill state; a skipped copy is not a managed install.

## Sync published team Skills

The profile stores the team Skill sync mode and install directory chosen in
`configure` / the local settings window (`features.team_skills`, including
per-runtime `dests`). Modes:

- `off`: no team Skill sync is configured.
- `manual`: the user or Agent runs a sync when needed.
- `auto`: the local background worker refreshes published team Skills
  periodically; results are recorded in `skills-sync.json`.

Commands:

- `te skills list`: list published team Skills and versions.
- `te skills sync`: sync all published team Skills into the configured
  directory (supports `--dest` and `--preview`).
- `te --profile PROFILE skills sync --replace-local --preview`: preview
  replacing same-named local copies with the published versions from this
  connection. Run without `--preview` only at the user's explicit request.
  The original copies are backed up privately; Skills owned by another
  connection and symlinks are not overwritten.
- In the browser setup, **可选设置 → 团队 Skill 同步** offers the same
  one-time choice: **同名 Skill 使用团队版本（本机旧版会备份）**. It is off by default.
- `te skills pull --name NAME --runtime RUNTIME`: preview or install selected
  Skills in that runtime's configured directory with full verification.
- `te status --runtime RUNTIME`: check verified installed team Skills for the
  runtime actually executing the task.

Installs are tracked in the profile's managed index. Registration of matching
copies takes effect from the sync, not retroactively. Explicit replacements also
verify the published bundle hash. Never manually edit a managed team Skill to
silence a conflict.
On a full sync, an explicit deletion or merge notice removes an older, unchanged
installation from this profile. A missing catalog entry alone does not remove it.

## Participation in team Skill self-evolution

`features.evolution` records whether this profile participates and its scope:

- `none`: reported Sessions are not intended as evolution evidence.
- `project`: only Sessions from the configured current project are used as
  evidence; automatic reporting is limited to that project when participation
  is enabled.
- `global`: Sessions from all authorized projects on this machine may be used as
  evidence.

With `none`, TE still accepts authorized reports and can analyze them, but the
conversation is excluded from team Skill Evolution Evidence. This applies to
new reports; it does not rewrite earlier archives. If a queued upload is still
unconfirmed when its Evidence scope narrows, the client holds it for review
instead of retrying it under the old scope or rewriting its bytes.

Sessions become evidence only after they are reported and analyzed by TE. The
archive distinguishes the **available team Skill catalog** (verified managed
installs) from **actual use** (successful native Skill activation or a recorded
read of `SKILL.md`, including a standalone local Skill). A local Skill with the
same name is not automatically a team version. The client links observed reads
to the original tool event and only pins a team version when it can verify the
bundle and execution evidence. Omit mode keeps the evidence/IDs without the
tool bodies. The available catalog is taken at turn start. If a sync runs
during the turn, the native tool result and local install history can verify
the version actually used. If more than one installed version has the same
observed contents, the client does not guess the version.
When ZCode Desktop returns a native unchanged-file receipt, the same Session's
previous complete read can verify the version without replacing the receipt text.
Keep team Skill bundles intact and actually load the applicable
Skill; don't list it as used merely because it was synced.

The TE console's tenant-level automatic evolution switch and publication policy
are separate from this client configuration. If the user asks why no new
candidate appeared, point them to the TE console (**Evolution Settings → Runtime
Policy**) and show the configured profile status; do not claim evolution is on
merely because reporting is enabled.

## File access evidence

Keep the published directory structure. Use the file that fits the current
decision and check its stated conditions before following the instructions.
An experience note can apply at task selection, at a specific stage, or only
after an observable state change. Search results are leads. Open the relevant
note or reference to see its constraints.

For managed installs the client can report relative file paths, action types,
call IDs and available version digests even when tool bodies are omitted.
Search hits, reads and script runs are separate observations. None establishes
a quality improvement by itself. Do not open unrelated files to generate receipts.

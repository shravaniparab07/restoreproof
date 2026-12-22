# Model and reasoning effort policy

**Task:** M-T1

## Policy

- Use **High** reasoning effort for verifier correctness, backup/restore executor safety, and repair policy. These areas control recovery verdicts, touch sensitive artifacts, or gate changes; require careful threat and failure analysis.
- Use **Medium** reasoning effort for implementation tasks with specified scope and acceptance criteria. Resolve interfaces, edge cases, and tests against those criteria.
- Use **Low** reasoning effort for documentation updates and commit hygiene. Check claims, file references, scope, diff, and required commit metadata.

These are forward-looking task-selection guidelines. They do not establish what effort was used in past tasks. Record the model identifier and effort only from session metadata such as `/status`; do not infer either from task difficulty, commit authorship, or output quality.

## Task record

| Task | Model | Effort | Rationale | Rework required | Outcome |
| --- | --- | --- | --- | --- | --- |
| Verifier correctness, executor safety, or repair policy (policy) | Record the actual session model; no model is prescribed by this policy | High (recommended) | These decisions determine pass/fail integrity and safety boundaries | Revisit when a safety boundary, deterministic verdict, or failure case is unclear; add focused evidence/tests where applicable | Policy recommendation; not a claim about a completed task |
| Specified implementation task (policy) | Record the actual session model; no model is prescribed by this policy | Medium (recommended) | Balance careful implementation against explicit scope and acceptance criteria | Rework unmet acceptance criteria and associated tests | Policy recommendation; not a claim about a completed task |
| Documentation or commit hygiene (policy) | Record the actual session model; no model is prescribed by this policy | Low (recommended) | Work is bounded by source facts, requested wording, and repository checks | Correct inaccurate claims, broken references, scope drift, or commit metadata | Policy recommendation; not a claim about a completed task |
| P1–P9 historical tasks | Not recorded | Not recorded | Historical session metadata is unavailable in the repository evidence | Cannot be assessed from model/effort metadata | Historical model identifiers and effort settings were not recorded; none are inferred here |
| M-T1 | GPT-6 is named in the current session context; `/status` is unavailable in this interface | Not exposed; Low is the policy recommendation for documentation work, not a recorded setting | Documentation-only model/effort policy and evidence record | None identified for this documentation task; no application code was involved | This policy file was created. Actual effort setting could not be recorded |

## Metadata availability

The requested `/status` inspection could not be performed because this interface exposes no `/status` command or status tool. The current session context identifies the Codex agent as based on GPT-6, but supplies no reasoning-effort setting. Historical P1–P9 model identifiers and effort settings were not recorded. These gaps are explicit and are not filled by inference.

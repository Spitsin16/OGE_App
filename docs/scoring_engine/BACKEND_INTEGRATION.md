# Stage 1 — closed written tasks (1–34)

`backend.app.scoring.closed_adapter.closed_attempt_evidence` converts trusted
backend rows to immutable scoring evidence. It does not grade user text again.
`backend.app.scoring.closed_repository.calculate_closed_profile` reads the
existing result tables and calculates a preview in memory.

Use a dedicated clean read session, with the authenticated user's ID provided
server-side (not from request JSON):

```python
from datetime import UTC, datetime

from backend.app.database import SessionLocal
from backend.app.scoring.closed_repository import calculate_closed_profile

async with SessionLocal() as db:
    profile = await calculate_closed_profile(db, user_id, as_of=datetime.now(UTC))
    data = profile.to_dict()
```

This is not yet a public endpoint or a cached/persisted user profile. The
existing answer flow, audit progression, schema and migrations remain unchanged.
The read service queries only closed written task types, from every supported
attempt mode, in one SELECT. It checks matching user, task, number, item IDs,
answer/result IDs and aggregate score. Data inconsistencies raise an error
instead of returning an apparently valid profile. Empty skipped positions are
not observations; substantive incorrect answers are. Multi-position task
indexes are local to the exam number and sorted by the stored group position.

The same attempt is loaded once, whether or not an audit item references it.
The core excludes repeated content across attempt modes. Current group
identity uses `TaskContentSource.content_sha256` when available (exact group
content hash, with exam number appended for the particular task). Legacy
content without a source uses its database task ID; this fallback is marked
in evidence metadata. Exact hashes cannot identify near-duplicate content,
modified/reimported groups, or shared stimuli with distinct hashes. Treat
novelty and independence metrics as provisional until a canonical identity
contract and bank validation are in place.

Closed grading is synchronous, so `TaskAttempt.created_at` is used for both
timestamps; this is not a versioned historical grading ledger. Assistance is
unknown because the backend does not yet record whether the answer was
independent. No error tags are inferred from answer text.

Writing and the three oral types are intentionally unassessed in this preview.
Next steps: canonical content/group identity, writing rubric mapping (including
gate zeros), then reliable oral result/criterion linking, and only then
the authenticated preview API, persisted profiles and training recommendations.

## Tests

- `python -m pytest -q -rx tests/scoring_unit` — isolated core and adapter.
- `python -m pytest -q backend/tests/test_scoring_closed_bridge.py` — existing
  API, actual PostgreSQL rows, audit/free attempts, seven closed types, user
  isolation, duplicate content, no data writes from scoring, malformed result.

**The backend conftest drops/recreates tables in the configured
`POSTGRES_DB` + `_test` database. Run these tests only with a disposable test
database, never a production or shared application database.**

Verified on 2026-12-20 against a disposable database on local PostgreSQL:
338 tests passed, 69 subtests passed, 4 expected failures (oral type mapping
and a partially measured monologue rubric). The SpeechKit tests use mocked
HTTP responses; temporary placeholder Yandex settings were provided for them.
No live Yandex service or real task bank was validated.

## Stage 2 — letter and oral results (35–38)

Use the combined internal read service to load all formats through the existing
grading flows.

```python
from datetime import UTC, datetime

from backend.app.database import SessionLocal
from backend.app.scoring.profile_repository import calculate_knowledge_profile

async with SessionLocal() as db:
    profile = await calculate_knowledge_profile(db, user_id, as_of=datetime.now(UTC))
```

| Format | Evidence included in the knowledge profile |
|---|---|
| 35 — Letter | The four evaluated rubric scores. If a checked K1 is zero, only K1 is measured. A zero caused by minimum length or an empty answer produces no measured points. |
| 36 — Read aloud | Submission and assessment status. The application still awards 2/2 on a usable transcript, while pronunciation remains unassessed in the profile. |
| 37 — Interview | Only recorded positions with usable transcripts that passed the existing grading checks. Omitted questions have no diagnostic weight. |
| 38 — Monologue | An available full provisional rubric based on the transcript, or an evaluated K1 of zero. It carries no pronunciation assessment. With positive K1 and an incomplete rubric the current scoring contract excludes the result. |

Migration `e83db716ac42` adds explicit links from oral jobs to results and a
terminal assessment time. Letter results retain the provenance of the zero
and submission time. Earlier letters with positive K1 can still be scored
from their stored rubric. Earlier letter zeros of unknown origin and oral
results without explicit links provide no measured points.

Oral snapshots use a stable scoring ID per job, in a range separate from
PostgreSQL attempt IDs. Before completion an oral job yields a pending
snapshot, including when a later finished job is read at an earlier `as_of`
date. After a terminal recognition failure without a usable result, the job
does not block a later attempt. A later successful poll of the same job reads
the stored linked result. The public grading endpoints, exam totals and scoring
configuration are preserved.

This is an internal calculation. A public profile route, event-driven
updates, a historical revision ledger and personalization are separate steps.

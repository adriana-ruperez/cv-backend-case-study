# Design rationale and working notes

## Way of working: spec-driven development

I followed a spec-driven development process organised into four milestones. Before implementing each milestone, I wrote and reviewed a specification in `specs/`, covering requirements, solution design, acceptance criteria, and validation. Work was organised into feature branches, commits, and pull requests so each increment could be reviewed before moving on.

1. **Data model and migration:** separate account-scoped people, shared employments, and individual CV entries; preserve existing private details and maintain API/CLI compatibility.
2. **Person and employment matching:** identify the person before comparing employments, integrate matching into imports and edits, and define reconciliation, ambiguity, and conflict handling.
3. **Optional Jev decision layer:** implement a configurable semantic stage before OpenAI, with fallback behaviour. The integration has mocked test coverage but remains disabled and was not tested against the live service because of billing setup issues.
4. **Validation and delivery:** run automated checks and manually validate the hosted workflow command by command, inspect persisted relationships, improve request efficiency through batching, and document operation and limitations.

This approach made decisions explicit before implementation and gave each increment observable acceptance criteria.

The [README](README.md) is the operational entry point: setup, database selection, migrations, environment settings, API/CLI usage, reconciliation, and reproducible test commands. The milestone specifications explain the detailed design; this document summarises the rationale and trade-offs.

## Data model

The goal is to enter private details once per underlying employment, even when several CVs describe it differently, without sharing information between different people using the same account.

The model separates identity from presentation:

- `people`: a person identity scoped to one account.
- `cvs.person_id`: the person described by a CV.
- `shared_employments`: an underlying employment belonging to that person.
- `cv_items.shared_employment_id`: the relationship between an individual CV entry and that employment.
- `career_details`: at most one record of annual salary/currency, weekly hours, and direct reports per shared employment.

CV entries retain their wording and public IDs. Existing endpoints still accept a CV item ID and resolve its shared details internally. Duplication preserves these relationships. Removing one representation must not remove information still referenced by another.

Migration 003 initially creates one person per existing CV and one shared employment per employment entry. It preserves private values and timestamps without guessing which existing records match. Matching and reconciliation subsequently join identities supported by evidence. Foreign keys, ownership checks, and transactional locking protect relationships and shared writes.

## Person matching

Candidate selection first restricts records to the current account. Deterministic identity rules then identify the person before employment matching begins. Sharing an account, employer, or job title is not sufficient.

Automatic matching requires compatible names plus a matching email or phone. When a complete name is unavailable, both contacts must match. Missing fields provide no evidence, and empty values never count as agreements. Different email addresses or phone numbers do not independently reject a match; conflicting known dates of birth block automatic matching.

Names are normalised for case, diacritics, punctuation, and whitespace. Whole tokens are compared: surname-token sets must agree, the first given name must match, and one given-name-token set must be contained in the other. This supports additional middle names without a fixed limit or fuzzy similarity rules that could conflate nearby names. Initials, nicknames, and changed surnames may remain unresolved.

Evidence is compared against individual CVs rather than assembled from unrelated agreements across documents. Multiple qualifying person groups remain ambiguous and are not automatically joined.

## Employment matching and providers

Only employments belonging to the identified person become candidates. Deterministic checks handle clear matches and temporal contradictions. Date precision is respected, and employer, role, period, and responsibilities are considered together. A translated or expanded title may describe the same role; a genuine promotion or later rehire may represent a separate employment. City and description provide supporting context.

Remaining candidates receive a semantic verdict: `same`, `different`, or `uncertain`. Production logic does not contain fixture-specific names, translation dictionaries, or expected answers.

Evidence for each candidate shared employment is batched while retaining a verdict for every individual CV entry. Acceptance requires at least one `same` and no `different`. Requests contain up to six evidences per batch; larger groups are processed completely rather than silently dropping potentially contradictory entries. Batching reduces repeated requests, but does not by itself establish a measured token-cost saving.

The OpenAI implementation reuses the existing service and client, with matching-specific configuration, bounded timeouts and fallback attempts. PDF extraction behaviour is preserved. Models are configurable. The `cv reconcile` command reassesses stored CVs, including those left separate after uncertainty or provider failures. Relevant edits trigger reassessment: retaining an item ID alone does not establish continued employment identity.

## Jev: preferred direction and practical limitation

My preferred semantic decision layer would be Jev, with OpenAI as fallback. Its interface fits this matching task, and its potential to reduce cost and latency makes it an attractive alternative to a general-purpose LLM for narrowly scoped decisions.

The integration is implemented behind `CAREER_MATCHING_JEV_ENABLED=false`. When enabled, the intended pipeline is deterministic rules → Jev → OpenAI if Jev fails or is uncertain. A sufficiently supported negative Jev decision is final; OpenAI is not called simply to seek a different answer. Deterministic restrictions always take precedence.

Jev evaluates separate questions about employer equivalence, role equivalence, period compatibility, promotions, and rehires. Probability thresholds are configurable and provisional. Typed output does not guarantee a correct identity decision, and domain-specific evaluation is still necessary.

I encountered difficulties completing TypeSafe billing setup and adding funds, so I could not enable and verify the inference access needed for a live test. The integration therefore has mocked coverage only; live API compatibility, account/model access, multilingual quality, and threshold calibration remain unverified. Jev stays disabled by default, and the operational semantic path uses OpenAI.

## Uncertainty, conflicts, and trade-offs

The solution prioritises avoiding incorrect disclosure of private details, accepting false negatives. Ambiguous or insufficiently supported matches remain separate. Classifier failure does not prevent CV import or editing: only supported deterministic matches are applied when semantic providers are unavailable.

When employments are joined, a single existing detail record is retained, and identical records can be consolidated. If their private values differ, the employments remain separate and a conflict is reported. No salary is selected as the winner and no conflicting values are silently overwritten. Values must be explicitly aligned before reconciliation can consolidate them.

Detaching an entry after an identity change must not transfer private details to another person. Duplication, shared writes, merges, and orphan cleanup are coordinated transactionally.

This design extends the existing backend rather than introducing a general entity-resolution framework. Its trade-offs are conservative contact requirements, external latency and cost, and occasional need for reconciliation. Comparison volume grows with a person's evidence; batching helps but does not eliminate all unnecessary comparisons. Neither perfect identity resolution nor absolute provider availability is guaranteed.

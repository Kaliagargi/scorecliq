# ScoreClick implementation design

Status: proposed design, revision 3. This document defines the future interfaces and acceptance checks. The PowerShell commands become runnable when the corresponding stage is implemented. Build in order, including stages 01A and 06A, and pause after each stage so the founder can inspect its output.

## Scope and decisions

One coaching centre, one subject, CBSE Class 10 Science, full 80-mark handwritten mocks, and tutor approval before release. Include objective items, theory, numericals, chemical equations, and diagrams. A tutor supplies the question paper, scheme or answer key, NCERT edition, roster, and scanned scripts. Start with one PDF per student and an explicit script-to-student manifest. Support additional upload formats only after this path is stable. Grade against the approved rubric. Use the book to explain or recommend revision. A centre's ordinary answer key may require a one-time marking clarification.

Proposed stack: Python 3.12, FastAPI, PostgreSQL, private document storage, and a separately runnable worker. Keep the grader provider-neutral and use one modular application. The CLI, API, and worker share service contracts. Use local PaddleOCR for page extraction and Gemini as the pilot text and vision provider through the paid provider gateway. These are design choices for review.

## Local inputs and command conventions

Run PowerShell from the repo root. Future setup: create `.venv`, install the project with its development extras, configure a local database and private blob directory, then run the bootstrap checks below. Set `$py = '.\.venv\Scripts\python.exe'` and `$case = '.\private\pilot-01'`. Each `scoreclick` command accepts `--case $case` and reads a manifest or the last completed artifacts for that case. Keep `private/` outside version control and use authorized, de-identified copies for model evaluation. Local identity mapping stays outside model inputs. Never publish raw student artifacts as debug output.

| File inside the case | Contract |
|---|---|
| case.json | centre_id, exam_id, batch_id, paper_pdf, key_pdf, textbook_pdf, edition, timezone, next_test_at as an ISO timestamp with offset, and script manifest path |
| scripts.csv | script_id, student_ref, relative_pdf_path, expected_pages if known. Each student appears once per batch. |
| reference.jsonl | Teacher labels keyed by exam_id, script_id, question_id, criterion_id. Include awarded_half_marks, evidence page and region, disposition, and reviewer ID. |
| out/NN-stage/ | Versioned JSON or CSV, summary.json, and optional private contact sheets. Each run records input hashes and run_id. |

Coordinates use normalized `[left, top, right, bottom]` on the rendered page after rotation, top-left origin, with original page number and transform retained. IDs are stable across retries. Marks are stored as integer half-mark units, so 80 marks is 160 units. The tutor configures a common half-mark rubric for the pilot. If a centre requires smaller fractions, surface that during setup and version the scoring representation before accepting the exam.

All CLI functions emit a machine-readable summary with stage, run_id, input IDs, status, counts, elapsed seconds, issues, and artifact paths. Exit 0 for a completed check, 2 for invalid input, 3 for a blocked prerequisite, and 4 for an operational failure. Draft output may contain explicitly reported review items. A release command treats unresolved blockers as exit 3. The API reports invalid requests as 422, resource or release conflicts as 409, and returns 404 for out-of-scope resource IDs. The CLI shows neither secrets nor student names by default.

## Domain state

Exam revision: draft → approved → superseded. Batch: received → processing → needs_review → approved → released. A failed job leaves its last committed checkpoint available. Per-answer disposition: matched, confirmed_blank, needs_review, or approved. An unreadable, missing or ambiguous answer never becomes a confirmed blank by default. Released snapshots are immutable. A correction creates a new revision with an audit entry, and only approved revisions can be released. Check tenant scope at every service entry point and every blob fetch.

## Function contracts and build order

Implement the functions top to bottom within each stage. Each row gives the inputs and return value, then the decision or invariant owned by the function. Use the stage's command to inspect the real outputs before advancing. Provider/network and persistence functions may perform I/O. Every chargeable adapter request must use the gateway from stage 01A. Grading arithmetic and validators should be independently callable.

### 01 · bootstrap

Checks configuration, DB schema, private storage and worker readiness using local health checks.

| Function | Behaviour |
|---|---|
| `load_settings(env) → Settings/ConfigError` | Parse deployment mode, paths, provider alias and limits. Reject missing required settings without printing secret values. |
| `open_services(settings) → Services` | Initialize database, private storage and provider adapters with explicit timeouts. Close partially initialized services on failure. |
| `check_readiness(services) → Readiness` | Check database schema and storage read/write via a temporary object. Report worker status separately. |
| `scope_actor(actor, centre_id, role) → Scope/Denied` | Verify active membership and role before lookup or mutation. Require owner/tutor for approving or releasing. |

```powershell
& $py -m scoreclick doctor --case $case
Get-Content "$case\out\01-bootstrap\summary.json"
```

config reports database, blob_write_read, schema_version and worker state.

### 01A · Paid provider gateway

Implement before connecting any paid adapter, including exam intake, OCR, answer mapping, grading, diagram reads and feedback. Use one shared transactionally enforced budget for the run and, when configured, a broader spending window. A dry run plans without dispatch. Replay serves exact recorded responses from authorized real inputs and fails on a cache miss. Only explicit live mode can send a request.

| Function | Behaviour |
|---|---|
| `plan_provider_calls(inputs, policy) → CallPlan` | Show stage counts, cache hits, bounded image/input and output usage, retry allowance, rate-card revision and maximum estimated provider charges. Refuse live dispatch if any chargeable unit cannot be bounded. |
| `build_provider_cache_key(scope, request) → CacheKey` | Key by centre, exact input hashes and relevant preprocessing, model, prompt, schema and rubric revisions. Extraction keys exclude the rubric. Keep recordings private and subject to script deletion. |
| `reserve_provider_attempt(scope, run_id, request, bound) → Reservation/Blocked` | Atomically reserve one attempt and its upper cost before network dispatch. Count each dispatched attempt including retries. Use a unique attempt ID and a request claim to prevent duplicate concurrent sends. Disable hidden SDK retries and unpriced add-ons. |
| `dispatch_provider_request(reservation, adapter) → ProviderResult` | Permit dispatch only for a valid reservation. Persist dispatch intent and send at most once for that attempt. A crash or timeout with unknown send status becomes uncertain. |
| `settle_provider_attempt(reservation, usage, outcome) → LedgerEntry` | Commit observed usage, release the unused reservation when known, and retain the upper bound for uncertain attempts until reconciled. Count blocked work and never silently fallback to another paid provider. |
| `run_provider_call(scope, request, mode) → Result/BudgetBlocked` | Serve a scoped cache hit or enforce the gateway. On budget exhaustion keep completed work and route unresolved grading evidence to review. |
| `report_provider_usage(run_id) → UsageSummary` | Show attempts, retries, cache hits, reserved and reported cost, uncertain charges, budget blocks and per-stage totals. |

```powershell
& $py -m scoreclick budget plan --case $case --stage extraction --dry-run
& $py -m pytest tests/integration/test_provider_budget.py -q
```

Inspect `out/01A-paid-provider-gateway/summary.json`. Dry-run attempts must equal zero. Integration uses a stub transport with two workers competing for the last allowance. Check that one dispatches, that uncertain outcomes retain their reservation, and that cache hits spend nothing.

### 02 · exam intake

Reads the paper and answer key.

| Function | Behaviour |
|---|---|
| `read_case_manifest(path) → CaseManifest` | Validate schema, exam identifiers and deadline. Resolve relative paths within the case. |
| `register_document(scope, path, kind) → DocumentRef` | Validate PDF signature, parseability, size and page bounds. Hash bytes and reuse an existing same-scope immutable object. |
| `render_pages(document, render_profile) → PageManifest` | Render in order, record page hashes, orientation and transforms. Store thumbnails separately from grading-resolution pages. |
| `read_exam_structure(paper_pages) → ExamDraft` | Extract IDs, prompts, parts, source regions, choice groups and advertised maxima. Mark ambiguous numbering for tutor correction. |
| `map_key_to_questions(exam_draft, key_pages) → KeyMapping` | Align scheme entries to canonical question IDs and emit unmatched entries. Preserve original key evidence. |
| `check_exam_structure(exam_draft) → Issues` | Reject duplicate IDs, broken choices and unequal OR maxima. Verify legal scoring paths and check listed marks against the printed total. |

```powershell
& $py -m scoreclick exam ingest --case $case
Get-Content "$case\out\02-exam-intake\summary.json"
```

Confirm question IDs, page references, subparts and OR groups against the PDF. Check that each valid attempt path totals 160 units.

### 03 · rubric approval

Creates criterion-level draft and prints ambiguous items.

| Function | Behaviour |
|---|---|
| `draft_criteria(exam_draft, key_mapping) → RubricDraft` | Use the answer key to propose weighted marking points, accepted phrases and equivalent meanings, required relationships and feedback for common omissions once per exam revision. Produce stable criterion IDs with awarded units and source references. Record explicit alternatives and unresolved assumptions. |
| `apply_rubric_edits(draft, review_file, tutor) → RubricDraft` | Require explicit resolution of open issues and retain who resolved each one. |
| `validate_rubric(draft) → Issues` | Check per-question capacity, alternative-credit groups, follow-through rules, unit/state-symbol policies and internal-choice treatment. |
| `approve_rubric(scope, draft, expected_version) → RubricRevision` | Commit an immutable hash-addressed revision using optimistic concurrency. Every grading run pins that revision. |

```powershell
& $py -m scoreclick rubric draft --case $case
& $py -m scoreclick rubric approve --case $case --review "$case\rubric-review.json"
Get-Content "$case\out\03-rubric-approval\summary.json"
```

Edit rubric-review.json with the tutor, rerun approval, then inspect the immutable revision ID and criterion totals.

### 04 · textbook indexing

Builds an index for the exact edition in the case.

| Function | Behaviour |
|---|---|
| `extract_book_pages(document) → BookPage[]` | Extract text with page references and use OCR only where needed. Retain page image links for ambiguous material. |
| `build_section_index(pages, edition) → IndexRevision` | Group by verified section headings with a stable edition and section ID. Keep printed and PDF page numbers distinct. |
| `retrieve_revision_sources(index, concept, query) → Source[]` | Rank sections in the pinned edition and return excerpts with source locators. Return no source on weak evidence. |
| `verify_book_reference(index, proposed_ref) → VerifiedRef/Unresolved` | Verify edition, locator and supporting excerpt before allowing a citation in feedback. |

```powershell
& $py -m scoreclick book index --case $case
& $py -m scoreclick book lookup --case $case --query 'Ohm law'
Get-Content "$case\out\04-textbook-indexing\summary.json"
```

Inspect section titles and PDF vs printed page mappings. Check one known chapter query before relying on its citations.

### 05 · script intake

Imports the real batch from the manifest.

| Function | Behaviour |
|---|---|
| `parse_script_manifest(scope, csv, roster) → ScriptInput[]` | Validate unique script and student IDs and centre-scoped roster membership. |
| `import_script(scope, input) → ScriptPages` | Register content hash and render pages. Deduplicate identical uploads within a batch. Flag conflicting content for the same student. |
| `assess_page_quality(page) → PageQuality` | Record unreadable, clipped, rotated, blank-looking and duplicate candidates. Preserve the original. |
| `validate_script_binding(input, pages, observed_cover) → BindingDecision` | Compare explicit manifest with available cover evidence. Unknown page count stays unknown. Mismatch or suspect missing page blocks release until resolved. |
| `commit_intake(batch, script_pages, decisions) → IntakeRevision` | Save valid scripts and issues together. Re-upload changes create new revisions and invalidate dependent drafts. |

```powershell
& $py -m scoreclick scripts ingest --case $case
Get-Content "$case\out\05-script-intake\summary.json"
```

Open the private contact sheet. Check page order and unresolved scans. Confirm one student per script and inspect the duplicate count.

### 06 · answer mapping

Finds answer regions in each script.

| Function | Behaviour |
|---|---|
| `detect_answer_regions(script_pages) → Region[]` | Use page OCR regions and the original scan to identify text, working and drawings, preserving reading order and original coordinates. |
| `propose_question_matches(regions, exam) → Candidate[]` | Combine recognized numbering, subparts, content and adjacency. Keep alternate candidates with evidence. |
| `assemble_answer_regions(candidates, exam) → AnswerMap` | Join continuations and preserve diagrams plus related text. Record ambiguous choices and avoid double counting a reused region. |
| `resolve_blank_status(question, answer_map, page_quality) → Disposition` | Confirm blank only when supporting page evidence is sufficient. Missing and unreadable content go to review. |
| `apply_mapping_override(map_revision, edit, tutor) → MapRevision` | Validate source regions and question identity. Regrade only affected questions and preserve correction history. |

```powershell
& $py -m scoreclick answers map --case $case
Get-Content "$case\out\06-answer-mapping\summary.json"
```

Inspect overlays on actual scans. Check continued answers and an OR question using their source page coordinates.

### PaddleOCR evidence and Gemini routing

Run PaddleOCR locally page by page. Persist each page result before advancing. Resume using the PDF hash, page index, render settings, and OCR version. Group regions into question-level records using the exam structure, reading order, and continuation evidence. Keep OCR text and confidence per line, and keep original crop coordinates. OCR confidence helps prioritize inspection. Mark-sensitive symbols or missing regions may need inspection even when confidence is high.

| Route | Payload and decision |
|---|---|
| Clear MCQ | Check the selected option locally. Unclear or multiple selections follow the approved rubric and go to review when unresolved. |
| Theory | Batch readable question-level JSON for Gemini text grading with the approved weighted criteria. Use local rubric checks where there is sufficient evidence. Include a targeted crop if ambiguity could change marks or feedback. |
| Numerical | Check parseable working, arithmetic and units locally. Use text grading for remaining criteria and targeted vision for uncertain signs, decimals, exponents or units. |
| Chemical equation | Send the equation crop to Gemini vision for literal transcription without the key. Preserve symbol alternatives and region evidence. Then check species, atom and applicable charge balance locally and apply the approved criteria. |
| Diagram | Send the full diagram crop with labels and arrows. Add detail crops when resolution matters. Grade label targets, directions and connections against visual rubric criteria. |
| Missing or unresolved evidence | Request a rescan or show the tutor the crop and affected criterion. Pending criteria remain pending when budget is exhausted. |

Batch compatible items within bounded request limits and retain stable IDs for each item. Keep rubric-blind vision transcription in a separate request from rubric-aware grading. Transmit only scoped evidence needed for the item. Omit student identity and unrelated pages.

| Function | Behaviour |
|---|---|
| `run_paddleocr_page(page, profile) → PageOcr` | Read locally and preserve line text, confidence, polygons, source page and preprocessing revision. Reuse matching page checkpoints. |
| `build_answer_evidence_json(answer_map, page_ocr) → AnswerEvidence[]` | Emit versioned question records, ordered regions and crop references. Preserve raw OCR and distinguish confirmed blank, missing and unreadable evidence. |
| `route_answer_evidence(answer, criteria) → RouteDecision` | Choose local, Gemini text, Gemini vision or tutor review per criterion. Record evidence and reason. |
| `build_gemini_batches(items, limits) → ProviderPlan` | Group compatible items by task within input and output limits. Resolve authorized crop bytes only for vision items. Route all paid requests through stage 01A. |
| `validate_gemini_results(batch, response) → ValidatedItems` | Match answer and criterion IDs to the request. Reject duplicate or unknown IDs, unsupported evidence references and marks beyond criterion maxima. Keep missing or invalid results pending and total valid marks locally. |

The local JSON contract includes `schema_version`, `script_ref`, `answer_id`, `question_id`, `answer_type`, `status`, `raw_ocr_text`, ordered `regions` with page, polygon or bounding box, line text and confidence, `crop_refs`, and `uncertainty_flags`. Send an opaque answer ID as the provider correlation key. Gemini grading replies carry the answer ID and one result per requested criterion with criterion ID, integer half-mark units or pending status, evidence region IDs, rationale and review reason when present.

```powershell
& $py -m scoreclick answers map --case $case
Get-Content "$case\out\06-answer-mapping\answer-evidence.jsonl" -TotalCount 2
& $py -m scoreclick budget plan --case $case --stage grading --dry-run
```

Inspect the linked regions for a continued answer, an equation and a drawing. The plan should show the local and Gemini routes, expected text and vision request counts, and zero dispatched requests.

### 06A · Extraction acceptance test

Run before implementing criterion grading and the rest of the batch workflow. Stages 02–06 may use a manually prepared exam structure and a small set of complete authorized real scripts. Annotate a development exam and a separate untouched holdout exam before tuning. Extraction requests may see the question and scan. Keep reference annotations, answer keys and rubrics out of extraction requests. Use the approved marking scheme only when adjudicating which mismatches could affect marks.

| Function | Behaviour |
|---|---|
| `load_extraction_reference(manifest, labels) → ExtractionGold` | Import tutor annotations from `extraction-reference.jsonl`. Each record binds script, question and original region IDs to visible text or structured visual observations, reading order, legibility, crossed-out state and OR option. Preserve author errors and unreadable spans. |
| `create_extraction_split(gold, assignments) → ExtractionSplit` | Pin the exam-level split. Reject duplicate scripts across splits. Keep holdout labels outside tuning and provider payloads. |
| `read_visible_answer(question, crops, strategy, gateway) → EvidenceRecord` | Return verbatim text, region coordinates, legibility and plausible alternatives. For equations preserve tokens and token roles. For diagrams record label-to-target links, structural connections and arrow directions. Keep an unknown representation for unsupported observations. |
| `compare_extraction(gold, predictions) → Discrepancy[]` | Check answer-to-question associations, omitted pages and continuations, text tokens and diagram relationships. Preserve evidence for tutor review. |
| `adjudicate_extraction_impact(discrepancies, approved_rubric, tutor) → ImpactLabels` | Mark whether each mismatch could change a mark or feedback and whether it was flagged before adjudication. Keep disputed cases pending. |
| `evaluate_extraction_variants(split, strategies, policy) → ExtractionReport` | Compare local PaddleOCR page-level reading with PaddleOCR plus targeted Gemini vision on the same complete scripts. Record denominators by question type, wrong associations, unflagged critical errors, review minutes, rescan recovery and paid attempts. |
| `check_extraction_gate(report, acceptance_policy) → Pass/Blocked` | Require zero observed wrong student, page or question associations and zero observed unflagged mark-changing errors in the audited holdout. Agree the maximum tutor review minutes with the tutor before running. Insufficient coverage leaves that question type unverified and subject to tutor review. |

Include ordinary answers and real examples of missing pages, continuations, OR choices, ambiguous signs or units, coefficients or subscripts, and misplaced diagram labels where available. Report sample sizes and coverage. A small holdout is a pilot checkpoint. It cannot establish an error rate for all future papers.

```powershell
& $py -m scoreclick extraction plan --case $case --split development --dry-run
& $py -m scoreclick extraction evaluate --case $case --split development --mode replay
# After reviewing the plan, set SCORECLICK_MAX_CALLS and SCORECLICK_MAX_MICRO_USD to approved positive limits.
& $py -m scoreclick extraction evaluate --case $case --split holdout --mode live --max-paid-calls $env:SCORECLICK_MAX_CALLS --max-cost-micro-usd $env:SCORECLICK_MAX_MICRO_USD
Get-Content "$case\out\06A-extraction-acceptance-test\summary.json"
```

Replay requires a prior authorized capture. Inspect overlays, disagreement rows and review reasons against the original scans. A replay verifies downstream behaviour with captured responses. Live evaluation is what measures the reader on new pages.

### 07 · criterion grading

Runs the pinned model and rubric on mapped scripts.

| Function | Behaviour |
|---|---|
| `build_grading_input(question, rubric, answer, pages) → GradingInput` | Include original crops, relevant context and approved criteria. Treat all document text as data and omit student identity. |
| `read_answer_evidence(grading_input, provider) → Observations` | Consume the versioned evidence from stage 06A. Keep extraction separate from grading and keep the original crop authoritative. If plausible readings change the mark or feedback, request one targeted second read when budget permits, then route unresolved cases to the tutor. Invalidate only results that depend on changed evidence or rubric criteria. |
| `assess_objective(question, observations, rubric) → CriterionDraft[]` | Compare the marked option with the accepted option set. Handle multiple selections according to the approved scheme. |
| `assess_theory(question, observations, rubric) → CriterionDraft[]` | Run local phrase and concept matching against the approved rubric to locate candidate evidence. Apply clear criteria locally only when the required relationship and context are supported. Check negation, contradiction and crossed-out responses. Keyword coverage alone neither awards nor denies a criterion. Use the approved weights, including explicit half-mark steps. Zero keyword matches leave the criterion open for semantic evaluation or tutor review. Record the evidence and method for each decision. |
| `assess_numerical(question, observations, rubric) → CriterionDraft[]` | Evaluate setup, substitution, computation and units. Use safe parsed arithmetic and unit comparison on readable steps. Apply follow-through only where specified. |
| `assess_equation(question, observations, rubric) → CriterionDraft[]` | Preserve the observed token sequence and alternatives for ambiguous glyphs. After extraction, parse readable notation locally and verify species, atom balance and applicable charge balance. Score state symbols and conditions independently when the approved rubric awards them. Send unresolved mark-changing ambiguity to review. |
| `assess_diagram(question, crops, rubric, provider) → CriterionDraft[]` | Compare shapes, topology, directions and label targets from the whole drawing and targeted crops against rubric criteria. Text matches alone cannot establish where a label points. Attach the visual evidence for each criterion and route unsupported structural judgments to review. |
| `validate_criterion_drafts(drafts, rubric, answer_map) → Issues` | Verify bounds, uniqueness, source region ownership and incompatible awards. Reject unparseable or fabricated provider output. |
| `aggregate_marks(drafts, rubric, choice_resolution) → ScoreDraft` | Calculate question and total units deterministically. Leave unresolved questions provisional and enforce the exam cap. |

```powershell
& $py -m scoreclick grade run --case $case
Get-Content "$case\out\07-criterion-grading\summary.json"
```

Inspect per-criterion marks and evidence against a real numerical, equation, diagram and theory answer.

### 08 · verification and routing

Creates the priority review queue.

| Function | Behaviour |
|---|---|
| `find_disagreement(drafts, observations, validation) → ReviewSignal[]` | Flag conflicting evidence, uncertain answer mapping, dubious source references and discrepancies with deterministic checks. |
| `select_second_reads(signals, budget, deadline) → ReadPlan` | Prioritize high-impact ambiguity within call and time budgets. Reserve time for tutor review. |
| `reassess_selected(plan, pinned_inputs, provider) → RevisionProposal[]` | Re-read only the needed source region with relevant context. Record both readings. Route unresolved disagreement to tutor. |
| `route_review(draft, signals, policy) → ReviewItems` | Use question-type thresholds calibrated against real marked scripts. Always flag identity, missing-page and structural consistency issues. Never infer correctness purely from agreement. |
| `summarize_run_usage(run) → UsageSummary` | Record latency, tokens, provider calls, retries and number of human checks. Store aggregate telemetry without script content. |

```powershell
& $py -m scoreclick grade verify --case $case
Get-Content "$case\out\08-verification-and-routing\summary.json"
```

Check that missing pages and identity conflicts block release, and an unclear numerical symbol appears with the relevant crop.

### 09 · tutor review and feedback

Exports the queue and a revision-checked review sheet.

| Function | Behaviour |
|---|---|
| `get_review_queue(scope, batch, filters) → ReviewItem[]` | Expose only scoped items. Include severity, original crop, relevant rubric and proposed mark. |
| `apply_review_decision(scope, decision, expected_version) → ReviewRevision` | Validate revision and criteria, persist actor and reason, and reject stale edits. Support rescans and corrected answer mappings. |
| `lock_reviewed_scores(batch, revision, tutor) → ApprovedScoreSet` | Require affirmative tutor approval and no unresolved release blockers. Freeze chosen rubric and per-answer marks. |
| `plan_feedback(scores, evidence, book_index) → FeedbackPlan` | Build from approved deductions. Distinguish an observed slip from a demonstrated conceptual gap. |
| `render_feedback(plan, provider) → FeedbackDraft` | Prefer rubric-based templates for confirmed omissions. Explain what the student wrote, what earned or lost marks, and a practical correction. Add a verified same-edition textbook reference when it supports revision. Mark-changing unreadable evidence remains pending and does not generate a diagnosis. Route optional paid rewriting through the gateway. |
| `validate_feedback(draft, score_set, index) → ValidatedFeedback/ReviewItem` | Reject changed marks, unsupported diagnoses and invalid citations. Route unresolved contradictions for review. |

```powershell
& $py -m scoreclick review export --case $case
& $py -m scoreclick review apply --case $case --decisions "$case\review-decisions.json"
& $py -m scoreclick review approve --case $case
& $py -m scoreclick feedback generate --case $case
Get-Content "$case\out\09-tutor-review-and-feedback\summary.json"
```

Use a real tutor decision to correct a mark, inspect the audit record, then check whether regenerated feedback matches it.

### 10 · release and correction

Checks release readiness without delivering reports.

| Function | Behaviour |
|---|---|
| `build_student_report(score_set, feedback, binding) → ReportDraft` | Assemble checked question marks and revision advice with correct totals. Keep report association separate from display names. |
| `validate_release(scope, batch, revisions) → ReleasePlan/Blockers` | Require approved scores and feedback, complete bindings, correct scope and a consistent snapshot. Treat late delivery as visible to the tutor. |
| `commit_release(scope, plan, request_key) → ReleaseReceipt` | Inside a transaction save an immutable snapshot and delivery records keyed by recipient and revision. Retrying the same request returns the original receipt. |
| `deliver_report(delivery_record, destination) → DeliveryResult` | Deliver through the authorized scoped destination. Record pending, confirmed or failed status. Reconcile uncertain sends before retrying. |
| `amend_release(scope, prior_release, correction) → DraftRevision` | Require review and approval again. Keep old and new versions distinct and mark the replacement clearly. |

```powershell
& $py -m scoreclick release preview --case $case
& $py -m scoreclick release publish --case $case --destination sandbox --request-key pilot-01-release-1
Get-Content "$case\out\10-release-and-correction\summary.json"
```

Verify student/report pairing using pseudonymous IDs. Publish only to the local sandbox destination during acceptance checks.

### 11 · API and worker integration

Inspect a real run and exercise recovery in local mode.

| Function | Behaviour |
|---|---|
| `create_batch(scope, manifest, request_key) → BatchRef` | Deduplicate within tenant and reject conflicting reuse of a request key. |
| `enqueue_stage(scope, batch, stage, input_revision) → JobRef` | Enforce prerequisite revisions and enqueue one logical job per stage and input set. |
| `claim_job(worker_id, lease_until) → JobLease` | Claim atomically and use a lease token to prevent stale workers from committing. |
| `run_job(lease, adapters) → StageResult` | Execute pinned revisions under deadlines and store outputs before atomically committing the result pointer. Classify retryable failure separately from invalid content. |
| `recover_jobs(now, retry_policy) → RecoverySummary` | Requeue expired or transient jobs within limits. Preserve committed work and report cases requiring manual intervention. |
| `get_batch_status(scope, batch_id) → BatchStatus` | Return counts, checkpoints, review blockers, failure reasons and release state without leaking script contents. |
| `purge_batch(scope, batch_id, retention_policy) → DeletionReceipt` | Apply scoped deletion to originals and derived outputs, including attachments and recoverable copies according to the configured retention lifecycle. |

```powershell
& $py -m scoreclick batch status --case $case
& $py -m scoreclick worker run
# In a separate PowerShell window with the same environment
& $py -m pytest tests/api tests/integration -q
Get-Content "$case\out\11-API-and-worker-integration\summary.json"
```

Stop the worker after a checkpoint, restart it, and check that reviewed marks survive and that reports are not duplicated.

### 12 · real-script benchmark

Compares grading variants with teacher-reviewed reference labels.

| Function | Behaviour |
|---|---|
| `load_reference_labels(exams, labels) → GoldDataset` | Require real script references and record unresolved teacher disagreements explicitly. Store criterion marks, matching evidence and review disposition. |
| `split_by_exam(dataset, assignments) → EvaluationSplit` | Pin separate development and holdout exams before tuning. Reject repeated exam revisions and duplicate scripts crossing splits. |
| `run_benchmark_variant(split, configuration) → Predictions` | Compare PaddleOCR JSON with text-only Gemini grading against PaddleOCR JSON plus selective Gemini vision on the same held-out scripts. Keep local checks and approved rubrics fixed. Report errors corrected and introduced by vision, unflagged marking errors, tutor review minutes, calls and cost. Keep unsupported visual criteria pending in the text-only baseline and report its coverage. |
| `compute_quality_metrics(gold, predictions) → Metrics` | Report exact question agreement, question and script mark errors, critical misses, unflagged errors, review coverage, and useful feedback counts with denominators. |
| `measure_batch_workflow(batch_run, tutor_log) → WorkflowMetrics` | Record scanning, setup, review and release minutes. Track elapsed turnaround, share released before next test, and founder interventions. |
| `compare_with_manual(baseline, pilot) → PilotComparison` | Compare equivalent full-paper workload using real timed tutor sessions. Expose missing timings and mark discrepancies instead of filling estimates. |

```powershell
& $py -m scoreclick benchmark evaluate --case $case
Get-Content "$case\out\12-real-script-benchmark\summary.json"
```

Inspect the result by question type and scan quality. Verify that the holdout exam never supplied examples for tuning.

## API and persistence contracts

| Route | Shared service entry point | Result |
|---|---|---|
| GET /health/ready | check_readiness | 200 ready or 503 unavailable |
| POST /v1/exams | register_document and read_exam_structure, submitted through a job | 202 and job ID |
| POST /v1/exams/{id}/rubrics/approve | approve_rubric | 201 with immutable revision |
| POST /v1/batches | create_batch | 201 with batch ID |
| POST /v1/batches/{id}/runs | enqueue_stage | 202 with job ID |
| GET /v1/batches/{id} | get_batch_status | 200 with counts and outstanding blockers |
| GET /v1/batches/{id}/review-items | get_review_queue | 200 with paginated scoped results |
| PATCH /v1/review-items/{id} | apply_review_decision | 200 with revision or 409 on stale edit |
| POST /v1/batches/{id}/approve | lock_reviewed_scores | 200 with approved score revision |
| POST /v1/batches/{id}/releases | validate_release and commit_release | 201 with receipt or 409 with blockers |
| GET /v1/releases/{id}/reports/{report_id} | Scoped report retrieval | 200 only for authorized tutor or intended recipient |

Persist centres, memberships, exams, rubric revisions, books and index revisions, batches, script revisions and pages, answer maps, job attempts, criterion drafts, review decisions, score snapshots, feedback and delivery receipts. Reference documents by immutable ID and content hash. Uniqueness constraints cover batch/student binding, logical jobs, criterion decisions per score revision, and release request keys per centre. Transactional updates include the business revision and its audit entry. Persist provider request claims, reservations and usage ledger entries with scoped budget limits. Raw scans, crops, replay payloads and reports live in scoped private blobs. Set retention before taking live data and document what is removed immediately versus on backup expiry.

## Verification and handoff

Use software tests for request validation, scope boundaries, upload and storage contracts, worker lifecycle, retries, concurrency, rubric arithmetic, and release idempotency. Small fabricated IDs and transport payloads are suitable here. Use real handwritten scripts and real marking schemes for every claim about handwriting, scientific content, feedback quality or grading accuracy. Network adapters are stubbed in software tests. Replay real captured responses for grading regressions. All ordinary software tests run with zero live provider calls. A live provider smoke check uses one authorized real script crop and validates the response contract plus latency and usage logging.

Start the benchmark with one development exam and one fully held-out exam from the centre. Include complete scripts and record counts for each question type and scan quality. Add held-out exams as available. A type with few examples remains unverified. Use teacher marks with original evidence and independent second marking on disputed or borderline items when available. Compare draft errors and released errors separately to make visible how much work human review absorbed.

Proposed pilot gates to agree with the tutor before evaluating: no wrong-student or wrong-question association in released results, no unreviewed material scoring or feedback error in the audited batch, and every complete script returned before the next test. Start with a target of at least 30% less active tutor time across scan, setup, review and release. This is a proposed target, not a measured result. Report any incomplete scripts, next-test misses and manual founder interventions. Require a subsequent batch to reproduce the workflow before recommending referrals.

At the end of each implementation stage, hand over the exact command run, required inputs, exit code, output paths, a small real result sample with student identifiers removed, and unresolved issues. Run the corresponding checks before requesting approval for the next stage. An acceptance check on a missing real input is blocked. Record which input is missing.

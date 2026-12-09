# ScoreClick | Screen and component design
React frontend · Pragati Education · CBSE Class 10 Science pilot

## 1. Product boundary and navigation

The tutor’s task is to return a checked 80-mark handwritten mock before the next test. The student’s task is to understand the mark, see why a deduction happened and know what to practise. This specification expands the React UI plan against the proposed ScoreClick backend design, revision 4. React route names, component names and screen divisions below are implementation proposals.

**Nine core layouts.** Eight tutor layouts carry an exam from setup to release. The ninth renders a student report. The Reports tab also needs a small tutor-only report index, specified below as a supporting view. Account access and error handling belong to the shell. Routes below are browser URLs. In the tables, B = /batches/:batchId and S = B/scripts/:scriptId. Every script URL retains its batch context.

| ID | Layout | React route | Primary destination |
|---|---|---|---|
| 01 | Batches home | /batches | Resume the named batch step or start an exam |
| 02 | Exam setup and rubric | /exams/new and /exams/:examId/setup | Approved exam → intake |
| 03 | Script intake and processing | /exams/:examId/intake before batch creation, B/intake afterward | Review queue or affected roster row |
| 04 | Batch review queue | B/queue | Question, intake issue, score summary or feedback |
| 05 | Question evaluation | S/questions/:questionId | Next question or script summary |
| 06 | Script summary and score approval | S/summary | Question correction or feedback |
| 07 | Feedback review | S/feedback | Score summary, next feedback draft or release |
| 08 | Release readiness and delivery | B/releases and B/releases/:releaseId | Receipt, blocked item or released report |
| 09 | Student report | /releases/:releaseId/reports/:reportId | Read-only question details and revision references |
| R | Tutor report index | /reports | Released report or receipt |

The desktop rail and mobile bottom bar share **Batches · Queue · Releases · Reports**. Queue and Releases use the active batch. With no active batch, open the batch picker with the intended destination preserved. Reports opens R. Students land directly on 09 through their authorized access path. The student shell contains only the report and account/access actions. On a phone, evaluation replaces bottom navigation with scoring actions and adds Back to queue in the header.

## 2. Workflow map

```mermaid
flowchart TD
    A["Batches"] --> B["Exam setup"]
    B --> C["Script intake"]
    C --> D["Review queue"]
    D -->|Page or identity issue| C
    D -->|Question needs review| E["Question evaluation"]
    D -->|Ready to approve| F["Script summary"]
    E --> F
    F -->|Reopen question| E
    F -->|Approve score| G["Feedback review"]
    G -->|Correct score| F
    G -->|Approve feedback| H["Release readiness"]
    H -->|Publish selection| I["Release receipt"]
    I --> J["Student report"]
    K["Tutor report index"] --> J
```

## 3. Screen contracts

### 01 · Batches home

**Entry.** Tutor landing page, Batches tab or return from a completed workflow. A batch is a class sitting a particular exam. Display the class, exam title and next-test date together so two daily mocks are distinguishable.

| Component | Content, behaviour and connection |
|---|---|
| CentreHeader | PE emblem, ScoreClick name, centre and signed-in tutor. Provides account menu. |
| BatchListToolbar | New exam opens 02. Search and active/completed filters persist in the URL. |
| BatchRow | Exam, class, next test, submitted count and released count. Open batch goes to 04. Resume action points to the actual outstanding operation, such as Complete intake (03) or Review feedback (07). |
| DraftExamList | Resume a saved exam at 02 or an approved exam awaiting its first batch at 03. |
| EmptyState | First visit offers Set up first exam. A filtered empty result offers Clear filters. A failed fetch offers Retry. |

### 02 · Exam setup and rubric approval

**Entry.** New exam from 01, saved exam draft, or rubric details referenced by 05. Render approved revisions read-only. Record the revision used for grading.

| Component | Content, behaviour and connection |
|---|---|
| ExamDetailsForm | Title, board, class, subject and printed maximum. Capture the next-test deadline and time zone for the batch handoff. |
| SourceDocumentPanel | Paper PDF, marking scheme/key and NCERT edition. Show upload, parsing, indexing and failure per source. Reuse the selected book edition. |
| QuestionOutline | Extracted IDs, parts, question types, maxima and OR groups. Selecting a row synchronizes paper and key evidence. |
| RubricEditor | Per criterion show weight, accepted equivalents, alternative credit and requirements such as SI unit or state symbol. Permit half-mark edits and record the tutor’s resolution of an ambiguous key. |
| ValidationSummary | Link errors to their exact question or source. Validate each permissible choice path against 80 marks. Report book indexing separately from rubric approval. |
| SetupFooter | Save draft returns to 01. Approve rubric pins the revision and opens 03 with the exam ID. Partial upload or validation failure preserves valid inputs. |

### 03 · Script intake and processing

**Entry.** Approved exam from 02, resume from 01, or a page/identity issue linked from 04, 05 or 08. Before the batch exists, collect its manifest. After creation, replace the intake URL with its canonical batch URL.

| Component | Content, behaviour and connection |
|---|---|
| BatchManifestForm | Class, deadline, roster and exam revision. Validate one student per batch. |
| ScriptUploadTable | One PDF per student. Show roll reference, filename, page count, expected pages when known, upload result and binding. Repeated submission reuses its request key. |
| IntakeIssuePanel | For a missing page, repair the affected script. For identical PDF content bound to two students, open one linked conflict showing both roll references, uploads and cover evidence. Hold every affected binding from approval and release until the server revalidates ownership after a manifest correction or recorded tutor evidence. Retrying identical content for the same student reuses the binding. |
| ProcessingPanel | Show committed counts and last checkpoint. When a paid second read is budget-blocked, keep completed marks and show the affected criterion, e.g. “Q9 diagram label needs tutor review”. Open its original crop in 05. Unresolved criteria stay pending. |
| IntakeActions | Create batch, then start eligible work using its confirmed ID. Open queue goes to 04. Return after a repair to the originating item once recomputation finishes. Keep other students available for review. |

### 04 · Batch review queue

**Entry.** Queue tab, 01 or 03. This is the reference mockup with the gold progress bar and student cards.

| Component | Content, behaviour and connection |
|---|---|
| BatchSummary | Exam, class, deadline and counts. Label denominators explicitly, e.g. 48 of 60 scripts scored. Show counts from the whole batch independently of the current page. |
| QueueFilters | Needs review, processing, ready for score approval, awaiting feedback, ready to release and released. Include issue-type filter and roll search. Milestone counts can overlap; list filters must declare which records they include. |
| ScriptRow | Render one server-provided row per script, with binding holds, open-issue count, score and feedback approval states, release eligibility and next action. Route page/identity issues to 03, answer issues to 05, score approval to 06, feedback approval to 07 and eligible reports to 08. Page and count scripts across the whole batch before rendering. |
| QueuePager | Preserve filter, page and scroll on return. If the reviewed row leaves the filter, focus the next remaining row and announce the update. |
| QueueEmptyState | Distinguish work still processing, nothing matching the filter and all reviews complete. Offer the next valid action. |

### 05 · Question evaluation

**Entry.** A flagged answer in 04 or a question row in 06. Include batch, student reference, question ID and rubric revision in the loaded context. A saved deep link must work after refresh.

| Component | Content, behaviour and connection |
|---|---|
| QuestionHeader | Student, question position, printed prompt, maximum and Back to queue or Back to summary. Show internal choice and selected alternative where relevant. |
| EvidenceViewer | Show original crop, full page and continuation pages. Move evidence opens a confirmation showing source question, destination and dependent OR group. Submit against the loaded mapping revision. On success, route to the affected-question list and review both questions before resuming ordinary Save & next. |
| AnswerTranscript | Accessible extracted text and unresolved symbols alongside the source. Unreadable handwriting opens a review or rescan action. Keep confirmed blank distinct from missing evidence. |
| CriterionEditor | One row per approved marking point with awarded/available marks, suggested reason and evidence link. Enforce allowed half-mark units and alternative-credit groups. |
| DecisionNote | Tutor’s reason for override, flag or confirmation. Preserve the link between reason and criterion for subsequent feedback. |
| ScoreActionBar | Label unsaved marks as a preview. Save the criterion decision against the loaded revision. Display the server’s counted criteria, choice resolution and question total on acknowledgement. Advance after a normal save; a remap follows the affected-question path. Flags remain open. Preserve edits after a save error. |

**Evidence details.** For diagrams, keep the whole drawing and zoom to label endpoints. For chemistry, preserve subscripts, superscripts, coefficients and states. For a numerical, show method, substitution, result and units when the scheme allocates those marks. For theory, allow evidence across pages. For MCQs, surface ambiguous or multiple selections. A full-page view must return to the same criterion.

### 06 · Script summary and score approval

**Entry.** Last reviewed question, a queue row ready for approval, or the correction link from 07. The unit of approval is an explicit script revision.

| Component | Content, behaviour and connection |
|---|---|
| ScriptIdentityBar | Exam, roll reference, scanned pages, current script and rubric revisions. |
| QuestionLedger | Open any question, including an unflagged answer. A deep link reads the current answer, revision and allowed actions. On Edit, open or reuse a review item for that answer revision. Use the returned ID for the existing review PATCH. Viewing or refreshing creates no work item. Released snapshots link to the amendment flow. |
| ScriptTotals | Use the server’s aggregate after every save. Show which questions and alternative credits contributed. An unresolved choice displays Total pending with a link to resolve it and disables score approval. |
| ApprovalBlockers | Link missing evidence to 03 or 05. Show why the tutor cannot lock this particular score. |
| ScoreApprovalFooter | Approve score submits the selected revision. On acknowledgement, open 07 with the locked score revision. Another tutor’s edit prompts reconciliation. |

### 07 · Feedback review and student preview

**Entry.** Score approval from 06 or a pending feedback row in 04. Render the same report body as 09 using draft data and tutor-only controls.

| Component | Content, behaviour and connection |
|---|---|
| FeedbackStatus | Generating, awaiting review, validation issue or approved. Show the locked score revision. |
| ReportBody | Question marks, earned credit, deduction and suggested correction. Preview reads in the same order the student will see. |
| FeedbackEditor | Edit a criterion-linked explanation. A purported misconception must be supported by the evidence. Revalidate each edit and show the affected revision. |
| BookReferencePicker | Store edition, section, printed page and PDF page locator separately. Verify the locator and supporting excerpt against the pinned edition. Display the printed locator and use the PDF locator to open the excerpt. Retain the practical correction when no reference qualifies. |
| FeedbackActions | Correct mark returns to 06/05 and requires fresh score and feedback approvals. Approve feedback binds the exact pair. Continue to next draft in 07 or go to 08. |

### 08 · Release readiness, confirmation and receipt

**Entry.** Releases tab, ready queue row or 07. The readiness ring may summarize eligible reports if its denominator is visible. Only the server’s validation of the selected revisions enables publication.

| Component | Content, behaviour and connection |
|---|---|
| ReadinessSummary | Eligible, held and already released counts with deadline. Example: 59 eligible, one awaiting page 4. |
| ReportSelectionTable | Student/recipient binding, score and feedback approvals, report revision and checkbox. Select eligible rows explicitly. Enable report preview before confirmation. |
| HeldReportsPanel | Missing scan opens 03, unresolved answer opens 05, missing score approval opens 06, missing feedback approval opens 07. Preserve selection on return and validate it again. |
| ConfirmationDialog | Request a read-only eligibility preview for the exact report revision IDs and destination. Show recipients, held reasons and count. Confirm submits that selection with a stable request key. A changed selection needs a fresh preview and key. On a stale revision, identify and remove affected rows, then preview again. |
| ReleaseReceipt | On publish timeout look up the operation by request key before retry. While pending, show Checking publication. When committed, open the existing receipt. If the server authoritatively permits retry, reuse the same key and payload. Show per-recipient delivery separately and reconcile uncertain sends before another attempt. |
| CorrectionAction | Open a new draft revision linked to the released report. Route a score correction through 05/06 and 07; route a wording correction through feedback revalidation and approval for the applicable score revision. Return to 08 for replacement release. Preserve the original snapshot. |

### 09 · Student report

**Entry.** Authorized student report link, tutor report index or release receipt. The content is an immutable release snapshot. Tutors preview the reusable body in 07 before release.

| Component | Content, behaviour and connection |
|---|---|
| ReportIdentity | Centre, student, exam, class, release date and revision. Identify a replacement report clearly. |
| ScoreSummary | Awarded marks out of the paper maximum. Link to deductions with anchors that move keyboard focus. |
| QuestionFeedbackList | Prompt or question identifier, earned/max marks, reason for deduction and practical correction. Expand criterion detail when useful. |
| RevisionAdvice | Group supported revision suggestions by section and link to the questions that motivated them. Show the verified printed page when available. Open the excerpt using its distinct PDF locator. |
| ReportAccessState | Expired session returns through sign-in to the same authorized URL. Unavailable or out-of-scope results show a neutral message. Tutor navigation stays outside student mode. |

### R · Tutor report index

Reports tab opens a searchable list of issued reports. **ReportFilters** selects exam, batch or roll reference. **ReleasedReportRow** shows student, exam, revision, release time and delivery state. View report opens 09; View receipt opens 08 with release ID. Show an earlier revision as superseded when a replacement exists. **EmptyReports** links to readiness for the active batch. This index is a supporting tutor screen; report content is implemented once in ReportBody.

## 4. Shared React and interaction contracts

| Shared element | Used by | Ownership and behaviour |
|---|---|---|
| TutorShell, BatchContext, ReturnLink | 01–08, R | Shell owns navigation and focus. URL owns entity IDs, filters and page. Resolve a direct link from server data after refresh. Restrict return targets to valid internal routes. |
| DocumentViewer, EvidenceOverlay | 02, 03, 05, 07 | Use authorized asset references and page dimensions. Overlay normalized [left, top, right, bottom] coordinates on the rendered, rotation-corrected page. Zoom scales image and overlays together. |
| MarkValue, CriterionRow | 02, 05, 06, 07, 09 | Backend stores integer half-mark units. Ten units display as 5 marks. Editing exists only in the applicable draft context. |
| ReportBody | 07, 08 preview, 09 | Same presentation model for question feedback and totals. Add tutor editing and draft controls outside the shared body. |
| StatusChip, IssueLink, AsyncState | All relevant screens | Pair text and icon. Separate data loading, empty, filtered-empty and failed. Actions state what will happen and identify the student/question affected. |
| DraftGuard, ConflictPanel | 02, 03, 05, 07 | Keep unsaved edits in memory. Warn on navigation with dirty fields. On 409, show changed values and allow the tutor to reconcile and resubmit against the new revision. |
| SelectionSummary, ReceiptLink | 06–08, R | Selection contains exact revision IDs. Display submission pending until acknowledged. Treat duplicate confirmations and transport timeouts as the same operation until server state is known. |

**State ownership.** Use React Router for location and a query cache for scoped server records. Bound query keys by centre, batch, resource ID and revision where applicable. Use form state for uncommitted edits. Clear scoped caches on account/centre changes. Keep scan bytes, transcripts and student notes out of persistent browser storage. After a mark change, refresh the question, script total, queue, feedback approval and release eligibility. A remap response must identify both questions, dependent choice groups, script revision, affected feedback/approval pairs and obsolete report revisions. Invalidate these together. Remove obsolete selections in the current client and recheck eligibility when another tab regains focus. The server rejects stale approvals and releases even if that tab missed an update. After approval refresh feedback and release eligibility. After release refresh the receipt, queue, batch and report index.

**Access surfaces.** App entry resolves session, centre and role. A signed-out user returns to the same permitted route after authentication. A student cannot enter the tutor shell. The backend authorizes each resource and blob request. A session expiry during editing shows the save state and requires reauthentication before resubmission.

**Responsive styling.** Use the supplied clean PE mark, near-black canvas #101011, charcoal #202023, champagne #E3CAA0 and ivory #F6F3ED. Reserve gold fill for the primary next action. Use 16 px mobile gutters and 44 px tap targets. At desktop widths of 1024 px and up, split evaluation roughly 55% scan / 45% rubric. On smaller widths stack the scan above the rubric. Tables become labelled cards when columns no longer fit. Support keyboard-only scoring, labelled zoom, visible focus, status announcements, reduced motion and enough bottom padding for sticky controls.

## 5. API handoff

These routes are named in the backend design. Treat them as proposed integration contracts until the corresponding backend stage is implemented.

| UI action | Documented HTTP contract | Frontend result |
|---|---|---|
| Register exam / approve rubric | POST /v1/exams · POST /v1/exams/{id}/rubrics/approve | Track accepted job; store immutable approved rubric revision. |
| Create batch / start processing | POST /v1/batches · POST /v1/batches/{id}/runs | Navigate with returned batch ID; track returned job. |
| Read progress / review items | GET /v1/batches/{id} · GET /v1/batches/{id}/review-items | Render counts, blockers and scoped paginated review items. |
| Save review | PATCH /v1/review-items/{id} | Advance after server acknowledgement; reconcile a stale edit. |
| Lock score / approve feedback | POST /v1/batches/{id}/approve · POST /v1/scripts/{id}/feedback/approve | Pin approved script revisions, then the score and feedback pair. |
| Publish / open report | POST /v1/batches/{id}/releases · GET /v1/releases/{id}/reports/{report_id} | Open receipt or show validation blockers; render authorized snapshot. |

**Contracts to settle before live wiring.** Use fixture adapters for design work. The backend describes more service behaviour than public routes. The following are interface needs, with concrete payload expectations.

| Consumer | Additional reads or commands needed |
|---|---|
| Shell, 01, R | Current session/centre/role, paginated batch and draft lists, released-report index with revision and receipt IDs. |
| 02 | Create/update/read saved setup draft, upload scoped documents, select/index a book, read job progress, structured questions and marking criteria, persist rubric edits. |
| 03 | Roster import and binding, PDF upload and page inspection, replace/rescan result with revision and recomputation status. |
| 04–06 | Proposed queue read returns one row per script and script counts by filter across the batch. Question reads include current revision, evidence, allowed actions and counted marks. Add explicit open-or-reuse review command for any editable answer revision. Return reviewItemId and expectedVersion for PATCH. Concurrent opens reuse one logical item. |
| 07 | Generate/read feedback draft, edit and revalidate it, fetch supporting book references. Return exact score and feedback revision IDs. |
| 08, R | Provide read-only release preview, publish with transactional revision recheck, operation/receipt lookup by request key, delivery reads and reconciliation, and amendment. Return held reasons and affected revision IDs. |

## 6. Pilot walkthroughs and implementation order

| Walkthrough | Expected observable result |
|---|---|
| Marking a numerical | From 04 open Q4 in 05, enlarge the full page and confirm a missing unit. For a scheme awarding 0.5 for formula, 1 for result and 0.5 for unit, a correct calculation without its unit earns 1.5/2. The same value and reason appear in 06, 07 and 09. |
| Crop misses the unit | If the full page shows “6 V”, correct the proposed deduction. If the page is unreadable, flag for rescan. Uncertainty never silently becomes a zero. |
| Fifty-nine ready, one pending | Release 59 in the sandbox. Resolve page 4 for the last student. Reapprove and release the remaining revision. The 59 earlier recipients receive no duplicate delivery. |
| Stale review or changed feedback | Two tutors open the same revision. The later stale save keeps its draft and offers reconciliation. Editing approved wording invalidates the approval pair and removes that report from eligibility until approved again. |
| Same PDF, two students | On 03 show both bindings in one conflict. On 04 both rows link to it; 05/06 identify the hold, 07 cannot produce a release-ready pair, and 08 excludes both. Correct ownership and revalidate. Refresh both rows and release only eligible revisions. An identical same-student retry leaves one binding. |
| Move a continuation after approval | Start with Q12 and Q13 approved, Q13 in an OR group, and the report selected in 08. On 05 move the region from Q12 to Q13. Both questions reopen on 04/05; 06 marks the group and total pending until recomputed; 07 invalidates the previous approval pair; 08 drops the old report revision and rejects a stale submit from a second tab. Reapprove the revised score and feedback before release. |
| Unflagged answer and queue pagination | Give one script three flags spanning item pages and another a locked score with feedback pending. Each student appears once on 04 with the correct next action. Open an unflagged Q8 from 06, refresh its URL, enter Edit and save a half-mark correction through the returned review item. |
| Budget and textbook locators | Exhaust the second-read allowance on a diagram. Open its crop from 04 and resolve it manually. For feedback citing printed page 42 at PDF page 49, show 42 in 07/09 and open PDF page 49. |
| Refresh or interrupted publish | A deep-linked review reloads the correct student and question. Reopening a release after timeout shows the reconciled receipt or pending state. |
| Student access | Open one authorized report on a phone. Read question feedback and revision advice. A different student’s URL produces the neutral unavailable view. |

**Build in four slices.** First connect 04 → 05 → 06 → 07 with an authorized de-identified real script and a fixture adapter. Then implement 01 → 02 → 03 and connect the processing queue. Next connect 08 → 09 and R using sandbox delivery. Finally exercise rescans, concurrent edits, amendments and delivery recovery through the normal UI. Inspect the desktop and phone versions after each slice.

**Decisions for the pilot.** Use one responsive web app. Keep tutor and student shells distinct. Use the existing two approvals for score and feedback. Use one report renderer across preview and delivery. The sign-in mechanism and student delivery channel still need a product/backend decision; the screen connections accept an authorized recipient destination from the backend.


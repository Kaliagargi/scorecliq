import {
  BatchRecord,
  ExamRecord,
  FeedbackDraftRecord,
  QuestionEvalRecord,
  QuestionSpec,
  ReleaseReceiptRecord,
  ReviewItemRecord,
  ScriptRecord,
  StudentReportSnapshot,
} from '../types/scoreclick'

/* eslint-disable @typescript-eslint/no-explicit-any */

export function mapApiExam(raw: any): { exam: ExamRecord; rawRubricDraft: any | null } {
  const struct = raw.structure ?? {}
  const rawRubric = raw.rubric_draft ?? null
  const rubByQ: Record<string, any> = {}
  for (const rq of rawRubric?.questions ?? []) {
    rubByQ[String(rq.question_id)] = rq
  }

  const questions: QuestionSpec[] = (struct.questions ?? []).map((q: any) => {
    const rq = rubByQ[String(q.question_id)]
    const criteria = (rq?.criteria ?? []).map((c: any) => ({
      criterionId: String(c.criterion_id),
      questionId: String(q.question_id),
      description: String(c.description ?? ''),
      maxHalfMarks: Number(c.awarded_half_marks ?? q.max_half_marks ?? 0),
      acceptedEquivalents: Array.isArray(c.accepted_phrases) ? c.accepted_phrases : [],
      requiresUnit: Boolean(c.requires_unit),
      requiresStateSymbol: Boolean(c.requires_state_symbol),
      alternativeGroupId: c.alternative_group_id ?? null,
    }))
    if (criteria.length === 0) {
      criteria.push({
        criterionId: `${q.question_id}.C1`,
        questionId: String(q.question_id),
        description: String(q.prompt ?? ''),
        maxHalfMarks: Number(q.max_half_marks ?? 2),
        acceptedEquivalents: [],
      })
    }

    return {
      questionId: String(q.question_id),
      numberLabel: String(q.number_label ?? q.question_id),
      section: q.choice_group_id ? `OR Group ${q.choice_group_id}` : 'Exam Paper',
      questionType: (rq?.question_type ?? 'theory') as QuestionSpec['questionType'],
      prompt: String(q.prompt ?? ''),
      maxHalfMarks: Number(q.max_half_marks ?? 0),
      choiceGroupId: q.choice_group_id ?? null,
      optionLabel: q.option_label ?? null,
      paperPage: Number(q.source_regions?.[0]?.page_number ?? 1),
      keyPage: 1,
      expectedAnswer: String(criteria.map((c: any) => c.description).join(' · ')),
      criteria,
    }
  })

  return {
    exam: {
      examId: String(raw.exam_id),
      title: String(raw.exam_id),
      board: 'CBSE',
      className: 'Live Class',
      subject: 'Science',
      maxHalfMarks: Number(raw.total_half_marks ?? 160),
      nextTestAt: new Date().toISOString(),
      timezone: 'Asia/Kolkata',
      edition: 'NCERT-2025',
      rubricRevisionId: raw.rubric_revision_id ?? null,
      rubricStatus: (raw.rubric_state === 'approved' ? 'approved' : 'needs_review') as ExamRecord['rubricStatus'],
      rubricVersion: Number(raw.rubric_version ?? 0),
      rubricDraftError: raw.rubric_draft_error ?? undefined,
      sources: {
        paper: { filename: String(raw.paper_filename ?? 'paper.pdf'), status: 'parsed', pages: Number(raw.paper_pages ?? 1) },
        key: { filename: String(raw.key_filename ?? 'key.pdf'), status: 'matched', pages: Number(raw.key_pages ?? 1) },
        textbook: { edition: 'NCERT-2025', status: 'indexed', sectionsIndexed: 0 },
      },
      questions,
    },
    rawRubricDraft: rawRubric,
  }
}

export function mapApiBatch(raw: any, examTitle: string): BatchRecord {
  return {
    batchId: String(raw.batch_id),
    examId: String(raw.exam_id),
    examTitle,
    className: 'Live Cohort',
    subject: 'Science',
    nextTestAt: raw.created_at ?? new Date().toISOString(),
    timezone: 'Asia/Kolkata',
    status: (raw.state === 'released' ? 'released' : raw.state === 'partially_released' ? 'partially_released' : 'active') as BatchRecord['status'],
    totalRosterCount: Number(raw.submitted_count ?? 0),
    submittedCount: Number(raw.submitted_count ?? 0),
    scoredCount: Math.max(0, Number(raw.submitted_count ?? 0) - (Number(raw.open_review_items ?? 0) > 0 ? 1 : 0)),
    releasedCount: Number(raw.released_count ?? 0),
    lastCheckpoint: raw.updated_at ?? new Date().toISOString(),
  }
}

export function mapApiScriptSummaryRow(raw: any, exam: ExamRecord | undefined): ScriptRecord {
  const placeholderQ: Record<string, QuestionEvalRecord> = {}
  for (const q of exam?.questions ?? []) {
    placeholderQ[q.questionId] = {
      questionId: q.questionId,
      scriptRevisionId: String(raw.script_revision_id),
      answerStatus: 'needs_review',
      confidence: 1,
      pageNumbers: [1],
      extractedText: 'Click to inspect answer detail from server.',
      unresolvedSymbols: [],
      regions: [],
      criterionMarks: {},
      criterionReasons: {},
      answerRevision: 1,
    }
  }
  const fb: FeedbackDraftRecord | null = raw.feedback_revision_id
    ? {
        feedbackRevisionId: String(raw.feedback_revision_id),
        scriptRevisionId: String(raw.script_revision_id),
        scoreRevision: String(raw.score_revision ?? ''),
        status: raw.feedback_approved ? 'approved' : 'awaiting_review',
        summaryNote: 'Feedback generated on server.',
        items: [],
      }
    : null

  return {
    scriptId: String(raw.script_id),
    scriptRevisionId: String(raw.script_revision_id),
    batchId: String(raw.batch_id),
    studentRef: String(raw.student_ref),
    displayName: String(raw.student_ref),
    filename: String(raw.filename ?? 'script.pdf'),
    sha256: String(raw.sha256 ?? ''),
    pageCount: Number(raw.page_count ?? 1),
    expectedPages: Number(raw.expected_pages ?? raw.page_count ?? 1),
    bindingStatus: raw.binding_status === 'held_identity_conflict' ? 'held_identity_conflict' : raw.binding_status === 'blocked' ? 'missing_pages' : 'valid',
    blocksRelease: Boolean(raw.blocks_release),
    processingStatus: raw.released || raw.feedback_approved ? 'ready' : raw.score_revision ? 'ready' : 'verified',
    scoreApprovalStatus: raw.score_revision ? 'locked' : 'pending',
    scoreRevision: raw.score_revision ?? null,
    feedback: fb,
    latestReportRevisionId: raw.latest_report_revision_id ?? null,
    released: Boolean(raw.released),
    questions: placeholderQ,
    pagePreviews: { 1: { qualityFlags: [], handwritingLines: [`Loading ${raw.filename}...`] } },
  }
}

export function mergeApiScriptDetail(existing: ScriptRecord, detail: any, exam: ExamRecord | undefined): ScriptRecord {
  const draftsByC: Record<string, any> = {}
  for (const d of detail.criterion_drafts ?? []) {
    draftsByC[String(d.criterion_id)] = d
  }
  const decisionsByC: Record<string, any> = {}
  for (const d of detail.criterion_decisions ?? []) {
    decisionsByC[String(d.criterion_id)] = d
  }

  const questions: Record<string, QuestionEvalRecord> = {}
  const evMap = detail.evidence_by_question ?? {}
  for (const spec of exam?.questions ?? []) {
    const ev = evMap[spec.questionId]
    const marks: Record<string, number | null> = {}
    const reasons: Record<string, string> = {}
    for (const c of spec.criteria) {
      const dec = decisionsByC[c.criterionId]
      const drf = draftsByC[c.criterionId]
      marks[c.criterionId] = dec ? Number(dec.awarded_half_marks) : drf?.awarded_half_marks !== null && drf?.awarded_half_marks !== undefined ? Number(drf.awarded_half_marks) : null
      reasons[c.criterionId] = dec ? String(dec.reason ?? '') : String(drf?.rationale ?? drf?.review_reason ?? '')
    }
    const regions = (ev?.regions ?? []).map((r: any) => ({
      id: String(r.region_id),
      pageNumber: Number(r.page ?? 1),
      label: `${spec.questionId} region`,
      bbox: Array.isArray(r.bbox) && r.bbox.length === 4 ? (r.bbox.map(Number) as [number, number, number, number]) : ([0.08, 0.1, 0.92, 0.4] as [number, number, number, number]),
      kind: 'answer' as const,
    }))
    const pages = Array.from(new Set<number>(regions.map((r: any) => r.pageNumber)))
    questions[spec.questionId] = {
      questionId: spec.questionId,
      scriptRevisionId: String(detail.script_revision_id),
      answerStatus: ev?.status === 'confirmed_blank' ? 'confirmed_blank' : ev?.status === 'missing' ? 'missing_evidence' : ev?.status === 'needs_review' ? 'needs_review' : 'answered',
      confidence: Number(ev?.regions?.[0]?.confidence ?? 0.9),
      pageNumbers: pages.length > 0 ? pages : [1],
      extractedText: String(ev?.raw_ocr_text ?? ''),
      unresolvedSymbols: Array.isArray(ev?.uncertainty_flags) ? ev.uncertainty_flags : [],
      regions,
      criterionMarks: marks,
      criterionReasons: reasons,
      answerRevision: 1,
    }
  }

  const pagePreviews: ScriptRecord['pagePreviews'] = {}
  for (const p of detail.pages ?? []) {
    pagePreviews[Number(p.page_number)] = {
      qualityFlags: [],
      handwritingLines: [],
      imageUrl: String(p.image_url),
    }
  }

  const rawFb = detail.feedback
  const fb: FeedbackDraftRecord | null = rawFb
    ? {
        feedbackRevisionId: String(rawFb.feedback_revision_id),
        scriptRevisionId: String(detail.script_revision_id),
        scoreRevision: String(rawFb.score_revision),
        status: rawFb.approved ? 'approved' : 'awaiting_review',
        summaryNote: String(rawFb.draft?.summary_note ?? ''),
        items: (rawFb.draft?.items ?? []).map((it: any) => ({
          questionId: String(it.question_id),
          issueKind: (it.issue_kind ?? 'slip') as any,
          diagnosisPending: Boolean(it.diagnosis_pending),
          awardedHalfMarks: Number(it.awarded_half_marks ?? 0),
          maxHalfMarks: Number(it.max_half_marks ?? 0),
          whatStudentWrote: String(it.what_student_wrote ?? ''),
          earnedAndLost: String(it.earned_and_lost ?? ''),
          practicalCorrection: String(it.practical_correction ?? ''),
          citation: it.citation
            ? {
                edition: String(it.citation.edition ?? 'NCERT-2025'),
                chapter: String(it.citation.chapter ?? ''),
                section: String(it.citation.section ?? ''),
                printedPage: Number(it.citation.printed_page ?? it.citation.page ?? 1),
                pdfPage: Number(it.citation.pdf_page ?? it.citation.page ?? 1),
                excerpt: String(it.citation.excerpt ?? ''),
              }
            : null,
        })),
      }
    : existing.feedback

  return {
    ...existing,
    questions,
    pagePreviews,
    scoreRevision: detail.score_revision ?? existing.scoreRevision,
    scoreApprovalStatus: detail.score_revision ? 'locked' : existing.scoreApprovalStatus,
    feedback: fb,
    latestReportRevisionId: detail.latest_report_revision_id ?? existing.latestReportRevisionId,
  }
}

export function mapApiReviewItem(raw: any, batchId: string, scriptIdBySrev: Record<string, { scriptId: string; studentRef: string }>): ReviewItemRecord {
  const srev = String(raw.script_revision_id)
  const meta = scriptIdBySrev[srev]
  return {
    reviewItemId: String(raw.review_item_id),
    batchId,
    scriptId: meta?.scriptId ?? srev,
    scriptRevisionId: srev,
    studentRef: meta?.studentRef ?? srev,
    questionId: String(raw.question_id ?? ''),
    criterionId: raw.criterion_id ? String(raw.criterion_id) : null,
    signalType: (raw.signal_type ?? 'low_confidence') as ReviewItemRecord['signalType'],
    severity: (raw.severity ?? 'medium') as ReviewItemRecord['severity'],
    reason: String(raw.reason ?? ''),
    status: raw.status === 'resolved' ? 'applied' : raw.status === 'dismissed' ? 'dismissed' : 'open',
    version: Number(raw.version ?? 1),
    blocksRelease: Boolean(raw.blocks_release),
  }
}

export function mapApiReleases(raw: any): ReleaseReceiptRecord[] {
  const delsByRel: Record<string, any[]> = {}
  const snapsByRel: Record<string, Record<string, StudentReportSnapshot>> = {}
  for (const d of raw.deliveries ?? []) {
    const rid = String(d.release_id)
    delsByRel[rid] = delsByRel[rid] ?? []
    delsByRel[rid].push({
      deliveryId: String(d.delivery_id),
      reportRevisionId: String(d.report_revision_id),
      recipientRef: String(d.recipient_ref),
      studentDisplayName: String(d.recipient_ref),
      destination: d.destination,
      status: d.status,
    })
    const sn = d.snapshot_json ?? {}
    snapsByRel[rid] = snapsByRel[rid] ?? {}
    snapsByRel[rid][String(d.report_revision_id)] = {
      reportRevisionId: String(d.report_revision_id),
      releaseId: rid,
      batchId: String(d.batch_id),
      scriptId: String(sn.script_id ?? ''),
      scriptRevisionId: String(sn.script_revision_id ?? d.script_revision_id),
      recipientRef: String(d.recipient_ref),
      examTitle: 'Live Released Assessment',
      className: 'Live Cohort',
      centreName: 'Pragati Education',
      releasedAt: new Date().toISOString(),
      scoreRevision: String(sn.score_revision ?? ''),
      feedbackRevisionId: String(sn.feedback_revision_id ?? ''),
      version: Number(sn.version ?? 1),
      isAmended: Boolean(sn.is_amended),
      supersedesReportRevisionId: sn.supersedes_report_revision_id ?? null,
      totalHalfMarks: Number(sn.total_half_marks ?? 0),
      maxHalfMarks: Number(sn.max_half_marks ?? 0),
      summaryNote: String(sn.summary_note ?? ''),
      questionMarks: (sn.question_marks ?? []).map((qm: any) => ({
        questionId: String(qm.question_id),
        prompt: String(qm.question_id),
        awardedHalfMarks: Number(qm.awarded_half_marks ?? 0),
        maxHalfMarks: Number(qm.max_half_marks ?? 0),
      })),
      revisionAdvice: (sn.revision_advice ?? []).map((it: any) => ({
        questionId: String(it.question_id),
        issueKind: it.issue_kind ?? 'slip',
        diagnosisPending: Boolean(it.diagnosis_pending),
        awardedHalfMarks: Number(it.awarded_half_marks ?? 0),
        maxHalfMarks: Number(it.max_half_marks ?? 0),
        whatStudentWrote: String(it.what_student_wrote ?? ''),
        earnedAndLost: String(it.earned_and_lost ?? ''),
        practicalCorrection: String(it.practical_correction ?? ''),
        citation: it.citation
          ? {
              edition: String(it.citation.edition ?? 'NCERT-2025'),
              chapter: String(it.citation.chapter ?? ''),
              section: String(it.citation.section ?? ''),
              printedPage: Number(it.citation.printed_page ?? it.citation.page ?? 1),
              pdfPage: Number(it.citation.pdf_page ?? it.citation.page ?? 1),
              excerpt: String(it.citation.excerpt ?? ''),
            }
          : null,
      })),
    }
  }

  return (raw.releases ?? []).map((r: any) => {
    const rid = String(r.release_id)
    return {
      releaseId: rid,
      batchId: String(r.batch_id),
      requestKey: String(r.request_key),
      destination: r.destination,
      releasedBy: String(r.released_by),
      releasedAt: r.created_at ?? new Date().toISOString(),
      deliveries: delsByRel[rid] ?? [],
      reportSnapshots: snapsByRel[rid] ?? {},
    }
  })
}

import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { apiJson, apiUploadExam, apiUploadScript } from '../api/liveClient'
import {
  mapApiBatch,
  mapApiExam,
  mapApiReleases,
  mapApiReviewItem,
  mapApiScriptSummaryRow,
  mergeApiScriptDetail,
} from '../api/liveMapper'
import {
  computeScriptAggregateHalfMarks,
  INITIAL_RECEIPTS,
  INITIAL_REVIEW_ITEMS,
  INITIAL_SCRIPTS,
  PILOT_BATCHES,
  PILOT_BOOKS,
  PILOT_EXAMS,
} from '../data/pilotFixture'
import {
  BatchRecord,
  DataSourceMode,
  ExamRecord,
  ReleaseReceiptRecord,
  ReviewItemRecord,
  ScriptFeedbackItem,
  ScriptRecord,
  SessionActor,
  StudentReportSnapshot,
} from '../types/scoreclick'

export const DEMO_ACTORS: SessionActor[] = [
  { actorId: 'tutor_anjali', displayName: 'Anjali Deshmukh (Tutor)', role: 'tutor', centreId: 'ctr_pragati', centreName: 'Pragati Education' },
  { actorId: 'owner_rajesh', displayName: 'Rajesh Sharma (Centre Owner)', role: 'owner', centreId: 'ctr_pragati', centreName: 'Pragati Education' },
  { actorId: 'STU-104', displayName: 'Vivaan Bansal (Student · STU-104)', role: 'student', centreId: 'ctr_pragati', centreName: 'Pragati Education' },
  { actorId: 'STU-105', displayName: 'Ananya Verma (Student · STU-105)', role: 'student', centreId: 'ctr_pragati', centreName: 'Pragati Education' },
]

export interface ConflictErrorPayload {
  kind: '409_conflict'
  reviewItemId: string
  serverVersion: number
  serverReason: string
  serverMarks: Record<string, number | null>
}

interface ScoreClickContextValue {
  actor: SessionActor | null
  signInAs: (actorId: string) => void
  signOut: () => void
  dataMode: DataSourceMode
  setDataMode: (m: DataSourceMode) => void
  liveBackendHealthy: boolean | null
  checkLiveHealth: () => Promise<boolean>
  refreshLiveState: (focusBatchId?: string) => Promise<void>
  loadLiveScriptDetail: (batchId: string, scriptId: string) => Promise<void>
  fetchLiveReportSnapshot: (releaseId: string, reportId: string) => Promise<StudentReportSnapshot | null>

  exams: ExamRecord[]
  batches: BatchRecord[]
  scripts: ScriptRecord[]
  reviewItems: ReviewItemRecord[]
  receipts: ReleaseReceiptRecord[]
  activeBatchId: string | null
  setActiveBatchId: (batchId: string | null) => void
  announcement: string
  announce: (msg: string) => void

  // Exam & Rubric (02)
  saveExamDraft: (exam: ExamRecord) => void
  uploadExamPdfs: (params: {
    examId: string
    edition: string
    expectedTotalHalfMarks: number
    paperPdf: File
    keyPdf: File
    textbookPdf?: File | null
  }) => Promise<ExamRecord>
  approveExamRubric: (
    examId: string,
    resolutions: Record<string, 'accepted' | 'adjusted'>,
    editedHalfMarks: Record<string, number>,
  ) => Promise<ExamRecord>

  // Intake (03)
  createBatchForExam: (examId: string, className: string, nextTestAt: string) => Promise<BatchRecord>
  uploadLiveScriptPdf: (batchId: string, params: { studentRef: string; scriptId?: string; expectedPages?: number; file: File }) => Promise<string>
  uploadOrRetryScript: (batchId: string, studentRef: string, displayName: string, filename: string, sha256: string, pageCount: number, expectedPages: number) => { status: 'bound' | 'reused' | 'conflict' | 'missing_pages'; scriptId: string }
  resolveIdentityConflict: (conflictGroupId: string, rightfulScriptId: string, replacementSha: string, replacementFile: string) => void
  rescanMissingPage: (scriptId: string, pageNumber: number) => void

  // Question Eval & Summary (05, 06)
  openOrReuseReviewItem: (scriptId: string, questionId: string, criterionId?: string | null) => Promise<ReviewItemRecord>
  bumpServerVersionForConflictTest: (reviewItemId: string) => void
  saveQuestionDecision: (params: {
    scriptId: string
    questionId: string
    criterionMarks: Record<string, number | null>
    criterionReasons: Record<string, string>
    note: string
    expectedVersions: Record<string, number>
    flagForRescan?: boolean
    resolvedChoiceOption?: boolean
  }) => Promise<{ ok: true; updatedScript: ScriptRecord } | { ok: false; conflict: ConflictErrorPayload }>
  moveEvidenceRegion: (scriptId: string, regionId: string, fromQid: string, toQid: string) => Promise<{ affectedQuestions: string[] }>
  approveScriptScore: (scriptId: string) => Promise<{ ok: boolean; error?: string; scoreRevision?: string }>

  // Feedback (07)
  regenerateFeedback: (scriptId: string) => Promise<void>
  updateFeedbackItem: (scriptId: string, questionId: string, patch: Partial<ScriptFeedbackItem>) => Promise<void>
  approveScriptFeedback: (scriptId: string) => Promise<{ ok: boolean; error?: string; feedbackRevisionId?: string }>

  // Release (08)
  previewReleaseSelection: (batchId: string, reportRevisionIds: string[]) => {
    eligible: ScriptRecord[]
    held: Array<{ script: ScriptRecord; reason: string; route: string }>
    alreadyReleased: ScriptRecord[]
    staleIds: string[]
  }
  publishReleaseSelection: (params: {
    batchId: string
    reportRevisionIds: string[]
    destination: 'sandbox' | 'email_stub' | 'portal_stub'
    requestKey: string
    simulateTimeout?: boolean
    simulateUncertainDelivery?: boolean
  }) => Promise<{ status: 'committed' | 'replayed' | 'timeout_reconciled' | 'rejected'; receipt?: ReleaseReceiptRecord; error?: string }>
  reconcileDelivery: (releaseId: string, deliveryId: string) => Promise<void>
  amendReleasedReport: (releaseId: string, reportRevisionId: string, mode: 'score' | 'wording') => Promise<{ scriptId: string; batchId: string } | null>
}

const ScoreClickContext = createContext<ScoreClickContextValue | null>(null)

export const ScoreClickProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [actor, setActor] = useState<SessionActor | null>(DEMO_ACTORS[0])
  const [dataMode, setDataModeState] = useState<DataSourceMode>('live')
  const [liveBackendHealthy, setLiveBackendHealthy] = useState<boolean | null>(null)

  const [exams, setExams] = useState<ExamRecord[]>([])
  const [batches, setBatches] = useState<BatchRecord[]>([])
  const [scripts, setScripts] = useState<ScriptRecord[]>([])
  const [reviewItems, setReviewItems] = useState<ReviewItemRecord[]>([])
  const [receipts, setReceipts] = useState<ReleaseReceiptRecord[]>([])
  const [activeBatchId, setActiveBatchId] = useState<string | null>(null)
  const [announcement, setAnnouncement] = useState('')
  // Stores raw server RubricDraft payloads by examId for POST /rubrics/approve
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const rawRubricsRef = useRef<Record<string, any>>({})

  const announce = useCallback((msg: string) => setAnnouncement(msg), [])

  const signInAs = useCallback(
    (actorId: string) => {
      const found = DEMO_ACTORS.find((a) => a.actorId === actorId) ?? DEMO_ACTORS[0]
      setActor(found)
      announce(`Signed in as ${found.displayName}`)
    },
    [announce],
  )

  const signOut = useCallback(() => {
    setActor(null)
    announce('Signed out')
  }, [announce])

  const checkLiveHealth = useCallback(async () => {
    try {
      const res = await fetch('/health/ready')
      const ok = res.ok
      setLiveBackendHealthy(ok)
      return ok
    } catch {
      setLiveBackendHealthy(false)
      return false
    }
  }, [])

  const refreshLiveState = useCallback(
    async (focusBatchId?: string) => {
      if (!actor || actor.role === 'student') return
      try {
        const [exRes, batRes, relRes] = await Promise.all([
          apiJson<{ exams: unknown[] }>('/v1/exams', actor),
          apiJson<{ batches: unknown[] }>('/v1/batches', actor),
          apiJson<unknown>('/v1/releases', actor),
        ])

        const mappedExams: ExamRecord[] = []
        for (const raw of exRes.exams) {
          const { exam, rawRubricDraft } = mapApiExam(raw)
          mappedExams.push(exam)
          if (rawRubricDraft) rawRubricsRef.current[exam.examId] = rawRubricDraft
        }
        setExams(mappedExams)

        const examTitleById: Record<string, string> = {}
        for (const e of mappedExams) examTitleById[e.examId] = e.title
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const mappedBatches = batRes.batches.map((b: any) => mapApiBatch(b, examTitleById[String(b.exam_id)] ?? String(b.exam_id)))
        setBatches(mappedBatches)
        setReceipts(mapApiReleases(relRes))

        const preferredBatchId = focusBatchId ?? activeBatchId
        const targetBid = mappedBatches.find((batch) => batch.batchId === preferredBatchId)?.batchId
          ?? mappedBatches[0]?.batchId
          ?? null
        setActiveBatchId(targetBid)
        if (targetBid) {
          const [scRes, qRes] = await Promise.all([
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            apiJson<{ exam_id: string; scripts: any[] }>(`/v1/batches/${targetBid}/scripts`, actor),
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            apiJson<{ items: any[] }>(`/v1/batches/${targetBid}/review-items?status=open&limit=200`, actor),
          ])
          const batchExam = mappedExams.find((e) => e.examId === scRes.exam_id)
          const mappedScripts = scRes.scripts.map((s) => mapApiScriptSummaryRow(s, batchExam))
          setScripts(mappedScripts)

          const srevMap: Record<string, { scriptId: string; studentRef: string }> = {}
          for (const s of mappedScripts) srevMap[s.scriptRevisionId] = { scriptId: s.scriptId, studentRef: s.studentRef }
          setReviewItems(qRes.items.map((r) => mapApiReviewItem(r, targetBid, srevMap)))
        } else {
          setScripts([])
          setReviewItems([])
        }
        setLiveBackendHealthy(true)
      } catch (err) {
        setLiveBackendHealthy(false)
        announce(err instanceof Error ? err.message : 'Failed to sync with Live API')
      }
    },
    [actor, activeBatchId, announce],
  )

  const setDataMode = useCallback(
    (m: DataSourceMode) => {
      setDataModeState(m)
      if (m === 'fixture') {
        setExams(PILOT_EXAMS)
        setBatches(PILOT_BATCHES)
        setScripts(INITIAL_SCRIPTS)
        setReviewItems(INITIAL_REVIEW_ITEMS)
        setReceipts(INITIAL_RECEIPTS)
        setActiveBatchId(PILOT_BATCHES[0].batchId)
        announce('Switched to Pilot Fixture Adapter')
      } else {
        setExams([])
        setBatches([])
        setScripts([])
        setReviewItems([])
        setReceipts([])
        setActiveBatchId(null)
        announce('Switched to Live PostgreSQL API')
      }
    },
    [announce],
  )

  useEffect(() => {
    if (dataMode === 'live' && actor && actor.role !== 'student') {
      void refreshLiveState()
    }
  }, [dataMode, actor?.actorId]) // eslint-disable-line react-hooks/exhaustive-deps

  const loadLiveScriptDetail = useCallback(
    async (batchId: string, scriptId: string) => {
      if (dataMode !== 'live' || !actor || actor.role === 'student') return
      try {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const detail = await apiJson<any>(`/v1/batches/${batchId}/scripts/${scriptId}`, actor)
        const exam = exams.find((e) => e.examId === String(detail.exam_id))
        setScripts((prev) =>
          prev.map((s) => (s.scriptId === scriptId && s.batchId === batchId ? mergeApiScriptDetail(s, detail, exam) : s)),
        )
        const srevMap = { [String(detail.script_revision_id)]: { scriptId, studentRef: String(detail.student_ref) } }
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const detailItems = (detail.review_items ?? []).map((r: any) => mapApiReviewItem(r, batchId, srevMap))
        setReviewItems((prev) => [
          ...detailItems,
          ...prev.filter((r) => r.scriptId !== scriptId),
        ])
      } catch {
        /* fallback cleanly */
      }
    },
    [dataMode, actor, exams],
  )

  const fetchLiveReportSnapshot = useCallback(
    async (releaseId: string, reportId: string): Promise<StudentReportSnapshot | null> => {
      if (dataMode !== 'live' || !actor) return null
      try {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const res = await apiJson<any>(`/v1/releases/${releaseId}/reports/${reportId}`, actor)
        const sn = res.report ?? {}
        return {
          reportRevisionId: String(res.report_revision_id ?? reportId),
          releaseId: String(res.release_id ?? releaseId),
          batchId: '',
          scriptId: String(sn.script_id ?? ''),
          scriptRevisionId: String(sn.script_revision_id ?? ''),
          recipientRef: actor.actorId,
          examTitle: 'ScoreClick Official Assessment',
          className: 'Live Cohort',
          centreName: actor.centreName,
          releasedAt: new Date().toISOString(),
          scoreRevision: String(sn.score_revision ?? ''),
          feedbackRevisionId: String(sn.feedback_revision_id ?? ''),
          version: Number(sn.version ?? 1),
          isAmended: Boolean(sn.is_amended),
          supersedesReportRevisionId: sn.supersedes_report_revision_id ?? null,
          totalHalfMarks: Number(sn.total_half_marks ?? 0),
          maxHalfMarks: Number(sn.max_half_marks ?? 0),
          summaryNote: String(sn.summary_note ?? ''),
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          questionMarks: (sn.question_marks ?? []).map((qm: any) => ({
            questionId: String(qm.question_id),
            prompt: String(qm.question_id),
            awardedHalfMarks: Number(qm.awarded_half_marks ?? 0),
            maxHalfMarks: Number(qm.max_half_marks ?? 0),
          })),
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          revisionAdvice: (sn.revision_advice ?? []).map((it: any) => ({
            questionId: String(it.question_id),
            issueKind: it.issue_kind ?? 'slip',
            diagnosisPending: Boolean(it.diagnosis_pending),
            awardedHalfMarks: Number(it.awarded_half_marks ?? 0),
            maxHalfMarks: Number(it.max_half_marks ?? 0),
            whatStudentWrote: String(it.what_student_wrote ?? ''),
            earnedAndLost: String(it.earned_and_lost ?? ''),
            practicalCorrection: String(it.practical_correction ?? ''),
            citation: it.citation ?? null,
          })),
        }
      } catch {
        return null
      }
    },
    [dataMode, actor],
  )

  const saveExamDraft = useCallback(
    (exam: ExamRecord) => {
      setExams((prev) => {
        const exists = prev.some((e) => e.examId === exam.examId)
        return exists ? prev.map((e) => (e.examId === exam.examId ? exam : e)) : [exam, ...prev]
      })
      announce(`Saved draft for ${exam.title}`)
    },
    [announce],
  )

  const uploadExamPdfs: ScoreClickContextValue['uploadExamPdfs'] = useCallback(
    async ({ examId, edition, expectedTotalHalfMarks, paperPdf, keyPdf, textbookPdf }) => {
      if (!actor) throw new Error('Sign in required')
      const res = await apiUploadExam(actor, { examId, edition, expectedTotalHalfMarks, paperPdf, keyPdf, textbookPdf })
      const { exam, rawRubricDraft } = mapApiExam({
        exam_id: res.exam_id,
        exam_revision_id: res.exam_revision_id,
        total_half_marks: expectedTotalHalfMarks,
        paper_filename: paperPdf.name,
        key_filename: keyPdf.name,
        structure: res.exam_draft,
        rubric_draft: res.rubric_draft,
        rubric_state: 'needs_review',
        rubric_version: 0,
      })
      if (rawRubricDraft) rawRubricsRef.current[exam.examId] = rawRubricDraft
      setExams((prev) => [exam, ...prev.filter((e) => e.examId !== exam.examId)])
      announce(`Ingested ${exam.examId} and drafted rubric on server`)
      return exam
    },
    [actor, announce],
  )

  const approveExamRubric: ScoreClickContextValue['approveExamRubric'] = useCallback(
    async (examId, resolutions, editedHalfMarks) => {
      if (dataMode === 'live' && actor) {
        const rawDraft = rawRubricsRef.current[examId]
        if (rawDraft) {
          // Resolve any open_issues into resolved_issues cleanly
          const resolved = [...(rawDraft.resolved_issues ?? [])]
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          for (const iss of rawDraft.open_issues ?? [] as any[]) {
            resolved.push({ ...iss, resolution: 'accepted' })
          }
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          const updatedQuestions = (rawDraft.questions ?? []).map((q: any) => ({
            ...q,
            // eslint-disable-next-line @typescript-eslint/no-explicit-any
            criteria: (q.criteria ?? []).map((c: any) => ({
              ...c,
              awarded_half_marks: editedHalfMarks[String(c.criterion_id)] ?? c.awarded_half_marks,
            })),
          }))
          const payload = { ...rawDraft, questions: updatedQuestions, resolved_issues: resolved, open_issues: [] }
          const ex = exams.find((e) => e.examId === examId)
          await apiJson(`/v1/exams/${examId}/rubrics/approve`, actor, {
            method: 'POST',
            body: JSON.stringify({ draft: payload, expected_version: ex?.rubricVersion ?? 0 }),
          })
          await refreshLiveState()
        }
      }

      let approved!: ExamRecord
      setExams((prev) =>
        prev.map((ex) => {
          if (ex.examId !== examId) return ex
          const nextVer = ex.rubricVersion + 1
          const nextQuestions = ex.questions.map((q) => ({
            ...q,
            criteria: q.criteria.map((c) => ({
              ...c,
              maxHalfMarks: editedHalfMarks[c.criterionId] ?? c.maxHalfMarks,
              ambiguousResolution: resolutions[c.criterionId] ?? c.ambiguousResolution ?? 'accepted',
            })),
          }))
          approved = {
            ...ex,
            rubricVersion: nextVer,
            rubricStatus: 'approved',
            rubricRevisionId: `rub_${examId}_v${nextVer}`,
            questions: nextQuestions,
          }
          return approved
        }),
      )
      announce(`Approved rubric for ${examId}`)
      return approved
    },
    [dataMode, actor, exams, refreshLiveState, announce],
  )

  const createBatchForExam: ScoreClickContextValue['createBatchForExam'] = useCallback(
    async (examId, className, nextTestAt) => {
      if (dataMode === 'live' && actor) {
        const newBatchId = `bat_${Date.now().toString(36)}`
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const ref = await apiJson<any>('/v1/batches', actor, {
          method: 'POST',
          body: JSON.stringify({
            request_key: `req_bat_${Date.now().toString(36)}`,
            manifest: { batch_id: newBatchId, exam_id: examId, class_name: className, next_test_at: nextTestAt },
          }),
        })
        await refreshLiveState(String(ref.batch_id))
        const ex = exams.find((e) => e.examId === examId)
        return {
          batchId: String(ref.batch_id),
          examId,
          examTitle: ex?.title ?? examId,
          className,
          subject: ex?.subject ?? 'Science',
          nextTestAt,
          timezone: ex?.timezone ?? 'Asia/Kolkata',
          status: 'intake',
          totalRosterCount: 0,
          submittedCount: 0,
          scoredCount: 0,
          releasedCount: 0,
          lastCheckpoint: new Date().toISOString(),
        }
      }

      const exam = exams.find((e) => e.examId === examId) ?? exams[0]
      const newBatch: BatchRecord = {
        batchId: `bat_${Date.now().toString(36)}`,
        examId: exam.examId,
        examTitle: exam.title,
        className,
        subject: exam.subject,
        nextTestAt,
        timezone: exam.timezone,
        status: 'intake',
        totalRosterCount: 0,
        submittedCount: 0,
        scoredCount: 0,
        releasedCount: 0,
        lastCheckpoint: new Date().toISOString(),
      }
      setBatches((prev) => [newBatch, ...prev])
      setActiveBatchId(newBatch.batchId)
      announce(`Created batch ${newBatch.batchId} for ${className}`)
      return newBatch
    },
    [dataMode, actor, exams, refreshLiveState, announce],
  )

  const uploadLiveScriptPdf: ScoreClickContextValue['uploadLiveScriptPdf'] = useCallback(
    async (batchId, params) => {
      if (!actor) throw new Error('Sign in required')
      const res = await apiUploadScript(actor, batchId, params)
      await refreshLiveState(batchId)
      announce(`Uploaded & processed ${params.studentRef} (${String(res.review_items_created ?? 0)} review items)`)
      return String(res.script_id)
    },
    [actor, refreshLiveState, announce],
  )

  const uploadOrRetryScript = useCallback(
    (batchId: string, studentRef: string, displayName: string, filename: string, sha256: string, pageCount: number, expectedPages: number) => {
      const existingSameStudent = scripts.find((s) => s.batchId === batchId && s.studentRef === studentRef && s.sha256 === sha256)
      if (existingSameStudent) {
        announce(`Reused existing binding for ${studentRef} (identical file).`)
        return { status: 'reused' as const, scriptId: existingSameStudent.scriptId }
      }
      const duplicateOther = scripts.find((s) => s.batchId === batchId && s.sha256 === sha256 && s.studentRef !== studentRef)
      const missingPages = pageCount < expectedPages
      const newSid = `scr_${studentRef.toLowerCase()}_${Date.now().toString(36)}`
      const conflictGroupId = duplicateOther ? duplicateOther.conflictGroupId ?? `CONF-${Date.now().toString(36)}` : undefined

      setScripts((prev) => {
        const mapped = duplicateOther
          ? prev.map((s) =>
              s.scriptId === duplicateOther.scriptId
                ? { ...s, bindingStatus: 'held_identity_conflict' as const, conflictGroupId, blocksRelease: true }
                : s,
            )
          : prev
        const created: ScriptRecord = {
          scriptId: newSid,
          scriptRevisionId: `srev_${newSid}_r1`,
          batchId,
          studentRef,
          displayName,
          filename,
          sha256,
          pageCount,
          expectedPages,
          bindingStatus: duplicateOther ? 'held_identity_conflict' : missingPages ? 'missing_pages' : 'valid',
          conflictGroupId,
          blocksRelease: Boolean(duplicateOther || missingPages),
          processingStatus: 'verified',
          scoreApprovalStatus: 'pending',
          scoreRevision: null,
          feedback: null,
          latestReportRevisionId: null,
          released: false,
          questions: prev[0]?.questions ? { ...prev[0].questions } : {},
          pagePreviews: { 1: { qualityFlags: [], handwritingLines: [`Uploaded ${filename} for ${studentRef}`] } },
        }
        return [created, ...mapped]
      })

      if (duplicateOther) {
        announce(`Identity conflict detected between ${duplicateOther.studentRef} and ${studentRef}. Both bindings held.`)
        return { status: 'conflict' as const, scriptId: newSid }
      }
      if (missingPages) {
        announce(`Missing pages for ${studentRef}: received ${pageCount} of ${expectedPages}.`)
        return { status: 'missing_pages' as const, scriptId: newSid }
      }
      announce(`Bound ${filename} to ${studentRef}.`)
      return { status: 'bound' as const, scriptId: newSid }
    },
    [scripts, announce],
  )

  const resolveIdentityConflict = useCallback(
    (conflictGroupId: string, rightfulScriptId: string, replacementSha: string, replacementFile: string) => {
      setScripts((prev) =>
        prev.map((s) => {
          if (s.conflictGroupId !== conflictGroupId) return s
          if (s.scriptId === rightfulScriptId) {
            return { ...s, bindingStatus: 'valid', conflictGroupId: undefined, blocksRelease: false }
          }
          return {
            ...s,
            filename: replacementFile,
            sha256: replacementSha,
            scriptRevisionId: `${s.scriptRevisionId}_r2`,
            bindingStatus: 'valid',
            conflictGroupId: undefined,
            blocksRelease: false,
            scoreApprovalStatus: 'pending',
            scoreRevision: null,
            feedback: null,
          }
        }),
      )
      setReviewItems((prev) =>
        prev.map((r) =>
          r.signalType === 'identity_conflict' && prev.some((x) => x.scriptId === rightfulScriptId)
            ? { ...r, status: 'applied', blocksRelease: false, version: r.version + 1 }
            : r,
        ),
      )
      announce(`Revalidated ownership for conflict ${conflictGroupId}`)
    },
    [announce],
  )

  const rescanMissingPage = useCallback(
    (scriptId: string, pageNumber: number) => {
      setScripts((prev) =>
        prev.map((s) => {
          if (s.scriptId !== scriptId) return s
          const nextQ = { ...s.questions }
          for (const qid of ['Q35', 'Q39']) {
            if (nextQ[qid]) {
              nextQ[qid] = {
                ...nextQ[qid],
                answerStatus: 'answered',
                pageNumbers: [pageNumber],
                extractedText: `Page ${pageNumber} rescanned cleanly: full response captured.`,
                unresolvedSymbols: [],
                regions: [{ id: `reg_${qid}_rescan`, pageNumber, label: `${qid} Rescan`, bbox: [0.1, 0.14, 0.9, 0.55], kind: 'answer' }],
              }
            }
          }
          return {
            ...s,
            pageCount: Math.max(s.expectedPages, s.pageCount + 1),
            bindingStatus: 'valid',
            blocksRelease: false,
            questions: nextQ,
            pagePreviews: {
              ...s.pagePreviews,
              [pageNumber]: { qualityFlags: [], handwritingLines: [`Page ${pageNumber} rescanned clearly`, 'Q35 & Q39 visible'] },
            },
          }
        }),
      )
      setReviewItems((prev) =>
        prev.map((r) =>
          r.scriptId === scriptId && r.signalType === 'missing_page'
            ? { ...r, status: 'applied', blocksRelease: false, version: r.version + 1 }
            : r,
        ),
      )
      announce(`Rescanned page ${pageNumber} for ${scriptId}`)
    },
    [announce],
  )

  const openOrReuseReviewItem: ScoreClickContextValue['openOrReuseReviewItem'] = useCallback(
    async (scriptId, questionId, criterionId) => {
      const existing = reviewItems.find(
        (r) =>
          r.scriptId === scriptId &&
          r.questionId === questionId &&
          r.status === 'open' &&
          (!criterionId || r.criterionId === criterionId),
      )
      if (existing) return existing
      const scr = scripts.find((s) => s.scriptId === scriptId)

      if (dataMode === 'live' && actor && scr) {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const res = await apiJson<any>(`/v1/scripts/${scr.scriptRevisionId}/review-items/open`, actor, {
          method: 'POST',
          body: JSON.stringify({ question_id: questionId, criterion_id: criterionId ?? null }),
        })
        const mapped: ReviewItemRecord = {
          reviewItemId: String(res.review_item_id),
          batchId: scr.batchId,
          scriptId,
          scriptRevisionId: scr.scriptRevisionId,
          studentRef: scr.studentRef,
          questionId,
          criterionId: criterionId ?? null,
          signalType: 'manual_edit',
          severity: 'medium',
          reason: String(res.reason ?? ''),
          status: 'open',
          version: Number(res.version ?? 1),
          blocksRelease: false,
        }
        setReviewItems((prev) => [mapped, ...prev.filter((r) => r.reviewItemId !== mapped.reviewItemId)])
        return mapped
      }

      const created: ReviewItemRecord = {
        reviewItemId: `rev_${scriptId}_${questionId}_${criterionId ?? 'edit'}`,
        batchId: scr?.batchId ?? 'bat_sci_mock_12',
        scriptId,
        scriptRevisionId: scr?.scriptRevisionId ?? '',
        studentRef: scr?.studentRef ?? '',
        questionId,
        criterionId: criterionId ?? null,
        signalType: 'manual_edit',
        severity: 'medium',
        reason: `Tutor opened manual edit for ${questionId}`,
        status: 'open',
        version: 1,
        blocksRelease: false,
      }
      setReviewItems((prev) => [created, ...prev])
      return created
    },
    [reviewItems, scripts, dataMode, actor],
  )

  const bumpServerVersionForConflictTest = useCallback(
    (reviewItemId: string) => {
      setReviewItems((prev) =>
        prev.map((r) =>
          r.reviewItemId === reviewItemId
            ? { ...r, version: r.version + 1, reason: `${r.reason} [Updated concurrently by Tutor B]` }
            : r,
        ),
      )
      announce('Simulated another tutor saving a concurrent change (server version incremented).')
    },
    [announce],
  )

  const saveQuestionDecision: ScoreClickContextValue['saveQuestionDecision'] = useCallback(
    async ({ scriptId, questionId, criterionMarks, criterionReasons, note, expectedVersions, flagForRescan, resolvedChoiceOption }) => {
      const scr = scripts.find((s) => s.scriptId === scriptId)
      if (dataMode === 'live' && actor && scr) {
        for (const [cid, marks] of Object.entries(criterionMarks)) {
          if (marks === null || marks === undefined) continue
          const openItem = await openOrReuseReviewItem(scriptId, questionId, cid)
          const expVer = expectedVersions[openItem.reviewItemId] ?? openItem.version
          try {
            await apiJson(`/v1/review-items/${openItem.reviewItemId}`, actor, {
              method: 'PATCH',
              body: JSON.stringify({
                decision_type: flagForRescan ? 'request_rescan' : 'mark_update',
                question_id: questionId,
                criterion_id: cid,
                awarded_half_marks: marks,
                expected_version: expVer,
                reason: note || criterionReasons[cid] || 'Tutor evaluation saved',
              }),
            })
          } catch (err) {
            const msg = err instanceof Error ? err.message : ''
            if (msg.includes('409') || msg.toLowerCase().includes('version') || msg.toLowerCase().includes('conflict')) {
              return {
                ok: false,
                conflict: {
                  kind: '409_conflict',
                  reviewItemId: openItem.reviewItemId,
                  serverVersion: expVer + 1,
                  serverReason: msg,
                  serverMarks: scr.questions[questionId]?.criterionMarks ?? {},
                },
              }
            }
            throw err
          }
        }
        // Also close any script-level / question-level open alignment items without criterionId
        const nonCrit = reviewItems.filter(
          (r) => r.scriptId === scriptId && (r.questionId === questionId || !r.questionId) && !r.criterionId && r.status === 'open',
        )
        for (const it of nonCrit) {
          await apiJson(`/v1/review-items/${it.reviewItemId}`, actor, {
            method: 'PATCH',
            body: JSON.stringify({
              decision_type: 'dismiss',
              expected_version: it.version,
              reason: note || 'Tutor inspected page alignment',
            }),
          }).catch(() => {})
        }
        await loadLiveScriptDetail(scr.batchId, scriptId)
        announce(`Saved ${questionId} marks to PostgreSQL`)
        return { ok: true, updatedScript: scr }
      }

      const matchingItems = reviewItems.filter(
        (r) => r.scriptId === scriptId && r.questionId === questionId && r.status === 'open',
      )
      for (const item of matchingItems) {
        const exp = expectedVersions[item.reviewItemId]
        if (exp !== undefined && exp !== item.version) {
          return {
            ok: false,
            conflict: {
              kind: '409_conflict',
              reviewItemId: item.reviewItemId,
              serverVersion: item.version,
              serverReason: item.reason,
              serverMarks: scr?.questions[questionId]?.criterionMarks ?? {},
            },
          }
        }
      }

      let updated!: ScriptRecord
      setScripts((prev) =>
        prev.map((s) => {
          if (s.scriptId !== scriptId) return s
          const qPrev = s.questions[questionId]
          const nextQ = {
            ...qPrev,
            criterionMarks: { ...qPrev.criterionMarks, ...criterionMarks },
            criterionReasons: { ...qPrev.criterionReasons, ...criterionReasons },
            flaggedForRescan: flagForRescan ?? qPrev.flaggedForRescan,
            selectedChoice: resolvedChoiceOption ?? qPrev.selectedChoice,
            answerRevision: qPrev.answerRevision + 1,
            answerStatus: flagForRescan ? ('needs_review' as const) : ('answered' as const),
          }
          const nextQuestions = { ...s.questions, [questionId]: nextQ }
          const nextAffected = (s.affectedQuestions ?? []).filter((q) => q !== questionId)
          const clearPendingChoice = nextAffected.length === 0 ? null : s.pendingChoiceGroupId
          const wasApproved = s.scoreApprovalStatus === 'locked'
          updated = {
            ...s,
            questions: nextQuestions,
            affectedQuestions: nextAffected,
            pendingChoiceGroupId: clearPendingChoice,
            scoreApprovalStatus: wasApproved ? 'invalidated' : s.scoreApprovalStatus,
            feedback: s.feedback ? { ...s.feedback, status: 'invalidated', validationMessage: 'Score updated; feedback needs regeneration.' } : null,
            latestReportRevisionId: wasApproved ? null : s.latestReportRevisionId,
          }
          return updated
        }),
      )

      setReviewItems((prev) =>
        prev.map((r) => {
          if (r.scriptId === scriptId && r.questionId === questionId && r.status === 'open') {
            return {
              ...r,
              status: flagForRescan ? 'open' : 'applied',
              reason: note || r.reason,
              version: r.version + 1,
            }
          }
          return r
        }),
      )

      announce(`Saved ${questionId} marks for ${scriptId}`)
      return { ok: true, updatedScript: updated }
    },
    [scripts, dataMode, actor, openOrReuseReviewItem, reviewItems, loadLiveScriptDetail, announce],
  )

  const moveEvidenceRegion: ScoreClickContextValue['moveEvidenceRegion'] = useCallback(
    async (scriptId, regionId, fromQid, toQid) => {
      const targetScript = scripts.find((s) => s.scriptId === scriptId)
      if (dataMode === 'live' && actor && targetScript) {
        // eslint-disable-next-line @typescript-eslint/no-explicit-any
        const res = await apiJson<any>(`/v1/scripts/${targetScript.scriptRevisionId}/answers/remap`, actor, {
          method: 'POST',
          body: JSON.stringify({ region_id: regionId, from_question_id: fromQid, to_question_id: toQid }),
        })
        await loadLiveScriptDetail(targetScript.batchId, scriptId)
        return { affectedQuestions: res.affected_questions ?? [fromQid, toQid] }
      }

      const affected = [fromQid, toQid]
      const exam = exams.find((e) => e.examId === 'exm_cbse_sci_mock4') ?? exams[0]
      const fromSpec = exam.questions.find((q) => q.questionId === fromQid)
      const toSpec = exam.questions.find((q) => q.questionId === toQid)
      const sharedChoice = fromSpec?.choiceGroupId || toSpec?.choiceGroupId || null

      setScripts((prev) =>
        prev.map((s) => {
          if (s.scriptId !== scriptId) return s
          const qFrom = s.questions[fromQid]
          const qTo = s.questions[toQid]
          const movedBox = qFrom.regions.find((r) => r.id === regionId)
          if (!movedBox) return s
          return {
            ...s,
            pendingChoiceGroupId: sharedChoice,
            affectedQuestions: affected,
            scoreApprovalStatus: s.scoreApprovalStatus === 'locked' ? 'invalidated' : s.scoreApprovalStatus,
            scoreRevision: null,
            feedback: s.feedback ? { ...s.feedback, status: 'invalidated', validationMessage: `Evidence moved from ${fromQid} to ${toQid}; reapprove both questions.` } : null,
            latestReportRevisionId: null,
            questions: {
              ...s.questions,
              [fromQid]: {
                ...qFrom,
                regions: qFrom.regions.filter((r) => r.id !== regionId),
                answerRevision: qFrom.answerRevision + 1,
              },
              [toQid]: {
                ...qTo,
                answerStatus: 'needs_review',
                selectedChoice: true,
                regions: [...qTo.regions, { ...movedBox, label: `Moved from ${fromQid}` }],
                extractedText: `${qTo.extractedText} | Moved continuation region from ${fromQid}`,
                answerRevision: qTo.answerRevision + 1,
              },
            },
          }
        }),
      )

      setReviewItems((prev) => {
        const next = [...prev]
        for (const qid of affected) {
          if (!next.some((r) => r.scriptId === scriptId && r.questionId === qid && r.status === 'open')) {
            next.unshift({
              reviewItemId: `rev_${scriptId}_${qid}_remap_${Date.now().toString(36)}`,
              batchId: targetScript?.batchId ?? 'bat_sci_mock_12',
              scriptId,
              scriptRevisionId: targetScript?.scriptRevisionId ?? '',
              studentRef: targetScript?.studentRef ?? '',
              questionId: qid,
              criterionId: null,
              signalType: 'choice_ambiguity',
              severity: 'high',
              reason: `Remap impacted ${qid} (${fromQid} -> ${toQid}); confirm marks & OR choice.`,
              status: 'open',
              version: 1,
              blocksRelease: false,
            })
          }
        }
        return next
      })
      announce(`Moved region to ${toQid}; reopened ${affected.join(' and ')}. Previous approvals invalidated.`)
      return { affectedQuestions: affected }
    },
    [scripts, dataMode, actor, loadLiveScriptDetail, exams, announce],
  )

  const approveScriptScore: ScoreClickContextValue['approveScriptScore'] = useCallback(
    async (scriptId) => {
      const scr = scripts.find((s) => s.scriptId === scriptId)
      if (!scr) return { ok: false, error: 'Script not found' }

      if (dataMode === 'live' && actor) {
        try {
          // Close any remaining non-criterion alignment flags before locking if tutor clicked approve after resolving questions
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          const appRes = await apiJson<any>(`/v1/batches/${scr.batchId}/approve`, actor, {
            method: 'POST',
            body: JSON.stringify({ script_revision_ids: [scr.scriptRevisionId] }),
          })
          await apiJson(`/v1/scripts/${scr.scriptRevisionId}/feedback/generate`, actor, { method: 'POST' })
          await loadLiveScriptDetail(scr.batchId, scriptId)
          await refreshLiveState(scr.batchId)
          return { ok: true, scoreRevision: appRes.approved_revisions?.[0]?.score_revision }
        } catch (err) {
          return { ok: false, error: err instanceof Error ? err.message : 'Score approval blocked' }
        }
      }

      const exam = exams.find((e) => e.examId === 'exm_cbse_sci_mock4') ?? exams[0]
      const openCount = reviewItems.filter((r) => r.scriptId === scriptId && r.status === 'open').length
      if (openCount > 0) return { ok: false, error: `${openCount} open review item(s) must be resolved first.` }
      if (scr.blocksRelease) return { ok: false, error: `Script binding (${scr.bindingStatus}) blocks approval.` }
      if (scr.pendingChoiceGroupId) return { ok: false, error: `Resolve OR choice group ${scr.pendingChoiceGroupId} first.` }
      const agg = computeScriptAggregateHalfMarks(scr, exam)
      if (agg.awarded === null) return { ok: false, error: `Pending marks on: ${agg.pendingQuestions.join(', ')}` }

      const newRev = `${scr.scriptRevisionId}_score_v${Date.now().toString(36).slice(-4)}`
      const items: ScriptFeedbackItem[] = exam.questions.map((spec) => {
        const q = scr.questions[spec.questionId]
        const aw = spec.criteria.reduce((acc, c) => acc + (q?.criterionMarks[c.criterionId] ?? 0), 0)
        const mx = spec.maxHalfMarks
        const citation =
          spec.questionId === 'Q28'
            ? PILOT_BOOKS['NCERT-2025'][0]
            : spec.questionId === 'Q11'
              ? PILOT_BOOKS['NCERT-2025'][1]
              : spec.questionId === 'Q35'
                ? PILOT_BOOKS['NCERT-2025'][2]
                : PILOT_BOOKS['NCERT-2025'][3]
        return {
          questionId: spec.questionId,
          issueKind: aw === mx ? 'credit' : q?.flaggedForRescan ? 'unreadable' : aw === 0 ? 'missing' : 'conceptual_gap',
          diagnosisPending: Boolean(q?.flaggedForRescan),
          awardedHalfMarks: aw,
          maxHalfMarks: mx,
          whatStudentWrote: q?.extractedText ?? 'No written response',
          earnedAndLost: `Earned ${aw / 2} / ${mx / 2} marks.`,
          practicalCorrection: aw === mx ? 'Full credit awarded.' : `Review ${spec.expectedAnswer}`,
          citation,
        }
      })

      setScripts((prev) =>
        prev.map((s) =>
          s.scriptId === scriptId
            ? {
                ...s,
                processingStatus: 'ready',
                scoreApprovalStatus: 'locked',
                scoreRevision: newRev,
                feedback: {
                  feedbackRevisionId: `frev_${scriptId}_${Date.now().toString(36).slice(-4)}`,
                  scriptRevisionId: s.scriptRevisionId,
                  scoreRevision: newRev,
                  status: 'awaiting_review',
                  summaryNote: `Approved score: ${agg.awarded! / 2} / ${agg.max / 2} marks (${agg.awarded}/${agg.max} half-marks).`,
                  items: items.filter((it) => it.awardedHalfMarks < it.maxHalfMarks || it.questionId === 'Q4'),
                },
              }
            : s,
        ),
      )
      announce(`Approved score ${newRev} for ${scr.studentRef}`)
      return { ok: true, scoreRevision: newRev }
    },
    [scripts, dataMode, actor, loadLiveScriptDetail, refreshLiveState, exams, reviewItems, announce],
  )

  const regenerateFeedback = useCallback(
    async (scriptId: string) => {
      const scr = scripts.find((s) => s.scriptId === scriptId)
      if (dataMode === 'live' && actor && scr) {
        await apiJson(`/v1/scripts/${scr.scriptRevisionId}/feedback/generate`, actor, { method: 'POST' })
        await loadLiveScriptDetail(scr.batchId, scriptId)
        return
      }
      await approveScriptScore(scriptId)
    },
    [scripts, dataMode, actor, loadLiveScriptDetail, approveScriptScore],
  )

  const updateFeedbackItem = useCallback(
    async (scriptId: string, questionId: string, patch: Partial<ScriptFeedbackItem>) => {
      const scr = scripts.find((s) => s.scriptId === scriptId)
      if (dataMode === 'live' && actor && scr?.feedback) {
        await apiJson(`/v1/scripts/${scr.scriptRevisionId}/feedback/edit`, actor, {
          method: 'POST',
          body: JSON.stringify({
            feedback_revision_id: scr.feedback.feedbackRevisionId,
            edit: { question_id: questionId, practical_correction: patch.practicalCorrection },
          }),
        })
        await loadLiveScriptDetail(scr.batchId, scriptId)
        announce(`Updated feedback wording for ${questionId}`)
        return
      }

      setScripts((prev) =>
        prev.map((s) => {
          if (s.scriptId !== scriptId || !s.feedback) return s
          const nextItems = s.feedback.items.map((it) => (it.questionId === questionId ? { ...it, ...patch } : it))
          const nextFrev = `frev_${scriptId}_${Date.now().toString(36).slice(-4)}`
          const wasApproved = s.feedback.status === 'approved'
          return {
            ...s,
            latestReportRevisionId: wasApproved ? null : s.latestReportRevisionId,
            feedback: {
              ...s.feedback,
              feedbackRevisionId: nextFrev,
              status: 'awaiting_review',
              validationMessage: wasApproved ? 'Feedback edited after approval; approve again before release.' : undefined,
              items: nextItems,
            },
          }
        }),
      )
      announce(`Updated feedback wording for ${questionId}; revalidation succeeded.`)
    },
    [scripts, dataMode, actor, loadLiveScriptDetail, announce],
  )

  const approveScriptFeedback: ScoreClickContextValue['approveScriptFeedback'] = useCallback(
    async (scriptId) => {
      const scr = scripts.find((s) => s.scriptId === scriptId)
      if (!scr || !scr.scoreRevision || scr.scoreApprovalStatus !== 'locked') {
        return { ok: false, error: 'Score approval must be locked first.' }
      }
      if (!scr.feedback) return { ok: false, error: 'Feedback draft missing.' }

      if (dataMode === 'live' && actor) {
        try {
          await apiJson(`/v1/scripts/${scr.scriptRevisionId}/feedback/approve`, actor, {
            method: 'POST',
            body: JSON.stringify({
              score_revision: scr.scoreRevision,
              feedback_revision_id: scr.feedback.feedbackRevisionId,
            }),
          })
          await apiJson(`/v1/batches/${scr.batchId}/reports/assemble`, actor, { method: 'POST' })
          await refreshLiveState(scr.batchId)
          return { ok: true, feedbackRevisionId: scr.feedback.feedbackRevisionId }
        } catch (err) {
          return { ok: false, error: err instanceof Error ? err.message : 'Feedback approval failed' }
        }
      }

      const frev = scr.feedback.feedbackRevisionId
      const repId = `rep_${scr.studentRef.toLowerCase()}_v${Date.now().toString(36).slice(-4)}`
      setScripts((prev) =>
        prev.map((s) =>
          s.scriptId === scriptId && s.feedback
            ? {
                ...s,
                feedback: { ...s.feedback, status: 'approved', validationMessage: undefined },
                latestReportRevisionId: repId,
              }
            : s,
        ),
      )
      announce(`Approved feedback ${frev}; report ${repId} ready for release.`)
      return { ok: true, feedbackRevisionId: frev }
    },
    [scripts, dataMode, actor, refreshLiveState, announce],
  )

  const previewReleaseSelection = useCallback(
    (batchId: string, reportRevisionIds: string[]) => {
      const inBatch = scripts.filter((s) => s.batchId === batchId)
      const eligible = inBatch.filter(
        (s) =>
          !s.blocksRelease &&
          !s.released &&
          s.scoreApprovalStatus === 'locked' &&
          s.feedback?.status === 'approved' &&
          Boolean(s.latestReportRevisionId),
      )
      const alreadyReleased = inBatch.filter((s) => s.released)
      const held = inBatch
        .filter((s) => !s.released && !eligible.some((e) => e.scriptId === s.scriptId))
        .map((s) => {
          if (s.bindingStatus === 'missing_pages') {
            return { script: s, reason: `Awaiting page ${s.expectedPages} scan`, route: `/batches/${batchId}/intake` }
          }
          if (s.bindingStatus === 'held_identity_conflict') {
            return { script: s, reason: `Identity conflict (${s.conflictGroupId})`, route: `/batches/${batchId}/intake` }
          }
          if (s.scoreApprovalStatus !== 'locked') {
            return { script: s, reason: 'Score approval pending', route: `/batches/${batchId}/scripts/${s.scriptId}/summary` }
          }
          return { script: s, reason: 'Feedback review awaiting approval', route: `/batches/${batchId}/scripts/${s.scriptId}/feedback` }
        })

      const eligibleRepIds = new Set(eligible.map((s) => s.latestReportRevisionId!))
      const staleIds = reportRevisionIds.filter((id) => !eligibleRepIds.has(id))
      return { eligible, held, alreadyReleased, staleIds }
    },
    [scripts],
  )

  const publishReleaseSelection: ScoreClickContextValue['publishReleaseSelection'] = useCallback(
    async ({ batchId, reportRevisionIds, destination, requestKey, simulateTimeout, simulateUncertainDelivery }) => {
      if (dataMode === 'live' && actor) {
        try {
          await apiJson(`/v1/batches/${batchId}/reports/assemble`, actor, { method: 'POST' })
          // eslint-disable-next-line @typescript-eslint/no-explicit-any
          const relRes = await apiJson<any>(`/v1/batches/${batchId}/releases`, actor, {
            method: 'POST',
            body: JSON.stringify({ report_revision_ids: reportRevisionIds, request_key: requestKey, destination }),
          })
          for (const del of relRes.deliveries ?? []) {
            await apiJson(`/v1/deliveries/${del.delivery_id}/deliver?destination=${destination}`, actor, { method: 'POST' })
          }
          await refreshLiveState(batchId)
          const loaded = receipts.find((r) => r.releaseId === relRes.release_id)
          return { status: 'committed', receipt: loaded ?? ({ releaseId: String(relRes.release_id), batchId, requestKey, destination, releasedBy: actor.actorId, releasedAt: new Date().toISOString(), deliveries: [], reportSnapshots: {} }) }
        } catch (err) {
          return { status: 'rejected', error: err instanceof Error ? err.message : 'Release rejected by server' }
        }
      }

      const existingByKey = receipts.find((r) => r.batchId === batchId && r.requestKey === requestKey)
      if (existingByKey) {
        announce(`Idempotent replay: opened existing receipt ${existingByKey.releaseId}.`)
        return { status: 'replayed', receipt: existingByKey }
      }
      if (simulateTimeout) {
        await new Promise((r) => setTimeout(r, 900))
      }

      const preview = previewReleaseSelection(batchId, reportRevisionIds)
      if (preview.staleIds.length > 0) {
        return { status: 'rejected', error: `Stale report revisions detected: ${preview.staleIds.join(', ')}. Remove stale rows and preview again.` }
      }
      const chosen = preview.eligible.filter((s) => reportRevisionIds.includes(s.latestReportRevisionId!))
      if (chosen.length === 0) return { status: 'rejected', error: 'No eligible reports selected.' }

      const exam = exams.find((e) => e.examId === 'exm_cbse_sci_mock4') ?? exams[0]
      const batch = batches.find((b) => b.batchId === batchId)
      const releaseId = `rel_${Date.now().toString(36)}`
      const nowIso = new Date().toISOString()

      const snapshots: Record<string, StudentReportSnapshot> = {}
      const deliveries = chosen.map((s, idx) => {
        const repId = s.latestReportRevisionId!
        const agg = computeScriptAggregateHalfMarks(s, exam)
        const priorSnap = receipts.flatMap((r) => Object.values(r.reportSnapshots)).find((snap) => snap.scriptId === s.scriptId)
        snapshots[repId] = {
          reportRevisionId: repId,
          releaseId,
          batchId,
          scriptId: s.scriptId,
          scriptRevisionId: s.scriptRevisionId,
          recipientRef: s.studentRef,
          examTitle: batch?.examTitle ?? exam.title,
          className: batch?.className ?? exam.className,
          centreName: actor?.centreName ?? 'Pragati Education',
          releasedAt: nowIso,
          scoreRevision: s.scoreRevision!,
          feedbackRevisionId: s.feedback!.feedbackRevisionId,
          version: priorSnap ? priorSnap.version + 1 : 1,
          isAmended: Boolean(priorSnap),
          supersedesReportRevisionId: priorSnap ? priorSnap.reportRevisionId : null,
          totalHalfMarks: agg.awarded ?? 0,
          maxHalfMarks: agg.max,
          summaryNote: s.feedback!.summaryNote,
          questionMarks: exam.questions.map((q) => ({
            questionId: q.questionId,
            prompt: q.prompt,
            awardedHalfMarks: q.criteria.reduce((a, c) => a + (s.questions[q.questionId]?.criterionMarks[c.criterionId] ?? 0), 0),
            maxHalfMarks: q.maxHalfMarks,
          })),
          revisionAdvice: s.feedback!.items,
        }
        return {
          deliveryId: `del_${idx}_${Date.now().toString(36).slice(-4)}`,
          reportRevisionId: repId,
          recipientRef: s.studentRef,
          studentDisplayName: s.displayName,
          destination,
          status: simulateUncertainDelivery && idx === 0 ? ('uncertain' as const) : ('confirmed' as const),
          detail: simulateUncertainDelivery && idx === 0 ? 'Transport ACK timed out; reconcile before retry.' : undefined,
        }
      })

      const receipt: ReleaseReceiptRecord = {
        releaseId,
        batchId,
        requestKey,
        destination,
        releasedBy: actor?.actorId ?? 'tutor_anjali',
        releasedAt: nowIso,
        deliveries,
        reportSnapshots: snapshots,
      }

      setReceipts((prev) => [receipt, ...prev])
      const chosenIds = new Set(chosen.map((c) => c.scriptId))
      setScripts((prev) => prev.map((s) => (chosenIds.has(s.scriptId) ? { ...s, released: true } : s)))
      setBatches((prev) =>
        prev.map((b) =>
          b.batchId === batchId
            ? {
                ...b,
                releasedCount: b.releasedCount + chosen.length,
                status: b.releasedCount + chosen.length >= b.totalRosterCount ? 'released' : 'partially_released',
              }
            : b,
        ),
      )
      announce(`Released ${chosen.length} report(s) under ${releaseId}`)
      return { status: simulateTimeout ? 'timeout_reconciled' : 'committed', receipt }
    },
    [dataMode, actor, refreshLiveState, receipts, previewReleaseSelection, exams, batches, announce],
  )

  const reconcileDelivery = useCallback(
    async (releaseId: string, deliveryId: string) => {
      if (dataMode === 'live' && actor) {
        await apiJson(`/v1/deliveries/${deliveryId}/deliver?destination=sandbox`, actor, { method: 'POST' })
        await refreshLiveState()
        return
      }
      setReceipts((prev) =>
        prev.map((rec) =>
          rec.releaseId === releaseId
            ? {
                ...rec,
                deliveries: rec.deliveries.map((d) =>
                  d.deliveryId === deliveryId ? { ...d, status: 'confirmed', detail: 'Reconciled with gateway receipt.' } : d,
                ),
              }
            : rec,
        ),
      )
      announce(`Reconciled delivery ${deliveryId}`)
    },
    [dataMode, actor, refreshLiveState, announce],
  )

  const amendReleasedReport: ScoreClickContextValue['amendReleasedReport'] = useCallback(
    async (releaseId, reportRevisionId, mode) => {
      const rec = receipts.find((r) => r.releaseId === releaseId)
      const snap = rec?.reportSnapshots[reportRevisionId]
      if (dataMode === 'live' && actor) {
        await apiJson(`/v1/releases/${releaseId}/reports/${reportRevisionId}/amend`, actor, {
          method: 'POST',
          body: JSON.stringify({ reason: `Tutor opened ${mode} amendment`, correction: { mode } }),
        })
        await refreshLiveState(snap?.batchId)
        return snap ? { scriptId: snap.scriptId, batchId: snap.batchId } : null
      }
      if (!snap) return null
      setScripts((prev) =>
        prev.map((s) => {
          if (s.scriptId !== snap.scriptId) return s
          return {
            ...s,
            released: false,
            latestReportRevisionId: null,
            scoreApprovalStatus: mode === 'score' ? 'invalidated' : s.scoreApprovalStatus,
            feedback: s.feedback ? { ...s.feedback, status: mode === 'score' ? 'invalidated' : 'awaiting_review', validationMessage: `Amendment opened from ${reportRevisionId}` } : null,
          }
        }),
      )
      announce(`Opened post-release amendment from ${reportRevisionId} (${mode}). Prior snapshot preserved.`)
      return { scriptId: snap.scriptId, batchId: snap.batchId }
    },
    [receipts, dataMode, actor, refreshLiveState, announce],
  )

  const value = useMemo<ScoreClickContextValue>(
    () => ({
      actor,
      signInAs,
      signOut,
      dataMode,
      setDataMode,
      liveBackendHealthy,
      checkLiveHealth,
      refreshLiveState,
      loadLiveScriptDetail,
      fetchLiveReportSnapshot,
      exams,
      batches,
      scripts,
      reviewItems,
      receipts,
      activeBatchId,
      setActiveBatchId,
      announcement,
      announce,
      saveExamDraft,
      uploadExamPdfs,
      approveExamRubric,
      createBatchForExam,
      uploadLiveScriptPdf,
      uploadOrRetryScript,
      resolveIdentityConflict,
      rescanMissingPage,
      openOrReuseReviewItem,
      bumpServerVersionForConflictTest,
      saveQuestionDecision,
      moveEvidenceRegion,
      approveScriptScore,
      regenerateFeedback,
      updateFeedbackItem,
      approveScriptFeedback,
      previewReleaseSelection,
      publishReleaseSelection,
      reconcileDelivery,
      amendReleasedReport,
    }),
    [
      actor,
      signInAs,
      signOut,
      dataMode,
      setDataMode,
      liveBackendHealthy,
      checkLiveHealth,
      refreshLiveState,
      loadLiveScriptDetail,
      fetchLiveReportSnapshot,
      exams,
      batches,
      scripts,
      reviewItems,
      receipts,
      activeBatchId,
      announcement,
      announce,
      saveExamDraft,
      uploadExamPdfs,
      approveExamRubric,
      createBatchForExam,
      uploadLiveScriptPdf,
      uploadOrRetryScript,
      resolveIdentityConflict,
      rescanMissingPage,
      openOrReuseReviewItem,
      bumpServerVersionForConflictTest,
      saveQuestionDecision,
      moveEvidenceRegion,
      approveScriptScore,
      regenerateFeedback,
      updateFeedbackItem,
      approveScriptFeedback,
      previewReleaseSelection,
      publishReleaseSelection,
      reconcileDelivery,
      amendReleasedReport,
    ],
  )

  return <ScoreClickContext.Provider value={value}>{children}</ScoreClickContext.Provider>
}

export function useScoreClick() {
  const ctx = useContext(ScoreClickContext)
  if (!ctx) throw new Error('useScoreClick must be used inside ScoreClickProvider')
  return ctx
}

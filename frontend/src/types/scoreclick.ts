export type UserRole = 'tutor' | 'owner' | 'student'

export type DataSourceMode = 'fixture' | 'live'

export interface SessionActor {
  actorId: string
  displayName: string
  role: UserRole
  centreId: string
  centreName: string
}

export interface BookExcerpt {
  edition: string
  chapter: string
  section: string
  printedPage: number
  pdfPage: number
  excerpt: string
}

export interface CriterionSpec {
  criterionId: string
  questionId: string
  description: string
  maxHalfMarks: number
  acceptedEquivalents: string[]
  requiresUnit?: boolean
  requiresStateSymbol?: boolean
  alternativeGroupId?: string | null
  ambiguousResolution?: 'open' | 'accepted' | 'adjusted'
}

export interface QuestionSpec {
  questionId: string
  numberLabel: string
  section: string
  questionType: 'mcq' | 'numerical' | 'equation' | 'diagram' | 'theory'
  prompt: string
  maxHalfMarks: number
  choiceGroupId?: string | null
  optionLabel?: string | null
  paperPage: number
  keyPage: number
  expectedAnswer: string
  criteria: CriterionSpec[]
}

export interface ExamRecord {
  rubricDraftError?: string
  examId: string
  title: string
  board: string
  className: string
  subject: string
  maxHalfMarks: number
  nextTestAt: string
  timezone: string
  edition: string
  rubricRevisionId: string | null
  rubricStatus: 'draft' | 'needs_review' | 'approved'
  rubricVersion: number
  sources: {
    paper: { filename: string; status: 'uploaded' | 'parsed' | 'error'; pages: number }
    key: { filename: string; status: 'uploaded' | 'matched' | 'error'; pages: number }
    textbook: { edition: string; status: 'indexed' | 'pending' | 'error'; sectionsIndexed: number }
  }
  questions: QuestionSpec[]
}

export interface NormalizedBox {
  id: string
  pageNumber: number
  label: string
  /** Normalized [left, top, right, bottom] in 0..1 */
  bbox: [number, number, number, number]
  kind: 'answer' | 'diagram' | 'unit' | 'equation' | 'mcq'
}

export interface QuestionEvalRecord {
  questionId: string
  scriptRevisionId: string
  answerStatus: 'answered' | 'confirmed_blank' | 'missing_evidence' | 'needs_review'
  confidence: number
  pageNumbers: number[]
  extractedText: string
  unresolvedSymbols: string[]
  /** Normalised regions on scanned pages */
  regions: NormalizedBox[]
  /** Per criterion awarded half-marks (null = pending tutor decision) */
  criterionMarks: Record<string, number | null>
  criterionReasons: Record<string, string>
  selectedChoice?: boolean
  /** Revision tracking for optimistic concurrency */
  answerRevision: number
  flaggedForRescan?: boolean
  budgetBlockedSecondRead?: boolean
}

export interface ReviewItemRecord {
  reviewItemId: string
  batchId: string
  scriptId: string
  scriptRevisionId: string
  studentRef: string
  questionId: string
  criterionId: string | null
  signalType:
    | 'low_confidence'
    | 'disagreement'
    | 'budget_blocked_second_read'
    | 'unmapped_region'
    | 'choice_ambiguity'
    | 'page_quality_issue'
    | 'identity_conflict'
    | 'missing_page'
    | 'manual_edit'
  severity: 'blocker' | 'high' | 'medium' | 'low'
  reason: string
  status: 'open' | 'applied' | 'dismissed'
  version: number
  blocksRelease: boolean
}

export interface ScriptFeedbackItem {
  questionId: string
  issueKind: 'slip' | 'conceptual_gap' | 'unreadable' | 'missing' | 'credit'
  diagnosisPending: boolean
  awardedHalfMarks: number
  maxHalfMarks: number
  whatStudentWrote: string
  earnedAndLost: string
  practicalCorrection: string
  citation?: BookExcerpt | null
}

export interface FeedbackDraftRecord {
  feedbackRevisionId: string
  scriptRevisionId: string
  scoreRevision: string
  status: 'generating' | 'awaiting_review' | 'validation_issue' | 'approved' | 'invalidated'
  summaryNote: string
  items: ScriptFeedbackItem[]
  validationMessage?: string
}

export interface ScriptRecord {
  scriptId: string
  scriptRevisionId: string
  batchId: string
  studentRef: string
  /** Kept separate from StudentReportSnapshot body for privacy */
  displayName: string
  filename: string
  sha256: string
  pageCount: number
  expectedPages: number
  bindingStatus: 'valid' | 'held_identity_conflict' | 'missing_pages'
  conflictGroupId?: string
  coverObservedName?: string
  blocksRelease: boolean
  processingStatus: 'queued' | 'mapped' | 'graded' | 'verified' | 'ready'
  scoreApprovalStatus: 'pending' | 'locked' | 'invalidated'
  scoreRevision: string | null
  /** True when an OR group has unresolved overlap after remap */
  pendingChoiceGroupId?: string | null
  affectedQuestions?: string[]
  feedback: FeedbackDraftRecord | null
  latestReportRevisionId: string | null
  released: boolean
  questions: Record<string, QuestionEvalRecord>
  pagePreviews: Record<number, { qualityFlags: string[]; handwritingLines: string[]; diagramHint?: string; imageUrl?: string }>
}

export interface BatchRecord {
  batchId: string
  examId: string
  examTitle: string
  className: string
  subject: string
  nextTestAt: string
  timezone: string
  status: 'intake' | 'active' | 'partially_released' | 'released'
  totalRosterCount: number
  submittedCount: number
  scoredCount: number
  releasedCount: number
  lastCheckpoint: string
}

export interface StudentReportSnapshot {
  reportRevisionId: string
  releaseId: string
  batchId: string
  scriptId: string
  scriptRevisionId: string
  recipientRef: string
  examTitle: string
  className: string
  centreName: string
  releasedAt: string
  scoreRevision: string
  feedbackRevisionId: string
  version: number
  isAmended: boolean
  supersedesReportRevisionId: string | null
  totalHalfMarks: number
  maxHalfMarks: number
  summaryNote: string
  questionMarks: Array<{
    questionId: string
    prompt: string
    awardedHalfMarks: number
    maxHalfMarks: number
  }>
  revisionAdvice: ScriptFeedbackItem[]
}

export interface ReleaseDeliveryRow {
  deliveryId: string
  reportRevisionId: string
  recipientRef: string
  studentDisplayName: string
  destination: 'sandbox' | 'email_stub' | 'portal_stub'
  status: 'pending' | 'confirmed' | 'uncertain' | 'failed'
  detail?: string
}

export interface ReleaseReceiptRecord {
  releaseId: string
  batchId: string
  requestKey: string
  destination: 'sandbox' | 'email_stub' | 'portal_stub'
  releasedBy: string
  releasedAt: string
  deliveries: ReleaseDeliveryRow[]
  reportSnapshots: Record<string, StudentReportSnapshot>
}

export function formatHalfMarks(halfMarks: number | null | undefined): string {
  if (halfMarks === null || halfMarks === undefined) return '—'
  const val = halfMarks / 2
  return Number.isInteger(val) ? String(val) : val.toFixed(1)
}

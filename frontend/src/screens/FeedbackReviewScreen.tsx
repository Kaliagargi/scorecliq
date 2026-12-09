import React, { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft, ArrowRight, BookOpen, CheckCircle2, Edit3, RefreshCw } from 'lucide-react'
import { useScoreClick } from '../context/ScoreClickContext'
import { TutorShell } from '../components/Shell'
import { ReportBody } from '../components/ReportBody'
import { StatusChip } from '../components/SharedUI'
import { computeScriptAggregateHalfMarks, PILOT_BOOKS } from '../data/pilotFixture'
import { StudentReportSnapshot } from '../types/scoreclick'

export const FeedbackReviewScreen: React.FC = () => {
  const { batchId, scriptId } = useParams<{ batchId: string; scriptId: string }>()
  const {
    exams,
    batches,
    scripts,
    dataMode,
    loadLiveScriptDetail,
    regenerateFeedback,
    updateFeedbackItem,
    approveScriptFeedback,
  } = useScoreClick()
  const navigate = useNavigate()

  useEffect(() => {
    if (dataMode === 'live' && batchId && scriptId) {
      void loadLiveScriptDetail(batchId, scriptId)
    }
  }, [dataMode, batchId, scriptId, loadLiveScriptDetail])

  const [editingQid, setEditingQid] = useState<string | null>(null)
  const [editText, setEditText] = useState('')
  const [editBookIdx, setEditBookIdx] = useState(0)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const script = scripts.find((s) => s.scriptId === scriptId)
  const batch = batches.find((b) => b.batchId === batchId) ?? batches[0]
  const exam = exams.find((e) => e.examId === (batch?.examId ?? 'exm_cbse_sci_mock4')) ?? exams[0]

  if (!script) {
    return (
      <TutorShell>
        <div className="bg-[#202023] border border-[#323238] rounded-xl p-6 text-xs text-[#A9A49A]">Script not found.</div>
      </TutorShell>
    )
  }

  const fb = script.feedback
  const agg = computeScriptAggregateHalfMarks(script, exam)
  const books = PILOT_BOOKS['NCERT-2025']

  const previewSnapshot: StudentReportSnapshot | null = fb
    ? {
        reportRevisionId: script.latestReportRevisionId ?? 'DRAFT PREVIEW',
        releaseId: 'draft',
        batchId: script.batchId,
        scriptId: script.scriptId,
        scriptRevisionId: script.scriptRevisionId,
        recipientRef: script.studentRef,
        examTitle: batch.examTitle,
        className: batch.className,
        centreName: 'Pragati Education',
        releasedAt: new Date().toISOString(),
        scoreRevision: script.scoreRevision ?? 'pending',
        feedbackRevisionId: fb.feedbackRevisionId,
        version: 1,
        isAmended: false,
        supersedesReportRevisionId: null,
        totalHalfMarks: agg.awarded ?? 0,
        maxHalfMarks: agg.max,
        summaryNote: fb.summaryNote,
        questionMarks: exam.questions.map((q) => ({
          questionId: q.questionId,
          prompt: q.prompt,
          awardedHalfMarks: q.criteria.reduce((a, c) => a + (script.questions[q.questionId]?.criterionMarks[c.criterionId] ?? 0), 0),
          maxHalfMarks: q.maxHalfMarks,
        })),
        revisionAdvice: fb.items,
      }
    : null

  return (
    <TutorShell>
      <div className="space-y-6">
        <header className="bg-[#202023] border border-[#323238] rounded-xl p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => navigate(`/batches/${batchId}/scripts/${script.scriptId}/summary`)}
              className="tap-target px-3 py-1.5 rounded-lg border border-[#323238] text-xs text-[#F6F3ED] inline-flex items-center gap-1.5 hover:border-[#E3CAA0]"
            >
              <ArrowLeft className="w-3.5 h-3.5" /> Correct Score (06)
            </button>
            <div className="flex flex-wrap gap-2">
              {fb && (
                <StatusChip
                  tone={fb.status === 'approved' ? 'success' : fb.status === 'invalidated' ? 'danger' : 'warning'}
                  label={`Feedback: ${fb.status.replace('_', ' ')}`}
                />
              )}
              {script.scoreRevision && <StatusChip tone="gold" label={`Score ${script.scoreRevision}`} />}
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-2 border-t border-[#323238]">
            <div>
              <div className="text-xs text-[#E3CAA0] font-semibold">07 · Feedback Review &amp; Student Preview</div>
              <h1 className="text-xl font-semibold text-[#F6F3ED] mt-0.5">
                {script.studentRef} · {script.displayName}
              </h1>
              <p className="text-xs text-[#A9A49A] mt-0.5">
                Shared ReportBody rendered in the exact student reading order. Editing approved wording invalidates release eligibility until reapproved.
              </p>
            </div>
            <button
              type="button"
              onClick={() => void regenerateFeedback(script.scriptId)}
              className="tap-target px-3 py-2 rounded-lg border border-[#323238] text-xs text-[#F6F3ED] inline-flex items-center gap-1.5 hover:border-[#E3CAA0]"
            >
              <RefreshCw className="w-3.5 h-3.5" /> Regenerate Draft
            </button>
          </div>
          {fb?.validationMessage && (
            <div className="p-3 rounded-lg bg-amber-500/10 border border-amber-500/40 text-xs text-amber-200">{fb.validationMessage}</div>
          )}
          {errorMsg && (
            <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/40 text-xs text-rose-200">{errorMsg}</div>
          )}
        </header>

        {!previewSnapshot ? (
          <div className="bg-[#202023] border border-[#323238] rounded-xl p-6 text-center space-y-3">
            <p className="text-xs text-[#A9A49A]">Approve the script score in Screen 06 before drafting student feedback.</p>
            <button
              type="button"
              onClick={() => navigate(`/batches/${batchId}/scripts/${script.scriptId}/summary`)}
              className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold"
            >
              Go to Script Summary (06)
            </button>
          </div>
        ) : (
          <ReportBody
            snapshot={previewSnapshot}
            tutorControls={(item) =>
              editingQid === item.questionId ? (
                <div className="space-y-2.5 text-xs">
                  <label className="block space-y-1">
                    <span className="text-[#A9A49A]">Edit Practical Correction</span>
                    <textarea
                      rows={2}
                      value={editText}
                      onChange={(e) => setEditText(e.target.value)}
                      className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED]"
                    />
                  </label>
                  <label className="block space-y-1">
                    <span className="text-[#A9A49A] inline-flex items-center gap-1">
                      <BookOpen className="w-3.5 h-3.5 text-[#E3CAA0]" /> Textbook Reference (Printed vs PDF Page Locator)
                    </span>
                    <select
                      value={editBookIdx}
                      onChange={(e) => setEditBookIdx(Number(e.target.value))}
                      className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED]"
                    >
                      {books.map((bk, idx) => (
                        <option key={idx} value={idx}>
                          {bk.chapter} · Printed p.{bk.printedPage} (PDF p.{bk.pdfPage})
                        </option>
                      ))}
                    </select>
                  </label>
                  <div className="flex justify-end gap-2">
                    <button type="button" onClick={() => setEditingQid(null)} className="px-3 py-1.5 text-[#A9A49A]">
                      Cancel
                    </button>
                    <button
                      type="button"
                      onClick={async () => {
                        await updateFeedbackItem(script.scriptId, item.questionId, {
                          practicalCorrection: editText,
                          citation: books[editBookIdx],
                        })
                        setEditingQid(null)
                      }}
                      className="px-3 py-1.5 rounded bg-[#E3CAA0] text-[#101011] font-semibold"
                    >
                      Save &amp; Revalidate Feedback
                    </button>
                  </div>
                </div>
              ) : (
                <div className="flex justify-end">
                  <button
                    type="button"
                    onClick={() => {
                      setEditingQid(item.questionId)
                      setEditText(item.practicalCorrection)
                      const idx = books.findIndex((b) => b.printedPage === item.citation?.printedPage)
                      setEditBookIdx(idx >= 0 ? idx : 0)
                    }}
                    className="px-3 py-1.5 rounded-lg border border-[#323238] text-xs text-[#E3CAA0] inline-flex items-center gap-1.5 hover:border-[#E3CAA0]"
                  >
                    <Edit3 className="w-3.5 h-3.5" /> Edit Wording / Citation
                  </button>
                </div>
              )
            }
          />
        )}

        {/* Footer Actions */}
        {previewSnapshot && (
          <footer className="bg-[#202023] border border-[#323238] rounded-xl p-4 flex flex-wrap items-center justify-between gap-3">
            <button
              type="button"
              onClick={() => navigate(`/batches/${batchId}/scripts/${script.scriptId}/summary`)}
              className="tap-target px-4 py-2 rounded-lg border border-[#323238] text-xs font-medium text-[#F6F3ED]"
            >
              Correct Score (Reopens 06)
            </button>

            <div className="flex flex-wrap gap-2">
              {fb?.status === 'approved' ? (
                <button
                  type="button"
                  onClick={() => navigate(`/batches/${batchId}/releases`)}
                  className="tap-target px-5 py-2.5 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-2"
                >
                  <CheckCircle2 className="w-4 h-4" />
                  <span>Go to Release Readiness (08)</span>
                  <ArrowRight className="w-4 h-4" />
                </button>
              ) : (
                <button
                  type="button"
                  disabled={script.scoreApprovalStatus !== 'locked' || fb?.status === 'invalidated'}
                  onClick={async () => {
                    const res = await approveScriptFeedback(script.scriptId)
                    if (!res.ok) setErrorMsg(res.error ?? 'Approval blocked')
                    else navigate(`/batches/${batchId}/releases`)
                  }}
                  className="tap-target px-5 py-2.5 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-2 disabled:opacity-40"
                >
                  <CheckCircle2 className="w-4 h-4" />
                  <span>Approve Feedback &amp; Open Releases (08)</span>
                </button>
              )}
            </div>
          </footer>
        )}
      </div>
    </TutorShell>
  )
}

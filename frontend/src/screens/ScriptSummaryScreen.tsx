import React, { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { AlertTriangle, ArrowLeft, ArrowRight, Edit3, Lock, ShieldCheck } from 'lucide-react'
import { useScoreClick } from '../context/ScoreClickContext'
import { TutorShell } from '../components/Shell'
import { MarkValue, StatusChip } from '../components/SharedUI'
import { computeQuestionTotalHalfMarks, computeScriptAggregateHalfMarks } from '../data/pilotFixture'

export const ScriptSummaryScreen: React.FC = () => {
  const { batchId, scriptId } = useParams<{ batchId: string; scriptId: string }>()
  const { exams, batches, scripts, reviewItems, dataMode, loadLiveScriptDetail, approveScriptScore, openOrReuseReviewItem } = useScoreClick()
  const navigate = useNavigate()
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  useEffect(() => {
    if (dataMode === 'live' && batchId && scriptId) {
      void loadLiveScriptDetail(batchId, scriptId)
    }
  }, [dataMode, batchId, scriptId, loadLiveScriptDetail])

  const script = scripts.find((s) => s.scriptId === scriptId)
  const batch = batches.find((b) => b.batchId === batchId)
  const exam = exams.find((e) => e.examId === (batch?.examId ?? 'exm_cbse_sci_mock4')) ?? exams[0]

  if (!script) {
    return (
      <TutorShell>
        <div className="bg-[#202023] border border-[#323238] rounded-xl p-6 text-xs text-[#A9A49A]">Script not found.</div>
      </TutorShell>
    )
  }

  const openItems = reviewItems.filter((r) => r.scriptId === script.scriptId && r.status === 'open')
  const agg = computeScriptAggregateHalfMarks(script, exam)
  const canApprove =
    openItems.length === 0 && !script.blocksRelease && !script.pendingChoiceGroupId && agg.awarded !== null

  return (
    <TutorShell>
      <div className="space-y-6">
        {/* Identity Bar */}
        <section className="bg-[#202023] border border-[#323238] rounded-xl p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <button
              type="button"
              onClick={() => navigate(`/batches/${batchId}/queue`)}
              className="tap-target px-3 py-1.5 rounded-lg border border-[#323238] text-xs text-[#F6F3ED] inline-flex items-center gap-1.5 hover:border-[#E3CAA0]"
            >
              <ArrowLeft className="w-3.5 h-3.5" /> Back to Queue
            </button>
            <div className="flex flex-wrap gap-2">
              <StatusChip
                tone={script.scoreApprovalStatus === 'locked' ? 'success' : script.scoreApprovalStatus === 'invalidated' ? 'danger' : 'warning'}
                label={`Score: ${script.scoreApprovalStatus}`}
              />
              {script.blocksRelease && <StatusChip tone="danger" label={script.bindingStatus.replace('_', ' ')} />}
            </div>
          </div>

          <div className="flex flex-wrap items-end justify-between gap-3 pt-2 border-t border-[#323238]">
            <div>
              <div className="text-xs text-[#E3CAA0] font-semibold">06 · Script Summary &amp; Score Approval</div>
              <h1 className="text-xl font-semibold text-[#F6F3ED] mt-0.5">
                {script.studentRef} · {script.displayName}
              </h1>
              <p className="text-xs text-[#A9A49A] mt-0.5 font-mono">
                Script Rev: {script.scriptRevisionId} · Rubric: {exam.rubricRevisionId} · Pages: {script.pageCount}/{script.expectedPages}
              </p>
            </div>
            <div className="text-right">
              <div className="text-xs text-[#A9A49A]">Aggregate Total</div>
              {script.pendingChoiceGroupId || agg.awarded === null ? (
                <div className="text-lg font-semibold text-amber-300">Total Pending</div>
              ) : (
                <div className="text-xl font-bold text-[#E3CAA0]">
                  <MarkValue awarded={agg.awarded} max={agg.max} highlight />
                </div>
              )}
            </div>
          </div>
        </section>

        {/* Blockers */}
        {(!canApprove || errorMsg) && (
          <section className="bg-amber-500/10 border border-amber-500/40 rounded-xl p-4 space-y-2 text-xs text-amber-200">
            <div className="flex items-center gap-2 font-semibold text-sm">
              <AlertTriangle className="w-4 h-4" /> Approval Blockers
            </div>
            {errorMsg && <div>{errorMsg}</div>}
            {script.blocksRelease && (
              <div className="flex items-center justify-between gap-2">
                <span>Intake binding ({script.bindingStatus}) prevents score lock.</span>
                <button
                  type="button"
                  onClick={() => navigate(`/batches/${batchId}/intake`)}
                  className="px-3 py-1 rounded bg-[#E3CAA0] text-[#101011] font-semibold"
                >
                  Fix in Intake (03)
                </button>
              </div>
            )}
            {script.pendingChoiceGroupId && (
              <div>Unresolved OR group {script.pendingChoiceGroupId}; review both affected questions below.</div>
            )}
            {openItems.length > 0 && (
              <div>
                {openItems.length} open review item(s): {openItems.map((o) => o.questionId || o.signalType).join(', ')}
              </div>
            )}
          </section>
        )}

        {/* Question Ledger (Every question including unflagged ones!) */}
        <section className="bg-[#202023] border border-[#323238] rounded-xl p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">Question Ledger (Viewing creates zero review items)</h2>
            <span className="text-xs text-[#A9A49A]">Click Edit on any unflagged question to open/reuse a criterion review item.</span>
          </div>

          <div className="divide-y divide-[#323238]">
            {exam.questions.map((spec) => {
              const qEval = script.questions[spec.questionId]
              const total = qEval ? computeQuestionTotalHalfMarks(qEval, spec) : null
              const openFlag = openItems.find((o) => o.questionId === spec.questionId)
              const isAffected = script.affectedQuestions?.includes(spec.questionId)

              return (
                <div key={spec.questionId} className="py-3 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs font-semibold text-[#E3CAA0]">{spec.questionId}</span>
                      <span className="text-xs font-medium text-[#F6F3ED]">{spec.section}</span>
                      {spec.choiceGroupId && (
                        <StatusChip
                          tone={qEval?.selectedChoice ? 'gold' : 'neutral'}
                          label={`${spec.choiceGroupId} · ${qEval?.selectedChoice ? 'Selected' : 'Not chosen'}`}
                        />
                      )}
                      {openFlag && <StatusChip tone="warning" label={openFlag.signalType.replace('_', ' ')} />}
                      {isAffected && <StatusChip tone="danger" label="Remap Affected" />}
                    </div>
                    <div className="text-xs text-[#A9A49A]">{spec.prompt}</div>
                  </div>

                  <div className="flex items-center gap-3 shrink-0">
                    <MarkValue awarded={total} max={spec.maxHalfMarks} />
                    <button
                      type="button"
                      onClick={async () => {
                        if (!openFlag) {
                          await openOrReuseReviewItem(script.scriptId, spec.questionId, spec.criteria[0]?.criterionId)
                        }
                        navigate(`/batches/${batchId}/scripts/${script.scriptId}/questions/${spec.questionId}`)
                      }}
                      className="tap-target px-3 py-1.5 rounded-lg border border-[#323238] text-xs font-medium text-[#F6F3ED] hover:border-[#E3CAA0] inline-flex items-center gap-1.5"
                    >
                      <Edit3 className="w-3.5 h-3.5" />
                      <span>{openFlag ? 'Resolve' : 'Edit'}</span>
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        </section>

        {/* Score Approval Footer */}
        <footer className="bg-[#202023] border border-[#323238] rounded-xl p-4 flex flex-wrap items-center justify-between gap-3">
          <div className="text-xs text-[#A9A49A]">
            {script.scoreApprovalStatus === 'locked'
              ? `Locked revision ${script.scoreRevision}. Proceed to Feedback Review.`
              : 'Locking pins the exact score snapshot for feedback drafting.'}
          </div>

          {script.scoreApprovalStatus === 'locked' ? (
            <button
              type="button"
              onClick={() => navigate(`/batches/${batchId}/scripts/${script.scriptId}/feedback`)}
              className="tap-target px-5 py-2.5 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-2"
            >
              <Lock className="w-4 h-4" />
              <span>Open Feedback Review (07)</span>
              <ArrowRight className="w-4 h-4" />
            </button>
          ) : (
            <button
              type="button"
              disabled={!canApprove}
              onClick={async () => {
                const res = await approveScriptScore(script.scriptId)
                if (!res.ok) setErrorMsg(res.error ?? 'Blocked')
                else navigate(`/batches/${batchId}/scripts/${script.scriptId}/feedback`)
              }}
              className="tap-target px-5 py-2.5 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-2 disabled:opacity-40 disabled:cursor-not-allowed"
            >
              <ShieldCheck className="w-4 h-4" />
              <span>Approve Score &amp; Open Feedback (07)</span>
            </button>
          )}
        </footer>
      </div>
    </TutorShell>
  )
}

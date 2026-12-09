import React, { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { ArrowLeft, ArrowRight, Flag, MoveRight, RefreshCw, Save, Sparkles } from 'lucide-react'
import { ConflictErrorPayload, useScoreClick } from '../context/ScoreClickContext'
import { TutorShell } from '../components/Shell'
import { ConflictPanel, DocumentViewer, DraftGuardNotice, MarkValue, StatusChip } from '../components/SharedUI'
import { computeQuestionTotalHalfMarks } from '../data/pilotFixture'
import { formatHalfMarks } from '../types/scoreclick'

export const QuestionEvalScreen: React.FC = () => {
  const { batchId, scriptId, questionId } = useParams<{ batchId: string; scriptId: string; questionId: string }>()
  const {
    exams,
    batches,
    scripts,
    reviewItems,
    dataMode,
    loadLiveScriptDetail,
    saveQuestionDecision,
    moveEvidenceRegion,
    openOrReuseReviewItem,
    bumpServerVersionForConflictTest,
  } = useScoreClick()
  const navigate = useNavigate()

  const script = scripts.find((s) => s.scriptId === scriptId)
  const batch = batches.find((b) => b.batchId === batchId)
  const exam = exams.find((e) => e.examId === (batch?.examId ?? 'exm_cbse_sci_mock4')) ?? exams[0]

  useEffect(() => {
    if (dataMode === 'live' && batchId && scriptId) {
      void loadLiveScriptDetail(batchId, scriptId)
    }
  }, [dataMode, batchId, scriptId, loadLiveScriptDetail])
  const spec = exam.questions.find((q) => q.questionId === questionId) ?? exam.questions[0]
  const qEval = script?.questions[spec.questionId]

  const [draftMarks, setDraftMarks] = useState<Record<string, number | null>>({})
  const [draftReasons, setDraftReasons] = useState<Record<string, string>>({})
  const [note, setNote] = useState('')
  const [dirty, setDirty] = useState(false)
  const [expectedVersions, setExpectedVersions] = useState<Record<string, number>>({})
  const [conflict, setConflict] = useState<ConflictErrorPayload | null>(null)
  const [moveOpen, setMoveOpen] = useState(false)
  const [moveDestQid, setMoveDestQid] = useState(spec.questionId === 'Q12' ? 'Q13' : 'Q12')
  const [moveRegionId, setMoveRegionId] = useState('')
  const [saveBanner, setSaveBanner] = useState<string | null>(null)

  const openForQuestion = useMemo(
    () => reviewItems.filter((r) => r.scriptId === script?.scriptId && r.questionId === spec.questionId && r.status === 'open'),
    [reviewItems, script?.scriptId, spec.questionId],
  )

  useEffect(() => {
    if (!qEval) return
    setDraftMarks({ ...qEval.criterionMarks })
    setDraftReasons({ ...qEval.criterionReasons })
    setNote('')
    setDirty(false)
    setSaveBanner(null)
    const vers: Record<string, number> = {}
    for (const r of openForQuestion) vers[r.reviewItemId] = r.version
    setExpectedVersions(vers)
    setMoveRegionId(qEval.regions[qEval.regions.length - 1]?.id ?? '')
  }, [script?.scriptId, spec.questionId]) // eslint-disable-line react-hooks/exhaustive-deps

  // Keyboard shortcuts (S = save, ArrowRight = next criterion/question)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLSelectElement) return
      if (e.key === 's' || e.key === 'S') {
        e.preventDefault()
        handleSave(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })

  if (!script || !qEval) {
    return (
      <TutorShell>
        <div className="bg-[#202023] border border-[#323238] rounded-xl p-6 text-xs text-[#A9A49A]">Script or question not found.</div>
      </TutorShell>
    )
  }

  const previewTotal = computeQuestionTotalHalfMarks({ ...qEval, criterionMarks: draftMarks }, spec)

  const handleSave = async (flagForRescan: boolean, andNext = false) => {
    // Ensure a logical review item exists if tutor opened an unflagged question to edit
    if (openForQuestion.length === 0) {
      const created = await openOrReuseReviewItem(script.scriptId, spec.questionId, spec.criteria[0]?.criterionId)
      expectedVersions[created.reviewItemId] = created.version
    }
    const res = await saveQuestionDecision({
      scriptId: script.scriptId,
      questionId: spec.questionId,
      criterionMarks: draftMarks,
      criterionReasons: draftReasons,
      note: note || (flagForRescan ? 'Flagged for rescan' : 'Confirmed marks in evaluation'),
      expectedVersions,
      flagForRescan,
    })
    if (!res.ok) {
      setConflict(res.conflict)
      return
    }
    setDirty(false)
    setSaveBanner(
      flagForRescan
        ? `Flagged ${spec.questionId} for rescan (flag kept open; uncertainty never converted to zero).`
        : `Saved ${spec.questionId}: counted total ${formatHalfMarks(previewTotal)} / ${formatHalfMarks(spec.maxHalfMarks)} marks.`,
    )

    if (andNext) {
      const affected = res.updatedScript.affectedQuestions ?? []
      if (affected.length > 0) {
        navigate(`/batches/${batchId}/scripts/${script.scriptId}/questions/${affected[0]}`)
        return
      }
      const remainingOpen = reviewItems.find((r) => r.scriptId === script.scriptId && r.questionId !== spec.questionId && r.status === 'open')
      if (remainingOpen && remainingOpen.questionId) {
        navigate(`/batches/${batchId}/scripts/${script.scriptId}/questions/${remainingOpen.questionId}`)
      } else {
        navigate(`/batches/${batchId}/scripts/${script.scriptId}/summary`)
      }
    }
  }

  return (
    <TutorShell hideMobileBottomNav>
      <div className="space-y-4 pb-20">
        {/* Question Header */}
        <header className="bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2 flex-wrap">
              <button
                type="button"
                onClick={() => navigate(`/batches/${batchId}/queue`)}
                className="tap-target px-3 py-1.5 rounded-lg border border-[#323238] text-xs text-[#F6F3ED] inline-flex items-center gap-1.5 hover:border-[#E3CAA0]"
              >
                <ArrowLeft className="w-3.5 h-3.5" /> Back to queue
              </button>
              <button
                type="button"
                onClick={() => navigate(`/batches/${batchId}/scripts/${script.scriptId}/summary`)}
                className="tap-target px-3 py-1.5 rounded-lg border border-[#323238] text-xs text-[#E3CAA0] hover:border-[#E3CAA0]"
              >
                Script Summary (06)
              </button>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-xs font-mono text-[#A9A49A]">
                {script.studentRef} · {script.displayName} · rev {qEval.answerRevision}
              </span>
              {spec.choiceGroupId && <StatusChip tone="gold" label={`${spec.choiceGroupId} (${spec.optionLabel})`} />}
              {script.affectedQuestions && script.affectedQuestions.length > 0 && (
                <StatusChip tone="warning" label={`Affected questions: ${script.affectedQuestions.join(', ')}`} />
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-start justify-between gap-3 pt-1 border-t border-[#323238]">
            <div>
              <span className="text-xs font-mono text-[#E3CAA0]">
                {spec.questionId} · {spec.section} · {spec.questionType.toUpperCase()}
              </span>
              <h1 className="text-sm font-semibold text-[#F6F3ED] mt-0.5">{spec.prompt}</h1>
            </div>
            <div className="text-right">
              <div className="text-[11px] text-[#A9A49A]">{dirty ? 'Unsaved Preview' : 'Current Total'}</div>
              <MarkValue awarded={previewTotal} max={spec.maxHalfMarks} highlight />
            </div>
          </div>
        </header>

        <DraftGuardNotice dirty={dirty} />
        {saveBanner && (
          <div role="status" className="px-3.5 py-2.5 rounded-lg border border-emerald-500/40 bg-emerald-500/10 text-emerald-200 text-xs">
            {saveBanner}
          </div>
        )}

        {/* Desktop 55% Scan / 45% Rubric split; Mobile stacked */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
          {/* Left: Evidence Viewer + Transcript (55% -> 7 of 12 cols) */}
          <div className="lg:col-span-7 space-y-4">
            <DocumentViewer script={script} pageNumbers={qEval.pageNumbers.length ? qEval.pageNumbers : [1]} regions={qEval.regions} />

            {/* Move Evidence / Transcript */}
            <div className="bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-xs font-semibold uppercase tracking-wide text-[#A9A49A]">Answer Transcript &amp; Region Tools</h2>
                <div className="flex flex-wrap gap-2">
                  {qEval.regions.length > 0 && (
                    <button
                      type="button"
                      onClick={() => setMoveOpen(true)}
                      className="px-2.5 py-1.5 rounded-lg border border-[#323238] text-xs text-[#E3CAA0] hover:border-[#E3CAA0] inline-flex items-center gap-1"
                    >
                      <MoveRight className="w-3.5 h-3.5" /> Move Evidence Region
                    </button>
                  )}
                  {openForQuestion[0] && (
                    <button
                      type="button"
                      onClick={() => bumpServerVersionForConflictTest(openForQuestion[0].reviewItemId)}
                      className="px-2.5 py-1.5 rounded-lg border border-[#323238] text-xs text-[#A9A49A] hover:text-[#F6F3ED]"
                    >
                      Simulate Concurrent Edit (409)
                    </button>
                  )}
                </div>
              </div>

              <div className="bg-[#101011] border border-[#323238] rounded-lg p-3 text-xs space-y-1.5">
                <div className="flex items-center justify-between text-[#A9A49A]">
                  <span>Status: <strong className="text-[#F6F3ED]">{qEval.answerStatus}</strong></span>
                  <span>Confidence: {Math.round(qEval.confidence * 100)}%</span>
                </div>
                <p className="text-[#F6F3ED] font-serif text-sm leading-relaxed">{qEval.extractedText}</p>
                {qEval.unresolvedSymbols.length > 0 && (
                  <div className="text-amber-300 pt-1">
                    Notice: {qEval.unresolvedSymbols.join(' · ')}
                  </div>
                )}
              </div>
            </div>
          </div>

          {/* Right: Rubric Criterion Editor & Score Action Bar (45% -> 5 of 12 cols) */}
          <div className="lg:col-span-5 space-y-4">
            <div className="bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold">Criterion Marking Scheme</h2>
                <span className="text-xs text-[#A9A49A]">Expected: {spec.expectedAnswer}</span>
              </div>

              <div className="space-y-3">
                {spec.criteria.map((c) => {
                  const val = draftMarks[c.criterionId]
                  // Allowed half-mark steps 0 .. c.maxHalfMarks
                  const steps = Array.from({ length: c.maxHalfMarks + 1 }, (_, i) => i)
                  return (
                    <div key={c.criterionId} className="bg-[#101011] border border-[#323238] rounded-lg p-3 space-y-2 text-xs">
                      <div className="flex items-start justify-between gap-2">
                        <div>
                          <div className="font-semibold text-[#F6F3ED]">{c.criterionId} · {c.description}</div>
                          <div className="text-[#A9A49A] mt-0.5">{draftReasons[c.criterionId] || c.acceptedEquivalents.join(', ')}</div>
                        </div>
                        <MarkValue awarded={val ?? null} max={c.maxHalfMarks} highlight={val !== null && val !== undefined} />
                      </div>

                      <div className="flex flex-wrap gap-1.5 pt-1">
                        {steps.map((hm) => (
                          <button
                            key={hm}
                            type="button"
                            onClick={() => {
                              setDraftMarks((prev) => ({ ...prev, [c.criterionId]: hm }))
                              setDirty(true)
                            }}
                            className={`tap-target px-3 py-1.5 rounded-lg border text-xs font-mono font-semibold ${
                              val === hm
                                ? 'bg-[#E3CAA0] text-[#101011] border-[#E3CAA0]'
                                : 'bg-[#202023] text-[#F6F3ED] border-[#323238] hover:border-[#E3CAA0]'
                            }`}
                          >
                            {formatHalfMarks(hm)}
                          </button>
                        ))}
                      </div>
                    </div>
                  )
                })}
              </div>

              <label className="block space-y-1 text-xs">
                <span className="text-[#A9A49A]">Tutor Decision Note (preserved for student feedback)</span>
                <textarea
                  rows={2}
                  value={note}
                  onChange={(e) => {
                    setNote(e.target.value)
                    setDirty(true)
                  }}
                  placeholder="Optional note explaining deduction, unit verification, or override..."
                  className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-xs text-[#F6F3ED]"
                />
              </label>

              {/* Action Bar */}
              <div className="pt-2 space-y-2">
                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    onClick={() => handleSave(true, false)}
                    className="tap-target px-3 py-2.5 rounded-lg border border-amber-500/40 text-amber-200 text-xs font-medium inline-flex items-center justify-center gap-1.5 hover:bg-amber-500/10"
                  >
                    <Flag className="w-3.5 h-3.5" /> Flag Rescan
                  </button>
                  <button
                    type="button"
                    onClick={() => handleSave(false, false)}
                    className="tap-target px-3 py-2.5 rounded-lg border border-[#323238] text-[#F6F3ED] text-xs font-medium inline-flex items-center justify-center gap-1.5 hover:border-[#E3CAA0]"
                  >
                    <Save className="w-3.5 h-3.5" /> Save (S)
                  </button>
                </div>

                <button
                  type="button"
                  onClick={() => handleSave(false, true)}
                  className="w-full tap-target px-4 py-3 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center justify-center gap-2 hover:brightness-95"
                >
                  <Sparkles className="w-4 h-4" />
                  <span>{dirty ? 'Save Preview & Next' : 'Save & Next'}</span>
                  <ArrowRight className="w-4 h-4" />
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Move Evidence Modal */}
      {moveOpen && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="bg-[#202023] border border-[#E3CAA0]/50 rounded-xl max-w-md w-full p-5 space-y-4 text-xs">
            <h2 className="text-base font-semibold text-[#F6F3ED]">Move Evidence Region</h2>
            <p className="text-[#A9A49A]">
              Moving a continuation region from <strong>{spec.questionId}</strong> reopens both source and destination questions, flags dependent OR groups ({spec.choiceGroupId ?? 'none'}) as pending, and invalidates prior score/feedback/report approvals.
            </p>
            <label className="block space-y-1">
              <span className="text-[#A9A49A]">Region to move</span>
              <select
                value={moveRegionId}
                onChange={(e) => setMoveRegionId(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED]"
              >
                {qEval.regions.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.label} (p.{r.pageNumber})
                  </option>
                ))}
              </select>
            </label>
            <label className="block space-y-1">
              <span className="text-[#A9A49A]">Destination Question</span>
              <select
                value={moveDestQid}
                onChange={(e) => setMoveDestQid(e.target.value)}
                className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED]"
              >
                {exam.questions
                  .filter((q) => q.questionId !== spec.questionId)
                  .map((q) => (
                    <option key={q.questionId} value={q.questionId}>
                      {q.questionId} {q.choiceGroupId ? `(${q.choiceGroupId})` : ''}
                    </option>
                  ))}
              </select>
            </label>
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setMoveOpen(false)} className="tap-target px-3 py-2 text-[#A9A49A]">
                Cancel
              </button>
              <button
                type="button"
                onClick={async () => {
                  const res = await moveEvidenceRegion(script.scriptId, moveRegionId, spec.questionId, moveDestQid)
                  setMoveOpen(false)
                  navigate(`/batches/${batchId}/scripts/${script.scriptId}/questions/${res.affectedQuestions[0]}`)
                }}
                className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] font-semibold inline-flex items-center gap-1.5"
              >
                <RefreshCw className="w-3.5 h-3.5" /> Confirm Remap
              </button>
            </div>
          </div>
        </div>
      )}

      <ConflictPanel
        conflict={conflict}
        onCancel={() => setConflict(null)}
        onReconcileAndReload={() => {
          if (!conflict) return
          setExpectedVersions((prev) => ({ ...prev, [conflict.reviewItemId]: conflict.serverVersion }))
          setConflict(null)
          setSaveBanner(`Loaded server v${conflict.serverVersion}. Your draft marks remain ready to resubmit.`)
        }}
      />
    </TutorShell>
  )
}

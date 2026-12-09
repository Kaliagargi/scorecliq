import React, { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { BookCheck, CheckCircle2, FileText, Lock, ShieldCheck } from 'lucide-react'
import { useScoreClick } from '../context/ScoreClickContext'
import { TutorShell } from '../components/Shell'
import { DraftGuardNotice, MarkValue, StatusChip } from '../components/SharedUI'
import { PILOT_QUESTIONS } from '../data/pilotFixture'
import { ExamRecord, formatHalfMarks } from '../types/scoreclick'

export const ExamSetupScreen: React.FC = () => {
  const { examId } = useParams<{ examId?: string }>()
  const { exams, dataMode, saveExamDraft, uploadExamPdfs, approveExamRubric } = useScoreClick()
  const navigate = useNavigate()

  const existing = exams.find((e) => e.examId === examId)
  const initial: ExamRecord = existing ?? {
    examId: `exm_${Date.now().toString(36)}`,
    title: 'CBSE Class 10 Science Mock 5',
    board: 'CBSE',
    className: 'Class 10-A',
    subject: 'Science (086)',
    maxHalfMarks: 160,
    nextTestAt: '2026-12-20T09:30:00+05:30',
    timezone: 'Asia/Kolkata',
    edition: 'NCERT-2025',
    rubricRevisionId: null,
    rubricStatus: 'needs_review',
    rubricVersion: 0,
    sources: {
      paper: { filename: 'Paper_Mock5.pdf', status: 'parsed', pages: 4 },
      key: { filename: 'Key_Mock5.pdf', status: 'matched', pages: 3 },
      textbook: { edition: 'NCERT-2025', status: 'indexed', sectionsIndexed: 5 },
    },
    questions: PILOT_QUESTIONS,
  }

  const [form, setForm] = useState<ExamRecord>(initial)
  const [selectedQid, setSelectedQid] = useState<string>(initial.questions[0]?.questionId ?? 'Q4')
  const [editedHalfMarks, setEditedHalfMarks] = useState<Record<string, number>>({})
  const [resolutions, setResolutions] = useState<Record<string, 'accepted' | 'adjusted'>>({})
  const [dirty, setDirty] = useState(false)
  const [paperFile, setPaperFile] = useState<File | null>(null)
  const [keyFile, setKeyFile] = useState<File | null>(null)
  const [bookFile, setBookFile] = useState<File | null>(null)
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<string | null>(null)

  useEffect(() => {
    if (existing) {
      setForm(existing)
      setSelectedQid(existing.questions[0]?.questionId ?? 'Q4')
    }
  }, [existing])

  const readOnly = form.rubricStatus === 'approved'
  const activeQuestion = form.questions.find((q) => q.questionId === selectedQid) ?? form.questions[0]

  const validation = useMemo(() => {
    const errors: string[] = []
    let pathSum = 0
    const seenChoices = new Set<string>()
    for (const q of form.questions) {
      const critSum = q.criteria.reduce((a, c) => a + (editedHalfMarks[c.criterionId] ?? c.maxHalfMarks), 0)
      if (critSum !== q.maxHalfMarks) {
        errors.push(`${q.questionId}: criteria total ${formatHalfMarks(critSum)} disagrees with question max ${formatHalfMarks(q.maxHalfMarks)}.`)
      }
      for (const c of q.criteria) {
        if (c.ambiguousResolution === 'open' && !resolutions[c.criterionId]) {
          errors.push(`${q.questionId} (${c.criterionId}): ambiguous key resolution required before rubric approval.`)
        }
      }
      if (q.choiceGroupId) {
        if (!seenChoices.has(q.choiceGroupId)) {
          seenChoices.add(q.choiceGroupId)
          pathSum += q.maxHalfMarks
        }
      } else {
        pathSum += q.maxHalfMarks
      }
    }
    return { errors, pathSum }
  }, [form.questions, editedHalfMarks, resolutions])

  return (
    <TutorShell>
      <div className="space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="text-xs text-[#E3CAA0] font-semibold">02 · Exam Setup &amp; Rubric Approval</div>
            <h1 className="text-xl font-semibold text-[#F6F3ED] mt-0.5">{form.title}</h1>
          </div>
          {readOnly ? (
            <StatusChip tone="success" label={`Locked Revision: ${form.rubricRevisionId}`} />
          ) : (
            <StatusChip tone="warning" label="Draft · Pending Rubric Approval" />
          )}
        </div>

        <DraftGuardNotice dirty={dirty && !readOnly} />

        {/* Exam Details + Source Documents */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-7 bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-3">
            <h2 className="text-sm font-semibold">Exam Metadata</h2>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
              <label className="space-y-1">
                <span className="text-[#A9A49A]">Exam Title</span>
                <input
                  disabled={readOnly}
                  value={form.title}
                  onChange={(e) => {
                    setForm({ ...form, title: e.target.value })
                    setDirty(true)
                  }}
                  className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED] disabled:opacity-60"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[#A9A49A]">Class &amp; Subject</span>
                <input
                  disabled={readOnly}
                  value={`${form.className} · ${form.subject}`}
                  onChange={(e) => {
                    const [cls, sub] = e.target.value.split('·').map((x) => x.trim())
                    setForm({ ...form, className: cls || form.className, subject: sub || form.subject })
                    setDirty(true)
                  }}
                  className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED] disabled:opacity-60"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[#A9A49A]">Next-Test Deadline ({form.timezone})</span>
                <input
                  disabled={readOnly}
                  value={form.nextTestAt}
                  onChange={(e) => {
                    setForm({ ...form, nextTestAt: e.target.value })
                    setDirty(true)
                  }}
                  className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED] disabled:opacity-60 font-mono"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[#A9A49A]">Book Edition</span>
                <select
                  disabled={readOnly}
                  value={form.edition}
                  onChange={(e) => {
                    setForm({ ...form, edition: e.target.value })
                    setDirty(true)
                  }}
                  className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED] disabled:opacity-60"
                >
                  <option value="NCERT-2025">NCERT Class 10 Science (2025)</option>
                  <option value="NCERT-2024">NCERT Class 10 Science (2024)</option>
                </select>
              </label>
            </div>
          </div>

          <div className="lg:col-span-5 bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-3">
            <h2 className="text-sm font-semibold">Source Documents (Independent Status)</h2>
            <div className="space-y-2 text-xs">
              <div className="p-2.5 rounded-lg bg-[#101011] border border-[#323238] flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-2"><FileText className="w-4 h-4 text-[#E3CAA0]" /> {form.sources.paper.filename}</span>
                <StatusChip tone="success" label={`${form.sources.paper.pages}p parsed`} />
              </div>
              <div className="p-2.5 rounded-lg bg-[#101011] border border-[#323238] flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-2"><CheckCircle2 className="w-4 h-4 text-[#E3CAA0]" /> {form.sources.key.filename}</span>
                <StatusChip tone="success" label={`${form.sources.key.pages}p matched`} />
              </div>
              <div className="p-2.5 rounded-lg bg-[#101011] border border-[#323238] flex items-center justify-between gap-2">
                <span className="inline-flex items-center gap-2"><BookCheck className="w-4 h-4 text-[#E3CAA0]" /> Textbook {form.sources.textbook.edition}</span>
                <StatusChip tone="gold" label={`${form.sources.textbook.sectionsIndexed} sections indexed`} />
              </div>

              {dataMode === 'live' && !readOnly && (
                <div className="pt-2 border-t border-[#323238] space-y-2">
                  <div className="font-semibold text-[#E3CAA0]">Live PDF Upload (Stages 02–04)</div>
                  <label className="block space-y-0.5">
                    <span className="text-[#A9A49A]">Question Paper PDF</span>
                    <input type="file" accept=".pdf" onChange={(e) => setPaperFile(e.target.files?.[0] ?? null)} className="block w-full text-xs text-[#A9A49A]" />
                  </label>
                  <label className="block space-y-0.5">
                    <span className="text-[#A9A49A]">Official Key PDF</span>
                    <input type="file" accept=".pdf" onChange={(e) => setKeyFile(e.target.files?.[0] ?? null)} className="block w-full text-xs text-[#A9A49A]" />
                  </label>
                  <label className="block space-y-0.5">
                    <span className="text-[#A9A49A]">Textbook PDF (Optional)</span>
                    <input type="file" accept=".pdf" onChange={(e) => setBookFile(e.target.files?.[0] ?? null)} className="block w-full text-xs text-[#A9A49A]" />
                  </label>
                  {(uploadError || form.rubricDraftError) && (
                    <div role="alert" className="text-rose-300">{uploadError || form.rubricDraftError}</div>
                  )}
                  <button
                    type="button"
                    disabled={uploading || !paperFile || !keyFile}
                    onClick={async () => {
                      if (!paperFile || !keyFile) return
                      setUploading(true)
                      setUploadError(null)
                      try {
                        const ingested = await uploadExamPdfs({
                          examId: form.examId,
                          edition: form.edition,
                          expectedTotalHalfMarks: form.maxHalfMarks,
                          paperPdf: paperFile,
                          keyPdf: keyFile,
                          textbookPdf: bookFile,
                        })
                        setForm(ingested)
                        setSelectedQid(ingested.questions[0]?.questionId ?? 'Q4')
                      } catch (err) {
                        setUploadError(err instanceof Error ? err.message : 'Ingest failed')
                      } finally {
                        setUploading(false)
                      }
                    }}
                    className="w-full tap-target px-3 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] font-semibold disabled:opacity-40"
                  >
                    {uploading ? 'Parsing & Indexing PDFs...' : 'Upload & Parse PDFs on Server'}
                  </button>
                </div>
              )}
            </div>
          </div>
        </div>

        {/* Question Outline + Rubric Criterion Editor */}
        <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
          <div className="lg:col-span-5 bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-2.5">
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-semibold">Question Outline &amp; OR Groups</h2>
              <span className="text-xs text-[#A9A49A]">Sample focus block: {formatHalfMarks(validation.pathSum)} / 80 full paper</span>
            </div>
            <div className="space-y-1.5 max-h-[380px] overflow-y-auto pr-1">
              {form.questions.map((q) => {
                const openCount = q.criteria.filter((c) => c.ambiguousResolution === 'open' && !resolutions[c.criterionId]).length
                return (
                  <button
                    key={q.questionId}
                    type="button"
                    onClick={() => setSelectedQid(q.questionId)}
                    className={`w-full text-left p-2.5 rounded-lg border transition ${
                      selectedQid === q.questionId ? 'border-[#E3CAA0] bg-[#E3CAA0]/10' : 'border-[#323238] bg-[#101011] hover:border-[#A9A49A]'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-[#F6F3ED]">
                        {q.questionId} · <span className="text-[#A9A49A] font-normal">{q.questionType.toUpperCase()}</span>
                        {q.choiceGroupId && <span className="ml-1.5 text-[10px] px-1.5 py-0.5 rounded bg-[#27272b] text-[#E3CAA0]">{q.choiceGroupId}</span>}
                      </span>
                      <MarkValue awarded={q.maxHalfMarks} max={q.maxHalfMarks} />
                    </div>
                    <div className="text-[11px] text-[#A9A49A] truncate mt-1">{q.prompt}</div>
                    {openCount > 0 && !readOnly && (
                      <div className="text-[11px] text-amber-300 mt-1">{openCount} ambiguous key split needing resolution</div>
                    )}
                  </button>
                )
              })}
            </div>
          </div>

          <div className="lg:col-span-7 bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-4">
            <div className="flex items-start justify-between gap-2 pb-2 border-b border-[#323238]">
              <div>
                <span className="text-xs font-mono text-[#E3CAA0]">{activeQuestion.questionId} · Paper p.{activeQuestion.paperPage} · Key p.{activeQuestion.keyPage}</span>
                <h2 className="text-sm font-semibold text-[#F6F3ED] mt-1">{activeQuestion.prompt}</h2>
              </div>
              <MarkValue awarded={activeQuestion.maxHalfMarks} max={activeQuestion.maxHalfMarks} highlight />
            </div>

            <div className="bg-[#101011] border border-[#323238] rounded-lg p-3 text-xs">
              <span className="text-[#A9A49A]">Expected Marking Key: </span>
              <span className="text-[#F6F3ED]">{activeQuestion.expectedAnswer}</span>
            </div>

            <div className="space-y-2.5">
              {activeQuestion.criteria.map((c) => {
                const currentHalf = editedHalfMarks[c.criterionId] ?? c.maxHalfMarks
                const isOpen = c.ambiguousResolution === 'open' && !resolutions[c.criterionId]
                return (
                  <div key={c.criterionId} className="bg-[#101011] border border-[#323238] rounded-lg p-3 space-y-2 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-medium text-[#F6F3ED]">{c.criterionId}: {c.description}</span>
                      <div className="flex items-center gap-2">
                        {c.requiresUnit && <StatusChip tone="gold" label="Requires SI Unit" />}
                        {c.requiresStateSymbol && <StatusChip tone="gold" label="Requires State Symbols" />}
                      </div>
                    </div>

                    <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
                      <div className="flex items-center gap-2">
                        <span className="text-[#A9A49A]">Weight (half-marks):</span>
                        <input
                          type="number"
                          min={0}
                          max={activeQuestion.maxHalfMarks}
                          disabled={readOnly}
                          value={currentHalf}
                          onChange={(e) => {
                            setEditedHalfMarks((prev) => ({ ...prev, [c.criterionId]: Math.max(0, Number(e.target.value)) }))
                            setDirty(true)
                          }}
                          className="w-16 px-2 py-1 rounded bg-[#202023] border border-[#323238] text-[#F6F3ED] font-mono disabled:opacity-60"
                        />
                        <span className="text-[#A9A49A]">({formatHalfMarks(currentHalf)} marks)</span>
                      </div>

                      {!readOnly && c.ambiguousResolution === 'open' && (
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => {
                              setResolutions((prev) => ({ ...prev, [c.criterionId]: 'accepted' }))
                              setDirty(true)
                            }}
                            className={`px-2.5 py-1 rounded border text-xs ${
                              resolutions[c.criterionId] === 'accepted'
                                ? 'bg-[#E3CAA0] text-[#101011] border-[#E3CAA0] font-semibold'
                                : 'border-amber-500/40 text-amber-200'
                            }`}
                          >
                            {isOpen ? 'Accept Key Split' : 'Accepted'}
                          </button>
                        </div>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>

            {/* Validation Summary */}
            {validation.errors.length > 0 && !readOnly && (
              <div className="bg-amber-500/10 border border-amber-500/40 rounded-lg p-3 space-y-1 text-xs text-amber-200">
                <div className="font-semibold">Validation Summary ({validation.errors.length} action needed before approval)</div>
                <ul className="list-disc pl-4 space-y-0.5">
                  {validation.errors.map((err, i) => (
                    <li key={i}>{err}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </div>

        {/* Sticky Setup Footer */}
        <footer className="bg-[#202023] border border-[#323238] rounded-xl p-4 flex flex-wrap items-center justify-between gap-3">
          <button
            type="button"
            onClick={() => {
              saveExamDraft(form)
              setDirty(false)
              navigate('/batches')
            }}
            className="tap-target px-4 py-2 rounded-lg border border-[#323238] text-xs font-medium text-[#F6F3ED] hover:border-[#E3CAA0]"
          >
            Save Draft &amp; Return to Batches
          </button>

          {readOnly ? (
            <button
              type="button"
              onClick={() => navigate(`/exams/${form.examId}/intake`)}
              className="tap-target px-5 py-2.5 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-2"
            >
              <Lock className="w-4 h-4" />
              <span>Open Script Intake (03)</span>
            </button>
          ) : (
            <button
              type="button"
              disabled={validation.errors.length > 0 || Boolean(form.rubricDraftError)}
              onClick={async () => {
                saveExamDraft(form)
                const approved = await approveExamRubric(form.examId, resolutions, editedHalfMarks)
                setForm(approved)
                setDirty(false)
                navigate(`/exams/${form.examId}/intake`)
              }}
              className="tap-target px-5 py-2.5 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-2 disabled:opacity-40 disabled:cursor-not-allowed"
            >
              <ShieldCheck className="w-4 h-4" />
              <span>Approve Rubric &amp; Go to Intake (03)</span>
            </button>
          )}
        </footer>
      </div>
    </TutorShell>
  )
}

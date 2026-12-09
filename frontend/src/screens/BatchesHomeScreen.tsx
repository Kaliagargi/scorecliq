import React, { useMemo } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { ArrowRight, Calendar, FilePlus2, FolderOpen, Search, Sparkles } from 'lucide-react'
import { useScoreClick } from '../context/ScoreClickContext'
import { TutorShell } from '../components/Shell'
import { StatusChip } from '../components/SharedUI'

export const BatchesHomeScreen: React.FC = () => {
  const { batches, exams, scripts, reviewItems, setActiveBatchId } = useScoreClick()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()

  const q = searchParams.get('q') ?? ''
  const filter = (searchParams.get('status') as 'all' | 'active' | 'completed') ?? 'all'

  const filteredBatches = useMemo(() => {
    return batches.filter((b) => {
      if (filter === 'active' && b.status === 'released') return false
      if (filter === 'completed' && b.status !== 'released') return false
      if (q.trim()) {
        const hay = `${b.examTitle} ${b.className} ${b.batchId}`.toLowerCase()
        if (!hay.includes(q.trim().toLowerCase())) return false
      }
      return true
    })
  }, [batches, filter, q])

  const getResumeAction = (batchId: string) => {
    const batchScripts = scripts.filter((s) => s.batchId === batchId)
    const intakeHeld = batchScripts.filter((s) => s.blocksRelease)
    const openAns = reviewItems.filter((r) => r.batchId === batchId && r.status === 'open' && !r.blocksRelease)
    const awaitingFb = batchScripts.filter((s) => s.scoreApprovalStatus === 'locked' && s.feedback?.status !== 'approved')
    const readyRel = batchScripts.filter((s) => s.feedback?.status === 'approved' && !s.released)

    if (intakeHeld.length > 0) return { label: `Resolve Intake (${intakeHeld.length})`, path: `/batches/${batchId}/intake` }
    if (openAns.length > 0) return { label: `Review Queue (${openAns.length})`, path: `/batches/${batchId}/queue` }
    if (awaitingFb.length > 0) return { label: 'Review Feedback (07)', path: `/batches/${batchId}/scripts/${awaitingFb[0].scriptId}/feedback` }
    if (readyRel.length > 0) return { label: `Publish Release (${readyRel.length})`, path: `/batches/${batchId}/releases` }
    return { label: 'View Queue', path: `/batches/${batchId}/queue` }
  }

  return (
    <TutorShell>
      <div className="space-y-6">
        {/* Toolbar */}
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <h1 className="text-xl font-semibold text-[#F6F3ED]">Batches Home</h1>
            <p className="text-xs text-[#A9A49A] mt-0.5">
              Resume an active mock before the next test or start a new CBSE Class 10 Science assessment.
            </p>
          </div>
          <button
            type="button"
            onClick={() => navigate('/exams/new')}
            className="tap-target px-4 py-2.5 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center justify-center gap-2 hover:brightness-95"
          >
            <FilePlus2 className="w-4 h-4" />
            <span>New Exam Setup</span>
          </button>
        </div>

        {/* Search & Filter */}
        <div className="bg-[#202023] border border-[#323238] rounded-xl p-3.5 flex flex-col sm:flex-row gap-3 items-stretch sm:items-center justify-between">
          <div className="relative flex-1 max-w-md">
            <Search className="w-4 h-4 text-[#A9A49A] absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="search"
              value={q}
              onChange={(e) => {
                const next = new URLSearchParams(searchParams)
                if (e.target.value) next.set('q', e.target.value)
                else next.delete('q')
                setSearchParams(next)
              }}
              placeholder="Search exam, class, or batch ID..."
              aria-label="Search batches"
              className="w-full pl-9 pr-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-xs text-[#F6F3ED] placeholder-[#A9A49A] focus:outline-none focus:border-[#E3CAA0]"
            />
          </div>

          <div className="flex items-center gap-1.5">
            {(['all', 'active', 'completed'] as const).map((tab) => (
              <button
                key={tab}
                type="button"
                onClick={() => {
                  const next = new URLSearchParams(searchParams)
                  next.set('status', tab)
                  setSearchParams(next)
                }}
                className={`tap-target px-3 py-1.5 rounded-lg text-xs font-medium capitalize ${
                  filter === tab ? 'bg-[#E3CAA0] text-[#101011]' : 'bg-[#101011] text-[#A9A49A] border border-[#323238] hover:text-[#F6F3ED]'
                }`}
              >
                {tab}
              </button>
            ))}
          </div>
        </div>

        {/* Batch List */}
        {filteredBatches.length === 0 ? (
          <div className="bg-[#202023] border border-[#323238] rounded-xl p-8 text-center space-y-3">
            <FolderOpen className="w-8 h-8 text-[#E3CAA0] mx-auto" />
            <h2 className="text-sm font-semibold text-[#F6F3ED]">
              {batches.length === 0 ? 'Set up your first exam' : 'No matching batches found'}
            </h2>
            <p className="text-xs text-[#A9A49A]">
              {batches.length === 0 ? 'Upload a paper, key, and textbook to launch your first batch.' : 'Clear search or status filters to inspect all batches.'}
            </p>
            <div>
              {batches.length === 0 ? (
                <button
                  type="button"
                  onClick={() => navigate('/exams/new')}
                  className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold"
                >
                  Set up first exam
                </button>
              ) : (
                <button
                  type="button"
                  onClick={() => setSearchParams({})}
                  className="tap-target px-4 py-2 rounded-lg border border-[#323238] text-xs font-medium text-[#F6F3ED]"
                >
                  Clear filters
                </button>
              )}
            </div>
          </div>
        ) : (
          <div className="space-y-3">
            {filteredBatches.map((b) => {
              const resume = getResumeAction(b.batchId)
              const liveScripts = scripts.filter((s) => s.batchId === b.batchId)
              const releasedReal = liveScripts.filter((s) => s.released).length
              const submittedReal = liveScripts.length

              return (
                <div
                  key={b.batchId}
                  className="bg-[#202023] border border-[#323238] rounded-xl p-4 flex flex-col md:flex-row md:items-center justify-between gap-4 hover:border-[#E3CAA0]/50 transition"
                >
                  <div className="space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-semibold text-[#F6F3ED]">{b.examTitle}</span>
                      <StatusChip
                        tone={b.status === 'released' ? 'success' : b.status === 'partially_released' ? 'gold' : 'warning'}
                        label={b.status.replace('_', ' ')}
                      />
                    </div>
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-[#A9A49A]">
                      <span className="text-[#E3CAA0] font-medium">{b.className}</span>
                      <span className="inline-flex items-center gap-1">
                        <Calendar className="w-3.5 h-3.5" />
                        Next Test: {new Date(b.nextTestAt).toLocaleString()}
                      </span>
                      <span>
                        Submitted: <strong className="text-[#F6F3ED]">{submittedReal}</strong> / {b.totalRosterCount}
                      </span>
                      <span>
                        Released: <strong className="text-[#F6F3ED]">{releasedReal}</strong> / {b.totalRosterCount}
                      </span>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => {
                        setActiveBatchId(b.batchId)
                        navigate(`/batches/${b.batchId}/queue`)
                      }}
                      className="tap-target px-3.5 py-2 rounded-lg border border-[#323238] bg-[#101011] text-xs font-medium text-[#F6F3ED] hover:border-[#E3CAA0]"
                    >
                      Open Queue (04)
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setActiveBatchId(b.batchId)
                        navigate(resume.path)
                      }}
                      className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-1.5 hover:brightness-95"
                    >
                      <span>{resume.label}</span>
                      <ArrowRight className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        )}

        {/* Draft & Awaiting-Batch Exams */}
        <section className="space-y-3 pt-2">
          <div className="flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-[#E3CAA0]" />
            <h2 className="text-sm font-semibold text-[#F6F3ED]">Draft &amp; Approved Exams</h2>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            {exams.map((ex) => (
              <div key={ex.examId} className="bg-[#202023] border border-[#323238] rounded-xl p-4 flex flex-col justify-between gap-3">
                <div className="space-y-1">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-sm font-semibold text-[#F6F3ED]">{ex.title}</span>
                    <StatusChip tone={ex.rubricStatus === 'approved' ? 'success' : 'warning'} label={`Rubric: ${ex.rubricStatus.replace('_', ' ')}`} />
                  </div>
                  <div className="text-xs text-[#A9A49A]">
                    {ex.board} · {ex.className} · {ex.edition} · Max {ex.maxHalfMarks / 2} marks
                  </div>
                </div>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() => navigate(`/exams/${ex.examId}/setup`)}
                    className="tap-target px-3 py-1.5 rounded-lg border border-[#323238] text-xs text-[#F6F3ED] hover:border-[#E3CAA0]"
                  >
                    {ex.rubricStatus === 'approved' ? 'View Approved Rubric (02)' : 'Resume Rubric Setup (02)'}
                  </button>
                  {ex.rubricStatus === 'approved' && (
                    <button
                      type="button"
                      onClick={() => navigate(`/exams/${ex.examId}/intake`)}
                      className="tap-target px-3 py-1.5 rounded-lg bg-[#E3CAA0]/15 border border-[#E3CAA0]/40 text-xs font-medium text-[#E3CAA0] hover:bg-[#E3CAA0]/25"
                    >
                      Start New Batch Intake (03)
                    </button>
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>
      </div>
    </TutorShell>
  )
}

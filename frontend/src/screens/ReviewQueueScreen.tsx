import React, { useMemo } from 'react'
import { useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ArrowRight, CheckCircle2, ChevronLeft, ChevronRight, Search } from 'lucide-react'
import { useScoreClick } from '../context/ScoreClickContext'
import { TutorShell } from '../components/Shell'
import { StatusChip } from '../components/SharedUI'

type QueueFilter = 'all' | 'needs_review' | 'ready_approval' | 'awaiting_feedback' | 'ready_release' | 'released'

const PAGE_SIZE = 10

export const ReviewQueueScreen: React.FC = () => {
  const { batchId } = useParams<{ batchId: string }>()
  const { batches, scripts, reviewItems, setActiveBatchId } = useScoreClick()
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()

  const batch = batches.find((b) => b.batchId === batchId) ?? batches[0]
  const filter = (searchParams.get('filter') as QueueFilter) ?? 'all'
  const issueType = searchParams.get('issue') ?? 'all'
  const rollSearch = searchParams.get('roll') ?? ''
  const page = Math.max(1, Number(searchParams.get('page') ?? '1'))

  const batchScripts = useMemo(() => scripts.filter((s) => s.batchId === batch.batchId), [scripts, batch.batchId])

  const rowRecords = useMemo(() => {
    return batchScripts.map((s) => {
      const openItems = reviewItems.filter((r) => r.scriptId === s.scriptId && r.status === 'open')
      const blockerItems = openItems.filter((r) => r.blocksRelease)
      let milestone: QueueFilter = 'needs_review'
      if (s.released) milestone = 'released'
      else if (s.feedback?.status === 'approved' && !s.blocksRelease) milestone = 'ready_release'
      else if (s.scoreApprovalStatus === 'locked') milestone = 'awaiting_feedback'
      else if (openItems.length === 0 && !s.blocksRelease && !s.pendingChoiceGroupId) milestone = 'ready_approval'

      let nextLabel = 'Review Questions (05)'
      let nextRoute = `/batches/${batch.batchId}/scripts/${s.scriptId}/questions/${openItems[0]?.questionId || 'Q4'}`
      if (s.blocksRelease || blockerItems.length > 0) {
        nextLabel = 'Fix Intake Hold (03)'
        nextRoute = `/batches/${batch.batchId}/intake`
      } else if (openItems.length > 0) {
        nextLabel = `Evaluate ${openItems[0].questionId} (${openItems.length} flag${openItems.length > 1 ? 's' : ''})`
        nextRoute = `/batches/${batch.batchId}/scripts/${s.scriptId}/questions/${openItems[0].questionId}`
      } else if (s.scoreApprovalStatus !== 'locked') {
        nextLabel = 'Approve Score (06)'
        nextRoute = `/batches/${batch.batchId}/scripts/${s.scriptId}/summary`
      } else if (s.feedback?.status !== 'approved') {
        nextLabel = 'Review Feedback (07)'
        nextRoute = `/batches/${batch.batchId}/scripts/${s.scriptId}/feedback`
      } else if (!s.released) {
        nextLabel = 'Ready to Release (08)'
        nextRoute = `/batches/${batch.batchId}/releases`
      } else {
        nextLabel = 'View Released Report (09)'
        nextRoute = `/reports`
      }

      return { script: s, openItems, blockerItems, milestone, nextLabel, nextRoute }
    })
  }, [batchScripts, reviewItems, batch.batchId])

  const counts = useMemo(() => {
    const scored = rowRecords.filter((r) => r.openItems.length === 0 && !r.script.blocksRelease).length
    return {
      total: rowRecords.length,
      scored,
      needsReview: rowRecords.filter((r) => r.milestone === 'needs_review').length,
      readyApproval: rowRecords.filter((r) => r.milestone === 'ready_approval').length,
      awaitingFeedback: rowRecords.filter((r) => r.milestone === 'awaiting_feedback').length,
      readyRelease: rowRecords.filter((r) => r.milestone === 'ready_release').length,
      released: rowRecords.filter((r) => r.milestone === 'released').length,
    }
  }, [rowRecords])

  const filteredRows = useMemo(() => {
    return rowRecords.filter((row) => {
      if (filter !== 'all' && row.milestone !== filter) return false
      if (issueType !== 'all' && !row.openItems.some((o) => o.signalType === issueType)) return false
      if (rollSearch.trim()) {
        const hay = `${row.script.studentRef} ${row.script.displayName}`.toLowerCase()
        if (!hay.includes(rollSearch.trim().toLowerCase())) return false
      }
      return true
    })
  }, [rowRecords, filter, issueType, rollSearch])

  const totalPages = Math.max(1, Math.ceil(filteredRows.length / PAGE_SIZE))
  const safePage = Math.min(page, totalPages)
  const pagedRows = filteredRows.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE)
  const progressPct = counts.total > 0 ? Math.round((counts.scored / counts.total) * 100) : 0

  const setFilterParam = (key: string, val: string) => {
    const next = new URLSearchParams(searchParams)
    if (val && val !== 'all') next.set(key, val)
    else next.delete(key)
    if (key !== 'page') next.delete('page')
    setSearchParams(next)
  }

  return (
    <TutorShell>
      <div className="space-y-5">
        {/* Batch Summary with Champagne Gold Progress Bar */}
        <section className="bg-[#202023] border border-[#323238] rounded-xl p-5 space-y-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <div className="text-xs text-[#E3CAA0] font-semibold">04 · Batch Review Queue</div>
              <h1 className="text-xl font-semibold text-[#F6F3ED] mt-0.5">
                {batch.examTitle} · {batch.className}
              </h1>
              <p className="text-xs text-[#A9A49A] mt-0.5">
                Next test: {new Date(batch.nextTestAt).toLocaleString()} · {counts.scored} of {counts.total} scripts scored ({progressPct}%)
              </p>
            </div>
            <button
              type="button"
              onClick={() => {
                setActiveBatchId(batch.batchId)
                navigate(`/batches/${batch.batchId}/releases`)
              }}
              className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-1.5"
            >
              <span>Release Readiness ({counts.readyRelease})</span>
              <ArrowRight className="w-4 h-4" />
            </button>
          </div>

          <div className="space-y-1.5">
            <div className="w-full h-2.5 rounded-full bg-[#101011] border border-[#323238] overflow-hidden">
              <div
                className="h-full bg-[#E3CAA0] transition-all duration-300"
                style={{ width: `${progressPct}%` }}
                aria-label={`${counts.scored} of ${counts.total} scripts scored`}
              />
            </div>
            <div className="flex flex-wrap gap-4 text-xs text-[#A9A49A]">
              <span>Needs review: <strong className="text-[#F6F3ED]">{counts.needsReview}</strong></span>
              <span>Ready for score approval: <strong className="text-[#F6F3ED]">{counts.readyApproval}</strong></span>
              <span>Awaiting feedback: <strong className="text-[#F6F3ED]">{counts.awaitingFeedback}</strong></span>
              <span>Ready to release: <strong className="text-[#E3CAA0]">{counts.readyRelease}</strong></span>
              <span>Released: <strong className="text-emerald-300">{counts.released}</strong></span>
            </div>
          </div>
        </section>

        {/* Filters */}
        <section className="bg-[#202023] border border-[#323238] rounded-xl p-3.5 space-y-3">
          <div className="flex flex-wrap gap-1.5">
            {(
              [
                ['all', `All (${counts.total})`],
                ['needs_review', `Needs Review (${counts.needsReview})`],
                ['ready_approval', `Ready Score (${counts.readyApproval})`],
                ['awaiting_feedback', `Awaiting Feedback (${counts.awaitingFeedback})`],
                ['ready_release', `Ready Release (${counts.readyRelease})`],
                ['released', `Released (${counts.released})`],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                onClick={() => setFilterParam('filter', id)}
                className={`tap-target px-3 py-1.5 rounded-lg text-xs font-medium ${
                  filter === id ? 'bg-[#E3CAA0] text-[#101011]' : 'bg-[#101011] text-[#A9A49A] border border-[#323238] hover:text-[#F6F3ED]'
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="flex flex-col sm:flex-row gap-2.5">
            <div className="relative flex-1 max-w-sm">
              <Search className="w-4 h-4 text-[#A9A49A] absolute left-3 top-1/2 -translate-y-1/2" />
              <input
                type="search"
                value={rollSearch}
                onChange={(e) => setFilterParam('roll', e.target.value)}
                placeholder="Search roll ref or student name (e.g. STU-104)..."
                aria-label="Roll search"
                className="w-full pl-9 pr-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-xs text-[#F6F3ED]"
              />
            </div>

            <select
              aria-label="Issue type filter"
              value={issueType}
              onChange={(e) => setFilterParam('issue', e.target.value)}
              className="px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-xs text-[#F6F3ED]"
            >
              <option value="all">All Issue Types</option>
              <option value="low_confidence">Low Confidence / Unit</option>
              <option value="disagreement">Disagreement</option>
              <option value="budget_blocked_second_read">Budget-Blocked 2nd Read</option>
              <option value="identity_conflict">Identity Conflict</option>
              <option value="missing_page">Missing Page</option>
              <option value="choice_ambiguity">OR Choice Remap</option>
            </select>
          </div>
        </section>

        {/* Student Rows */}
        {pagedRows.length === 0 ? (
          <div className="bg-[#202023] border border-[#323238] rounded-xl p-8 text-center space-y-3">
            <CheckCircle2 className="w-8 h-8 text-[#E3CAA0] mx-auto" />
            <h2 className="text-sm font-semibold">
              {counts.needsReview === 0 && filter === 'needs_review' ? 'All review flags complete!' : 'No scripts match this filter'}
            </h2>
            <button
              type="button"
              onClick={() => setSearchParams({})}
              className="tap-target px-4 py-2 rounded-lg border border-[#323238] text-xs text-[#F6F3ED]"
            >
              Show All Scripts
            </button>
          </div>
        ) : (
          <div className="space-y-2.5">
            {pagedRows.map(({ script, openItems, nextLabel, nextRoute }) => (
              <div
                key={script.scriptId}
                className="bg-[#202023] border border-[#323238] rounded-xl p-4 flex flex-col md:flex-row md:items-center justify-between gap-3"
              >
                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-semibold text-[#E3CAA0]">{script.studentRef}</span>
                    <span className="text-sm font-semibold text-[#F6F3ED]">{script.displayName}</span>
                    {script.blocksRelease && <StatusChip tone="danger" label={script.bindingStatus.replace('_', ' ')} />}
                    {openItems.length > 0 && <StatusChip tone="warning" label={`${openItems.length} open item${openItems.length > 1 ? 's' : ''}`} />}
                    {script.scoreApprovalStatus === 'locked' && <StatusChip tone="success" label="Score Locked" />}
                    {script.feedback?.status === 'approved' && <StatusChip tone="gold" label="Feedback Approved" />}
                  </div>
                  <div className="text-xs text-[#A9A49A]">
                    {openItems.length > 0
                      ? openItems.map((o) => `${o.questionId || 'Intake'}: ${o.reason}`).join(' · ')
                      : `${script.filename} (${script.pageCount}/${script.expectedPages} pages)`}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2 shrink-0">
                  <button
                    type="button"
                    onClick={() => navigate(`/batches/${batch.batchId}/scripts/${script.scriptId}/summary`)}
                    className="tap-target px-3 py-2 rounded-lg border border-[#323238] text-xs text-[#F6F3ED] hover:border-[#E3CAA0] whitespace-nowrap"
                  >
                    Summary
                  </button>
                  <button
                    type="button"
                    onClick={() => navigate(nextRoute)}
                    className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-1.5 hover:brightness-95 whitespace-nowrap"
                  >
                    <span>{nextLabel}</span>
                    <ArrowRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}

        {/* Queue Pager */}
        {totalPages > 1 && (
          <div className="flex items-center justify-between bg-[#202023] border border-[#323238] rounded-xl px-4 py-2.5 text-xs">
            <span className="text-[#A9A49A]">
              Showing {(safePage - 1) * PAGE_SIZE + 1}–{Math.min(safePage * PAGE_SIZE, filteredRows.length)} of {filteredRows.length} scripts
            </span>
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                disabled={safePage <= 1}
                onClick={() => setFilterParam('page', String(safePage - 1))}
                className="tap-target px-2.5 py-1.5 rounded-lg border border-[#323238] disabled:opacity-40 inline-flex items-center"
              >
                <ChevronLeft className="w-4 h-4" /> Prev
              </button>
              <span className="px-2 font-mono">{safePage} / {totalPages}</span>
              <button
                type="button"
                disabled={safePage >= totalPages}
                onClick={() => setFilterParam('page', String(safePage + 1))}
                className="tap-target px-2.5 py-1.5 rounded-lg border border-[#323238] disabled:opacity-40 inline-flex items-center"
              >
                Next <ChevronRight className="w-4 h-4" />
              </button>
            </div>
          </div>
        )}
      </div>
    </TutorShell>
  )
}

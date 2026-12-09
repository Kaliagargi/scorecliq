import React, { useMemo, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ExternalLink, FileText, Receipt, Search } from 'lucide-react'
import { useScoreClick } from '../context/ScoreClickContext'
import { TutorShell } from '../components/Shell'
import { MarkValue, StatusChip } from '../components/SharedUI'

export const TutorReportsIndexScreen: React.FC = () => {
  const { receipts, batches, activeBatchId } = useScoreClick()
  const navigate = useNavigate()
  const [search, setSearch] = useState('')
  const [batchFilter, setBatchFilter] = useState('all')

  const issuedRows = useMemo(() => {
    const rows = receipts.flatMap((rec) =>
      rec.deliveries.map((del) => {
        const snap = rec.reportSnapshots[del.reportRevisionId]
        const newerExists = receipts.some((other) =>
          Object.values(other.reportSnapshots).some((s) => s.supersedesReportRevisionId === del.reportRevisionId),
        )
        return { receipt: rec, delivery: del, snapshot: snap, superseded: newerExists }
      }),
    )
    return rows.filter((r) => {
      if (batchFilter !== 'all' && r.receipt.batchId !== batchFilter) return false
      if (search.trim()) {
        const hay = `${r.delivery.recipientRef} ${r.delivery.studentDisplayName} ${r.delivery.reportRevisionId} ${r.snapshot?.examTitle ?? ''}`.toLowerCase()
        if (!hay.includes(search.trim().toLowerCase())) return false
      }
      return true
    })
  }, [receipts, batchFilter, search])

  return (
    <TutorShell>
      <div className="space-y-5">
        <div>
          <div className="text-xs text-[#E3CAA0] font-semibold">R · Tutor Report Index</div>
          <h1 className="text-xl font-semibold text-[#F6F3ED] mt-0.5">Issued Student Reports</h1>
          <p className="text-xs text-[#A9A49A] mt-0.5">
            Inspect immutable snapshots or jump to release receipts. Earlier revisions remain archived when amended.
          </p>
        </div>

        {/* Filters */}
        <div className="bg-[#202023] border border-[#323238] rounded-xl p-3.5 flex flex-col sm:flex-row gap-3">
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-[#A9A49A] absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="search"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search student, roll ref, or report revision..."
              className="w-full pl-9 pr-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-xs text-[#F6F3ED]"
            />
          </div>
          <select
            value={batchFilter}
            onChange={(e) => setBatchFilter(e.target.value)}
            className="px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-xs text-[#F6F3ED]"
          >
            <option value="all">All Batches</option>
            {batches.map((b) => (
              <option key={b.batchId} value={b.batchId}>
                {b.className} · {b.examTitle}
              </option>
            ))}
          </select>
        </div>

        {issuedRows.length === 0 ? (
          <div className="bg-[#202023] border border-[#323238] rounded-xl p-8 text-center space-y-3">
            <FileText className="w-8 h-8 text-[#E3CAA0] mx-auto" />
            <h2 className="text-sm font-semibold">No issued reports match</h2>
            {activeBatchId && (
              <button
                type="button"
                onClick={() => navigate(`/batches/${activeBatchId}/releases`)}
                className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold"
              >
                Open Release Readiness (08)
              </button>
            )}
          </div>
        ) : (
          <div className="space-y-2.5">
            {issuedRows.map(({ receipt, delivery, snapshot, superseded }) => (
              <div
                key={delivery.deliveryId}
                className="bg-[#202023] border border-[#323238] rounded-xl p-4 flex flex-col md:flex-row md:items-center justify-between gap-3"
              >
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-semibold text-[#E3CAA0]">{delivery.recipientRef}</span>
                    <span className="text-sm font-semibold text-[#F6F3ED]">{delivery.studentDisplayName}</span>
                    {snapshot && <MarkValue awarded={snapshot.totalHalfMarks} max={snapshot.maxHalfMarks} highlight />}
                    <StatusChip tone={delivery.status === 'confirmed' ? 'success' : 'warning'} label={delivery.status} />
                    {superseded && <StatusChip tone="neutral" label="Superseded" />}
                  </div>
                  <div className="text-xs text-[#A9A49A] font-mono">
                    {snapshot?.examTitle} · {delivery.reportRevisionId} · Released {new Date(receipt.releasedAt).toLocaleString()}
                  </div>
                </div>

                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() => navigate(`/batches/${receipt.batchId}/releases/${receipt.releaseId}`)}
                    className="tap-target px-3 py-2 rounded-lg border border-[#323238] text-xs text-[#F6F3ED] inline-flex items-center gap-1.5 hover:border-[#E3CAA0]"
                  >
                    <Receipt className="w-3.5 h-3.5" /> View Receipt (08)
                  </button>
                  <button
                    type="button"
                    onClick={() => navigate(`/releases/${receipt.releaseId}/reports/${delivery.reportRevisionId}`)}
                    className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-1.5"
                  >
                    <ExternalLink className="w-3.5 h-3.5" /> View Report (09)
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </TutorShell>
  )
}

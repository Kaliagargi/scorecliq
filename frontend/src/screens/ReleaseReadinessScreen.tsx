import React, { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { AlertTriangle, CheckCircle2, Eye, RefreshCw, Send, ShieldAlert } from 'lucide-react'
import { useScoreClick } from '../context/ScoreClickContext'
import { TutorShell } from '../components/Shell'
import { StatusChip } from '../components/SharedUI'

export const ReleaseReadinessScreen: React.FC = () => {
  const { batchId, releaseId } = useParams<{ batchId: string; releaseId?: string }>()
  const {
    batches,
    receipts,
    previewReleaseSelection,
    publishReleaseSelection,
    reconcileDelivery,
    amendReleasedReport,
  } = useScoreClick()
  const navigate = useNavigate()

  const batch = batches.find((b) => b.batchId === batchId) ?? batches[0]
  const preview = useMemo(() => previewReleaseSelection(batch.batchId, []), [previewReleaseSelection, batch.batchId])

  const [selectedRepIds, setSelectedRepIds] = useState<string[]>([])
  const [destination, setDestination] = useState<'sandbox' | 'email_stub' | 'portal_stub'>('sandbox')
  const [requestKey, setRequestKey] = useState<string>(() => `req_${Date.now().toString(36)}`)
  const [previewOpen, setPreviewOpen] = useState(false)
  const [previewCheck, setPreviewCheck] = useState<{ staleIds: string[]; eligibleCount: number } | null>(null)
  const [publishingState, setPublishingState] = useState<'idle' | 'checking' | 'error'>('idle')
  const [pubError, setPubError] = useState<string | null>(null)
  const [simTimeout, setSimTimeout] = useState(false)
  const [simUncertain, setSimUncertain] = useState(false)

  // Keep selectedRepIds synced to eligible list when first loaded or when eligible changes
  useEffect(() => {
    const validSet = new Set(preview.eligible.map((s) => s.latestReportRevisionId!))
    setSelectedRepIds((prev) => {
      const kept = prev.filter((id) => validSet.has(id))
      if (kept.length === 0 && prev.length === 0) return preview.eligible.map((s) => s.latestReportRevisionId!)
      return kept
    })
  }, [preview.eligible])

  // Whenever selection or destination changes, regenerate requestKey so changed selections need fresh preview/key
  const updateSelection = (nextIds: string[]) => {
    setSelectedRepIds(nextIds)
    setRequestKey(`req_${Date.now().toString(36)}_${nextIds.length}`)
    setPreviewCheck(null)
  }

  const activeReceipt = releaseId
    ? receipts.find((r) => r.releaseId === releaseId)
    : receipts.find((r) => r.batchId === batch.batchId)

  const readyCount = preview.eligible.length
  const heldCount = preview.held.length
  const releasedCount = preview.alreadyReleased.length
  const denom = readyCount + heldCount + releasedCount
  const ringPct = denom > 0 ? Math.round(((readyCount + releasedCount) / denom) * 100) : 0

  return (
    <TutorShell>
      <div className="space-y-6">
        {/* Readiness Summary with Gold Ring */}
        <section className="bg-[#202023] border border-[#323238] rounded-xl p-5 flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div className="flex items-center gap-4">
            <div className="relative w-16 h-16 shrink-0 flex items-center justify-center">
              <svg viewBox="0 0 36 36" className="w-16 h-16 -rotate-90">
                <circle cx="18" cy="18" r="15" fill="none" stroke="#323238" strokeWidth="3.5" />
                <circle
                  cx="18"
                  cy="18"
                  r="15"
                  fill="none"
                  stroke="#E3CAA0"
                  strokeWidth="3.5"
                  strokeDasharray={`${ringPct} 100`}
                  pathLength={100}
                />
              </svg>
              <span className="absolute text-xs font-mono font-bold text-[#E3CAA0]">
                {readyCount + releasedCount}/{denom}
              </span>
            </div>

            <div>
              <div className="text-xs text-[#E3CAA0] font-semibold">08 · Release Readiness &amp; Delivery</div>
              <h1 className="text-xl font-semibold text-[#F6F3ED] mt-0.5">
                {batch.examTitle} · {batch.className}
              </h1>
              <p className="text-xs text-[#A9A49A] mt-0.5">
                {readyCount} eligible · {heldCount} held · {releasedCount} already released · Next test {new Date(batch.nextTestAt).toLocaleString()}
              </p>
            </div>
          </div>

          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              disabled={selectedRepIds.length === 0}
              onClick={() => {
                const res = previewReleaseSelection(batch.batchId, selectedRepIds)
                setPreviewCheck({ staleIds: res.staleIds, eligibleCount: res.eligible.filter((e) => selectedRepIds.includes(e.latestReportRevisionId!)).length })
                setPreviewOpen(true)
              }}
              className="tap-target px-5 py-2.5 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-2 disabled:opacity-40"
            >
              <Eye className="w-4 h-4" />
              <span>Preview &amp; Publish ({selectedRepIds.length})</span>
            </button>
          </div>
        </section>

        {/* Held Reports Panel */}
        {preview.held.length > 0 && (
          <section className="bg-amber-500/10 border border-amber-500/40 rounded-xl p-4 space-y-3">
            <div className="flex items-center gap-2 text-sm font-semibold text-amber-200">
              <AlertTriangle className="w-4 h-4" /> Held Reports ({preview.held.length}) — Excluded from Publication
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 text-xs">
              {preview.held.map(({ script, reason, route }) => (
                <div key={script.scriptId} className="bg-[#202023] border border-[#323238] rounded-lg p-3 flex items-center justify-between gap-2">
                  <div>
                    <div className="font-semibold text-[#F6F3ED]">
                      {script.studentRef} · {script.displayName}
                    </div>
                    <div className="text-[#A9A49A] mt-0.5">{reason}</div>
                  </div>
                  <button
                    type="button"
                    onClick={() => navigate(route)}
                    className="px-3 py-1.5 rounded bg-[#E3CAA0] text-[#101011] font-semibold shrink-0"
                  >
                    Resolve
                  </button>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Release Receipt & Post-Release Correction */}
        {activeReceipt && (
          <section className="bg-[#202023] border border-emerald-500/40 rounded-xl p-5 space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <CheckCircle2 className="w-5 h-5 text-emerald-400" />
                <div>
                  <h2 className="text-sm font-semibold text-[#F6F3ED]">Release Receipt · {activeReceipt.releaseId}</h2>
                  <p className="text-xs text-[#A9A49A] font-mono">
                    Request Key: {activeReceipt.requestKey} · Destination: {activeReceipt.destination} · By: {activeReceipt.releasedBy}
                  </p>
                </div>
              </div>
              <StatusChip tone="success" label={`${activeReceipt.deliveries.length} delivered`} />
            </div>

            <div className="divide-y divide-[#323238] text-xs max-h-[260px] overflow-y-auto">
              {activeReceipt.deliveries.map((d) => (
                <div key={d.deliveryId} className="py-2.5 flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <span className="font-mono text-[#E3CAA0]">{d.recipientRef}</span> ·{' '}
                    <span className="font-medium text-[#F6F3ED]">{d.studentDisplayName}</span> ·{' '}
                    <span className="font-mono text-[#A9A49A]">{d.reportRevisionId}</span>
                    {d.detail && <div className="text-amber-300 mt-0.5">{d.detail}</div>}
                  </div>
                  <div className="flex items-center gap-2">
                    <StatusChip
                      tone={d.status === 'confirmed' ? 'success' : d.status === 'uncertain' ? 'warning' : 'danger'}
                      label={d.status}
                    />
                    {d.status === 'uncertain' && (
                      <button
                        type="button"
                        onClick={() => reconcileDelivery(activeReceipt.releaseId, d.deliveryId)}
                        className="px-2.5 py-1 rounded bg-amber-400 text-[#101011] font-semibold inline-flex items-center gap-1"
                      >
                        <RefreshCw className="w-3 h-3" /> Reconcile
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => navigate(`/releases/${activeReceipt.releaseId}/reports/${d.reportRevisionId}`)}
                      className="px-2.5 py-1 rounded border border-[#323238] text-[#E3CAA0] hover:border-[#E3CAA0]"
                    >
                      View Report (09)
                    </button>
                    <button
                      type="button"
                      onClick={async () => {
                        const res = await amendReleasedReport(activeReceipt.releaseId, d.reportRevisionId, 'score')
                        if (res) navigate(`/batches/${res.batchId}/scripts/${res.scriptId}/summary`)
                      }}
                      className="px-2.5 py-1 rounded border border-[#323238] text-[#A9A49A] hover:text-[#F6F3ED]"
                    >
                      Amend Score
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Report Selection Table */}
        <section className="bg-[#202023] border border-[#323238] rounded-xl p-5 space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold">Eligible Reports ({readyCount})</h2>
            <div className="flex gap-2 text-xs">
              <button
                type="button"
                onClick={() => updateSelection(preview.eligible.map((s) => s.latestReportRevisionId!))}
                className="text-[#E3CAA0] hover:underline"
              >
                Select All ({readyCount})
              </button>
              <button type="button" onClick={() => updateSelection([])} className="text-[#A9A49A] hover:underline">
                Clear
              </button>
            </div>
          </div>

          {readyCount === 0 ? (
            <div className="text-xs text-[#A9A49A] py-4">No unreleased eligible reports remaining in this selection.</div>
          ) : (
            <div className="overflow-x-auto max-h-[340px] overflow-y-auto">
              <table className="w-full text-left text-xs border-collapse">
                <thead className="sticky top-0 bg-[#202023]">
                  <tr className="border-b border-[#323238] text-[#A9A49A]">
                    <th className="py-2 pr-3">Select</th>
                    <th className="py-2 pr-3">Student</th>
                    <th className="py-2 pr-3">Score Revision</th>
                    <th className="py-2 pr-3">Feedback Revision</th>
                    <th className="py-2 text-right">Preview</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#323238]/60">
                  {preview.eligible.map((s) => {
                    const repId = s.latestReportRevisionId!
                    const checked = selectedRepIds.includes(repId)
                    return (
                      <tr key={s.scriptId} className="hover:bg-[#27272b]">
                        <td className="py-2 pr-3">
                          <input
                            type="checkbox"
                            aria-label={`Select ${s.studentRef}`}
                            checked={checked}
                            onChange={(e) => {
                              if (e.target.checked) updateSelection([...selectedRepIds, repId])
                              else updateSelection(selectedRepIds.filter((id) => id !== repId))
                            }}
                            className="w-4 h-4 accent-[#E3CAA0]"
                          />
                        </td>
                        <td className="py-2 pr-3 font-medium text-[#F6F3ED]">
                          <span className="font-mono text-[#E3CAA0]">{s.studentRef}</span> · {s.displayName}
                        </td>
                        <td className="py-2 pr-3 font-mono text-[#A9A49A]">{s.scoreRevision}</td>
                        <td className="py-2 pr-3 font-mono text-[#A9A49A]">{s.feedback?.feedbackRevisionId}</td>
                        <td className="py-2 text-right">
                          <button
                            type="button"
                            onClick={() => navigate(`/batches/${batch.batchId}/scripts/${s.scriptId}/feedback`)}
                            className="text-[#E3CAA0] hover:underline"
                          >
                            Preview (07)
                          </button>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </section>
      </div>

      {/* Confirmation Dialog with Idempotent Request Key & Timeout Reconciliation */}
      {previewOpen && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="bg-[#202023] border border-[#E3CAA0]/50 rounded-xl max-w-lg w-full p-5 space-y-4 text-xs">
            <h2 className="text-base font-semibold text-[#F6F3ED]">Confirm Release Publication</h2>

            <div className="bg-[#101011] border border-[#323238] rounded-lg p-3 space-y-1.5">
              <div>Selected eligible reports: <strong className="text-[#E3CAA0]">{previewCheck?.eligibleCount ?? 0}</strong></div>
              <div>Held reports excluded: <strong>{heldCount}</strong></div>
              <div className="font-mono text-[#A9A49A]">Request Key: {requestKey}</div>
            </div>

            {previewCheck && previewCheck.staleIds.length > 0 && (
              <div className="p-3 rounded-lg bg-rose-500/10 border border-rose-500/40 text-rose-200 flex items-start gap-2">
                <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5" />
                <div>
                  Stale revisions detected ({previewCheck.staleIds.join(', ')}). Remove them and re-preview before publishing.
                </div>
              </div>
            )}

            <label className="block space-y-1">
              <span className="text-[#A9A49A]">Delivery Destination</span>
              <select
                value={destination}
                onChange={(e) => {
                  setDestination(e.target.value as typeof destination)
                  setRequestKey(`req_${Date.now().toString(36)}_${e.target.value}`)
                }}
                className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED]"
              >
                <option value="sandbox">Sandbox (JSON + Student PDF Artifact)</option>
                <option value="email_stub">Email Stub</option>
                <option value="portal_stub">Student Portal Stub</option>
              </select>
            </label>

            <div className="flex flex-wrap gap-4 pt-1 text-[#A9A49A]">
              <label className="inline-flex items-center gap-1.5">
                <input type="checkbox" checked={simTimeout} onChange={(e) => setSimTimeout(e.target.checked)} className="accent-[#E3CAA0]" />
                <span>Simulate timeout &amp; lookup</span>
              </label>
              <label className="inline-flex items-center gap-1.5">
                <input type="checkbox" checked={simUncertain} onChange={(e) => setSimUncertain(e.target.checked)} className="accent-[#E3CAA0]" />
                <span>Simulate uncertain delivery</span>
              </label>
            </div>

            {publishingState === 'checking' && (
              <div className="p-2.5 rounded bg-amber-500/10 border border-amber-500/40 text-amber-200">
                Checking publication by request key ({requestKey})...
              </div>
            )}
            {pubError && (
              <div className="p-2.5 rounded bg-rose-500/10 border border-rose-500/40 text-rose-200">{pubError}</div>
            )}

            <div className="flex justify-end gap-2 pt-2">
              <button type="button" onClick={() => setPreviewOpen(false)} className="tap-target px-4 py-2 text-[#A9A49A]">
                Cancel
              </button>
              <button
                type="button"
                disabled={publishingState === 'checking' || (previewCheck?.staleIds.length ?? 0) > 0}
                onClick={async () => {
                  setPubError(null)
                  setPublishingState('checking')
                  const res = await publishReleaseSelection({
                    batchId: batch.batchId,
                    reportRevisionIds: selectedRepIds,
                    destination,
                    requestKey,
                    simulateTimeout: simTimeout,
                    simulateUncertainDelivery: simUncertain,
                  })
                  if (res.status === 'rejected') {
                    setPublishingState('error')
                    setPubError(res.error ?? 'Publish rejected')
                    return
                  }
                  setPublishingState('idle')
                  setPreviewOpen(false)
                  if (res.receipt) {
                    navigate(`/batches/${batch.batchId}/releases/${res.receipt.releaseId}`)
                  }
                }}
                className="tap-target px-5 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] font-semibold inline-flex items-center gap-1.5 disabled:opacity-40"
              >
                <Send className="w-3.5 h-3.5" /> Confirm Publish
              </button>
            </div>
          </div>
        </div>
      )}
    </TutorShell>
  )
}

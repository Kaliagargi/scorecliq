import React, { useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { AlertOctagon, ArrowRight, CheckCircle2, FileWarning, RefreshCw, Upload } from 'lucide-react'
import { useScoreClick } from '../context/ScoreClickContext'
import { TutorShell } from '../components/Shell'
import { StatusChip } from '../components/SharedUI'

export const ScriptIntakeScreen: React.FC = () => {
  const { examId, batchId } = useParams<{ examId?: string; batchId?: string }>()
  const {
    exams,
    batches,
    scripts,
    dataMode,
    createBatchForExam,
    uploadLiveScriptPdf,
    uploadOrRetryScript,
    resolveIdentityConflict,
    rescanMissingPage,
    setActiveBatchId,
  } = useScoreClick()
  const navigate = useNavigate()

  const activeBatch = batches.find((b) => b.batchId === batchId)
  const targetExam = exams.find((e) => e.examId === (activeBatch?.examId ?? examId))

  const [className, setClassName] = useState(activeBatch?.className ?? 'Class 10-A')
  const [nextTestAt, setNextTestAt] = useState<string | null>(null)
  const [uploadRoll, setUploadRoll] = useState('STU-161')
  const [uploadName, setUploadName] = useState('Raghav Menon')
  const [uploadFile, setUploadFile] = useState('STU-161_Raghav.pdf')
  const [uploadSha, setUploadSha] = useState('sha256_raghav_161')
  const [uploadPages, setUploadPages] = useState(4)
  const [livePdfFile, setLivePdfFile] = useState<File | null>(null)
  const [uploadingLive, setUploadingLive] = useState(false)
  const [uploadNotice, setUploadNotice] = useState<string | null>(null)

  const batchScripts = useMemo(
    () => (activeBatch ? scripts.filter((s) => s.batchId === activeBatch.batchId) : []),
    [scripts, activeBatch],
  )

  const conflictGroups = useMemo(() => {
    const groups: Record<string, typeof batchScripts> = {}
    for (const s of batchScripts) {
      if (s.bindingStatus === 'held_identity_conflict' && s.conflictGroupId) {
        groups[s.conflictGroupId] = groups[s.conflictGroupId] ?? []
        groups[s.conflictGroupId].push(s)
      }
    }
    return groups
  }, [batchScripts])

  const missingPageScripts = batchScripts.filter((s) => s.bindingStatus === 'missing_pages')
  const budgetBlockedScripts = batchScripts.filter((s) => Object.values(s.questions).some((q) => q.budgetBlockedSecondRead))

  if (!targetExam) {
    return (
      <TutorShell>
        <p role="status">Exam details are unavailable for this intake page.</p>
        <button type="button" onClick={() => navigate('/batches')}>Back to Batches</button>
      </TutorShell>
    )
  }

  const rubricRequired = dataMode === 'live' && targetExam.rubricStatus !== 'approved'

  return (
    <TutorShell>
      <div className="space-y-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <div className="text-xs text-[#E3CAA0] font-semibold">03 · Script Intake &amp; Processing</div>
            <h1 className="text-xl font-semibold text-[#F6F3ED] mt-0.5">
              {activeBatch ? `${activeBatch.examTitle} · ${activeBatch.className}` : `New Batch for ${targetExam.title}`}
            </h1>
          </div>
          {activeBatch && (
            <button
              type="button"
              onClick={() => {
                setActiveBatchId(activeBatch.batchId)
                navigate(`/batches/${activeBatch.batchId}/queue`)
              }}
              className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-1.5"
            >
              <span>Open Batch Review Queue (04)</span>
              <ArrowRight className="w-4 h-4" />
            </button>
          )}
        </div>

        {/* Before batch creation: manifest form */}
        {!activeBatch ? (
          <div className="bg-[#202023] border border-[#323238] rounded-xl p-5 space-y-4">
            <h2 className="text-sm font-semibold">Create Batch Manifest</h2>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 text-xs">
              <label className="space-y-1">
                <span className="text-[#A9A49A]">Class / Section</span>
                <input
                  value={className}
                  onChange={(e) => setClassName(e.target.value)}
                  className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED]"
                />
              </label>
              <label className="space-y-1">
                <span className="text-[#A9A49A]">Next Test At</span>
                <input
                  value={nextTestAt ?? targetExam.nextTestAt}
                  onChange={(e) => setNextTestAt(e.target.value)}
                  className="w-full px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#F6F3ED] font-mono"
                />
              </label>
              <div className="space-y-1">
                <span className="text-[#A9A49A]">Pinned Rubric Revision</span>
                <div className="px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] text-[#E3CAA0] font-mono">
                  {targetExam.rubricRevisionId ?? 'Approve rubric first'}
                </div>
              </div>
            </div>
            <button
              type="button"
              disabled={!targetExam.rubricRevisionId}
              onClick={async () => {
                const created = await createBatchForExam(targetExam.examId, className, nextTestAt ?? targetExam.nextTestAt)
                navigate(`/batches/${created.batchId}/intake`, { replace: true })
              }}
              className="tap-target px-5 py-2.5 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold disabled:opacity-40"
            >
              Create Batch &amp; Canonicalize URL
            </button>
          </div>
        ) : (
          <>
            {/* Linked Identity Conflict & Missing Page Repair Panels */}
            {Object.entries(conflictGroups).map(([gid, pair]) => (
              <section key={gid} className="bg-rose-500/10 border border-rose-500/40 rounded-xl p-4 space-y-3">
                <div className="flex items-start gap-2.5">
                  <AlertOctagon className="w-5 h-5 text-rose-400 shrink-0 mt-0.5" />
                  <div>
                    <h2 className="text-sm font-semibold text-[#F6F3ED]">
                      Linked Identity Conflict ({gid}) · Same PDF Uploaded for {pair.length} Students
                    </h2>
                    <p className="text-xs text-[#A9A49A] mt-0.5">
                      Both bindings are held from approval and release until rightful ownership is confirmed and replacement PDF is revalidated.
                    </p>
                  </div>
                </div>
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                  {pair.map((p) => (
                    <div key={p.scriptId} className="bg-[#202023] border border-[#323238] rounded-lg p-3 space-y-1.5">
                      <div className="flex items-center justify-between">
                        <span className="font-semibold text-[#F6F3ED]">{p.studentRef} · {p.displayName}</span>
                        <StatusChip tone="danger" label="Held Conflict" />
                      </div>
                      <div className="text-[#A9A49A] font-mono">File: {p.filename} ({p.sha256})</div>
                      <div className="text-[#E3CAA0]">Cover note: {p.coverObservedName}</div>
                      <button
                        type="button"
                        onClick={() =>
                          resolveIdentityConflict(gid, p.scriptId, `sha256_replacement_${Date.now().toString(36)}`, `replacement_corrected.pdf`)
                        }
                        className="mt-2 tap-target px-3 py-1.5 rounded-lg bg-[#E3CAA0] text-[#101011] font-semibold"
                      >
                        Confirm {p.studentRef} Owns Original &amp; Upload Replacement for Other
                      </button>
                    </div>
                  ))}
                </div>
              </section>
            ))}

            {missingPageScripts.map((s) => (
              <section key={s.scriptId} className="bg-amber-500/10 border border-amber-500/40 rounded-xl p-4 flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-start gap-2.5">
                  <FileWarning className="w-5 h-5 text-amber-300 shrink-0 mt-0.5" />
                  <div className="text-xs">
                    <div className="text-sm font-semibold text-[#F6F3ED]">
                      Missing Pages · {s.studentRef} ({s.displayName})
                    </div>
                    <p className="text-[#A9A49A] mt-0.5">
                      Received {s.pageCount} of {s.expectedPages} expected pages ({s.filename}). Approval &amp; release held; all other scripts stay reviewable.
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => rescanMissingPage(s.scriptId, s.expectedPages)}
                  className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-1.5"
                >
                  <RefreshCw className="w-3.5 h-3.5" />
                  <span>Upload Page {s.expectedPages} &amp; Recompute</span>
                </button>
              </section>
            ))}

            {/* Processing Panel + Budget-blocked Second Read Notice */}
            <section className="bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-semibold">Processing Panel &amp; Budget Checkpoints</h2>
                <span className="text-xs text-[#A9A49A]">Last checkpoint: {new Date(activeBatch.lastCheckpoint).toLocaleTimeString()}</span>
              </div>
              {budgetBlockedScripts.length > 0 && (
                <div className="p-3 rounded-lg bg-[#101011] border border-amber-500/40 flex flex-wrap items-center justify-between gap-3 text-xs">
                  <span>
                    <strong className="text-amber-300">Second-read budget reached:</strong>{' '}
                    {budgetBlockedScripts.map((b) => `${b.studentRef} ("Q9 diagram label needs tutor review")`).join(', ')}. Completed marks preserved.
                  </span>
                  <button
                    type="button"
                    onClick={() => navigate(`/batches/${activeBatch.batchId}/scripts/${budgetBlockedScripts[0].scriptId}/questions/Q9`)}
                    className="px-3 py-1.5 rounded bg-[#E3CAA0] text-[#101011] font-semibold"
                  >
                    Inspect Q9 Crop in 05
                  </button>
                </div>
              )}
            </section>

            {/* Upload / Retry Simulator + Live PDF Uploader */}
            <section className="bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-3">
              <h2 className="text-sm font-semibold">
                {dataMode === 'live' ? 'Upload Student Script PDF (Runs Stages 05–08 on PostgreSQL)' : 'Upload or Retry Student PDF'}
              </h2>
              {dataMode === 'live' ? (
                rubricRequired ? (
                  <div role="status" className="space-y-2 text-sm">
                    <p>{targetExam.rubricDraftError ?? 'Approve the exam rubric before uploading scripts.'}</p>
                    <button
                      type="button"
                      className="text-[#E3CAA0] underline"
                      onClick={() => navigate(`/exams/${targetExam.examId}/setup`)}
                    >
                      Open Exam Setup
                    </button>
                  </div>
                ) : <div className="grid grid-cols-1 sm:grid-cols-4 gap-2.5 text-xs items-center">
                  <input
                    value={uploadRoll}
                    onChange={(e) => setUploadRoll(e.target.value)}
                    placeholder="Roll ref (e.g. STU-104)"
                    className="px-3 py-2 rounded-lg bg-[#101011] border border-[#323238]"
                  />
                  <input
                    type="number"
                    min={1}
                    value={uploadPages}
                    onChange={(e) => setUploadPages(Number(e.target.value))}
                    placeholder="Expected pages"
                    className="px-3 py-2 rounded-lg bg-[#101011] border border-[#323238]"
                  />
                  <input
                    type="file"
                    accept=".pdf"
                    onChange={(e) => setLivePdfFile(e.target.files?.[0] ?? null)}
                    className="text-xs text-[#A9A49A]"
                  />
                  <button
                    type="button"
                    disabled={uploadingLive || !livePdfFile}
                    onClick={async () => {
                      if (!livePdfFile) return
                      setUploadingLive(true)
                      try {
                        const sid = await uploadLiveScriptPdf(activeBatch.batchId, {
                          studentRef: uploadRoll,
                          expectedPages: uploadPages,
                          file: livePdfFile,
                        })
                        setUploadNotice(`Processed ${sid} cleanly through Stages 05–08`)
                      } catch (err) {
                        setUploadNotice(err instanceof Error ? err.message : 'Upload failed')
                      } finally {
                        setUploadingLive(false)
                      }
                    }}
                    className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] font-semibold inline-flex items-center justify-center gap-1.5 disabled:opacity-40"
                  >
                    <Upload className="w-3.5 h-3.5" /> {uploadingLive ? 'Processing...' : 'Upload & Process PDF'}
                  </button>
                </div>
              ) : (
                <div className="grid grid-cols-1 sm:grid-cols-5 gap-2.5 text-xs">
                  <input
                    value={uploadRoll}
                    onChange={(e) => setUploadRoll(e.target.value)}
                    placeholder="Roll ref"
                    className="px-3 py-2 rounded-lg bg-[#101011] border border-[#323238]"
                  />
                  <input
                    value={uploadName}
                    onChange={(e) => setUploadName(e.target.value)}
                    placeholder="Student Name"
                    className="px-3 py-2 rounded-lg bg-[#101011] border border-[#323238]"
                  />
                  <input
                    value={uploadFile}
                    onChange={(e) => setUploadFile(e.target.value)}
                    placeholder="Filename"
                    className="px-3 py-2 rounded-lg bg-[#101011] border border-[#323238]"
                  />
                  <input
                    value={uploadSha}
                    onChange={(e) => setUploadSha(e.target.value)}
                    placeholder="PDF Hash (test duplicate)"
                    className="px-3 py-2 rounded-lg bg-[#101011] border border-[#323238] font-mono"
                  />
                  <div className="flex gap-2">
                    <input
                      type="number"
                      min={1}
                      value={uploadPages}
                      onChange={(e) => setUploadPages(Number(e.target.value))}
                      className="w-16 px-2 py-2 rounded-lg bg-[#101011] border border-[#323238]"
                    />
                    <button
                      type="button"
                      onClick={() => {
                        const res = uploadOrRetryScript(activeBatch.batchId, uploadRoll, uploadName, uploadFile, uploadSha, uploadPages, 4)
                        setUploadNotice(`Upload result for ${uploadRoll}: ${res.status}`)
                      }}
                      className="flex-1 tap-target px-3 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] font-semibold inline-flex items-center justify-center gap-1"
                    >
                      <Upload className="w-3.5 h-3.5" /> Upload
                    </button>
                  </div>
                </div>
              )}
              {uploadNotice && (
                <div className="text-xs text-[#E3CAA0] inline-flex items-center gap-1.5">
                  <CheckCircle2 className="w-3.5 h-3.5" /> {uploadNotice}
                </div>
              )}
            </section>

            {/* Uploaded Scripts Table (sample first 10 visible + holds prioritized) */}
            <section className="bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-3">
              <h2 className="text-sm font-semibold">Batch Script Bindings ({batchScripts.length} scripts)</h2>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs border-collapse">
                  <thead>
                    <tr className="border-b border-[#323238] text-[#A9A49A]">
                      <th className="py-2 pr-3">Roll Ref</th>
                      <th className="py-2 pr-3">Filename</th>
                      <th className="py-2 pr-3">Pages</th>
                      <th className="py-2 pr-3">Binding</th>
                      <th className="py-2 text-right">Action</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#323238]/60">
                    {batchScripts.slice(0, 12).map((s) => (
                      <tr key={s.scriptId} className="hover:bg-[#27272b]">
                        <td className="py-2 pr-3 font-medium text-[#F6F3ED]">{s.studentRef} · {s.displayName}</td>
                        <td className="py-2 pr-3 font-mono text-[#A9A49A]">{s.filename}</td>
                        <td className="py-2 pr-3">{s.pageCount} / {s.expectedPages}</td>
                        <td className="py-2 pr-3">
                          <StatusChip
                            tone={s.bindingStatus === 'valid' ? 'success' : 'danger'}
                            label={s.bindingStatus.replace('_', ' ')}
                          />
                        </td>
                        <td className="py-2 text-right">
                          <button
                            type="button"
                            onClick={() => navigate(`/batches/${activeBatch.batchId}/scripts/${s.scriptId}/summary`)}
                            className="text-[#E3CAA0] hover:underline"
                          >
                            Summary
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        )}
      </div>
    </TutorShell>
  )
}

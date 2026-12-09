import React, { useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, Clock, Lock, ShieldAlert, ZoomIn, ZoomOut, Maximize2 } from 'lucide-react'
import { formatHalfMarks, NormalizedBox, ScriptRecord } from '../types/scoreclick'
import { ConflictErrorPayload, useScoreClick } from '../context/ScoreClickContext'
import { fetchBlobObjectUrl } from '../api/liveClient'

export const MarkValue: React.FC<{ awarded: number | null; max: number; highlight?: boolean }> = ({
  awarded,
  max,
  highlight = false,
}) => (
  <span className={`font-mono tabular-nums font-semibold ${highlight ? 'text-[#E3CAA0]' : 'text-[#F6F3ED]'}`}>
    {formatHalfMarks(awarded)} / {formatHalfMarks(max)} marks
  </span>
)

export const StatusChip: React.FC<{
  tone: 'gold' | 'success' | 'warning' | 'danger' | 'neutral'
  label: string
}> = ({ tone, label }) => {
  const styles = {
    gold: 'bg-[#E3CAA0]/15 text-[#E3CAA0] border-[#E3CAA0]/40',
    success: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/40',
    warning: 'bg-amber-500/15 text-amber-300 border-amber-500/40',
    danger: 'bg-rose-500/15 text-rose-300 border-rose-500/40',
    neutral: 'bg-[#2a2a30] text-[#A9A49A] border-[#3a3a42]',
  }[tone]

  const Icon =
    tone === 'success'
      ? CheckCircle2
      : tone === 'danger'
        ? ShieldAlert
        : tone === 'warning'
          ? AlertTriangle
          : tone === 'gold'
            ? Lock
            : Clock

  return (
    <span className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-medium border ${styles}`}>
      <Icon className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      <span>{label}</span>
    </span>
  )
}

export const DraftGuardNotice: React.FC<{ dirty: boolean; message?: string }> = ({
  dirty,
  message = 'Unsaved edits kept in memory — save before navigating away.',
}) => {
  useEffect(() => {
    if (!dirty) return
    const handler = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', handler)
    return () => window.removeEventListener('beforeunload', handler)
  }, [dirty])

  if (!dirty) return null
  return (
    <div role="status" className="px-3 py-2 rounded-lg border border-amber-500/40 bg-amber-500/10 text-amber-200 text-xs flex items-center gap-2">
      <AlertTriangle className="w-4 h-4 shrink-0" />
      <span>{message}</span>
    </div>
  )
}

export const ConflictPanel: React.FC<{
  conflict: ConflictErrorPayload | null
  onReconcileAndReload: () => void
  onCancel: () => void
}> = ({ conflict, onReconcileAndReload, onCancel }) => {
  if (!conflict) return null
  return (
    <div role="alertdialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
      <div className="bg-[#202023] border border-rose-500/50 rounded-xl max-w-lg w-full p-5 space-y-4">
        <div className="flex items-start gap-3">
          <ShieldAlert className="w-6 h-6 text-rose-400 shrink-0 mt-0.5" />
          <div>
            <h3 className="text-base font-semibold text-[#F6F3ED]">409 Conflict · Stale Review Revision</h3>
            <p className="text-xs text-[#A9A49A] mt-1">
              Another tutor saved this review item while you were editing. Your local draft marks are preserved — load the server revision (v{conflict.serverVersion}) and resubmit.
            </p>
          </div>
        </div>
        <div className="bg-[#101011] border border-[#323238] rounded-lg p-3 text-xs space-y-1">
          <div className="text-[#A9A49A]">Server note:</div>
          <div className="text-[#F6F3ED]">{conflict.serverReason}</div>
        </div>
        <div className="flex flex-wrap justify-end gap-2">
          <button
            type="button"
            onClick={onCancel}
            className="tap-target px-4 py-2 rounded-lg border border-[#323238] text-xs font-medium text-[#F6F3ED] hover:bg-[#2a2a30]"
          >
            Keep Local Draft &amp; Cancel
          </button>
          <button
            type="button"
            onClick={onReconcileAndReload}
            className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold hover:brightness-95"
          >
            Load v{conflict.serverVersion} &amp; Reconcile
          </button>
        </div>
      </div>
    </div>
  )
}

export const DocumentViewer: React.FC<{
  script: ScriptRecord
  pageNumbers: number[]
  regions: NormalizedBox[]
  title?: string
}> = ({ script, pageNumbers, regions, title = 'Scanned Answer Sheet' }) => {
  const { actor } = useScoreClick()
  const [selectedPage, setSelectedPage] = useState<number>(pageNumbers[0] ?? 1)
  const [zoom, setZoom] = useState<number>(1)
  const [fullPageMode, setFullPageMode] = useState<boolean>(false)
  const [blobImgSrc, setBlobImgSrc] = useState<string | null>(null)

  useEffect(() => {
    setSelectedPage(pageNumbers[0] ?? 1)
  }, [script.scriptId, pageNumbers])

  const preview = script.pagePreviews[selectedPage]
  const pageRegions = regions.filter((r) => r.pageNumber === selectedPage)

  useEffect(() => {
    let active = true
    let createdUrl: string | null = null
    setBlobImgSrc(null)
    if (preview?.imageUrl && actor) {
      fetchBlobObjectUrl(preview.imageUrl, actor)
        .then((u) => {
          if (active) {
            createdUrl = u
            setBlobImgSrc(u)
          } else {
            URL.revokeObjectURL(u)
          }
        })
        .catch(() => {})
    }
    return () => {
      active = false
      if (createdUrl) URL.revokeObjectURL(createdUrl)
    }
  }, [preview?.imageUrl, actor])

  return (
    <div className="bg-[#202023] border border-[#323238] rounded-xl overflow-hidden flex flex-col">
      <div className="px-3.5 py-2.5 border-b border-[#323238] flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="text-xs font-semibold text-[#F6F3ED]">{title}</span>
          <span className="text-xs text-[#A9A49A]">· Page {selectedPage} of {script.pageCount}</span>
          {pageNumbers.length > 1 && (
            <div className="flex items-center gap-1">
              {pageNumbers.map((p) => (
                <button
                  key={p}
                  type="button"
                  onClick={() => setSelectedPage(p)}
                  className={`px-2 py-1 rounded text-xs font-medium ${selectedPage === p ? 'bg-[#E3CAA0] text-[#101011]' : 'bg-[#101011] text-[#A9A49A] hover:text-[#F6F3ED]'}`}
                >
                  p.{p}
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            aria-label="Zoom out"
            onClick={() => setZoom((z) => Math.max(0.75, +(z - 0.25).toFixed(2)))}
            className="p-2 rounded-lg border border-[#323238] text-[#F6F3ED] hover:bg-[#2a2a30]"
          >
            <ZoomOut className="w-4 h-4" />
          </button>
          <span className="text-xs font-mono text-[#A9A49A] w-12 text-center">{Math.round(zoom * 100)}%</span>
          <button
            type="button"
            aria-label="Zoom in"
            onClick={() => setZoom((z) => Math.min(2, +(z + 0.25).toFixed(2)))}
            className="p-2 rounded-lg border border-[#323238] text-[#F6F3ED] hover:bg-[#2a2a30]"
          >
            <ZoomIn className="w-4 h-4" />
          </button>
          <button
            type="button"
            onClick={() => setFullPageMode((v) => !v)}
            className={`px-2.5 py-1.5 rounded-lg border text-xs font-medium inline-flex items-center gap-1.5 ${fullPageMode ? 'bg-[#E3CAA0] text-[#101011] border-[#E3CAA0]' : 'border-[#323238] text-[#F6F3ED] hover:bg-[#2a2a30]'}`}
          >
            <Maximize2 className="w-3.5 h-3.5" />
            <span>{fullPageMode ? 'Crop View' : 'Full Page'}</span>
          </button>
        </div>
      </div>

      {/* Rendered page canvas with normalized overlay boxes */}
      <div className="p-4 overflow-auto bg-[#101011] max-h-[540px]">
        {!preview ? (
          <div className="py-16 text-center text-xs text-rose-300 border border-dashed border-rose-500/40 rounded-lg">
            Page {selectedPage} missing from scan upload ({script.filename}).
          </div>
        ) : (
          <div
            style={{ transform: `scale(${zoom})`, transformOrigin: 'top left' }}
            className="relative mx-auto w-full max-w-[580px] aspect-[1/1.38] rounded-lg border border-[#3a3a42] bg-[#FAF6EE] text-[#1D1B18] shadow-inner overflow-hidden select-none"
          >
            {/* Ruled answer-sheet lines */}
            <div className="absolute inset-0 opacity-20 pointer-events-none" style={{ backgroundImage: 'repeating-linear-gradient(transparent, transparent 27px, #607D8B 28px)' }} />
            <div className="absolute top-0 bottom-0 left-12 w-px bg-rose-400/50 pointer-events-none" />

            {/* Real rendered PNG scan from backend when available; interactive sheet mock otherwise */}
            {blobImgSrc ? (
              <img src={blobImgSrc} alt={`${script.filename} page ${selectedPage}`} className="relative z-10 w-full h-full object-contain bg-white" />
            ) : (
              <>
                <div className="relative z-10 p-6 pl-16 space-y-4 font-serif">
                  <div className="flex items-center justify-between text-[11px] text-slate-500 border-b border-slate-300 pb-1">
                    <span>{script.filename}</span>
                    <span>Page {selectedPage} {fullPageMode ? '· Full Sheet (margin visible)' : '· Focused View'}</span>
                  </div>

                  {preview.handwritingLines.map((line, i) => (
                    <p key={i} className="text-sm leading-7 text-slate-900 tracking-wide">
                      {fullPageMode ? line : line.replace('[V sits right on margin edge]', '')}
                    </p>
                  ))}

                  {preview.diagramHint && (
                    <div className="mt-4 p-3 border border-slate-400 rounded-md bg-white/70">
                      <div className="text-[11px] font-sans font-semibold text-slate-600 mb-2">Student Diagram: {preview.diagramHint}</div>
                      <svg viewBox="0 0 280 95" className="w-full h-24 stroke-slate-800 fill-none" strokeWidth="1.8">
                        <line x1="15" y1="48" x2="265" y2="48" strokeDasharray="4,3" stroke="#64748b" />
                        <path d="M120 12 Q105 48 120 84" />
                        <path d="M128 12 Q113 48 128 84" />
                        <line x1="30" y1="30" x2="120" y2="30" stroke="#0f172a" />
                        <line x1="120" y1="30" x2="235" y2="58" stroke="#be123c" />
                        <circle cx="205" cy="48" r="24" stroke="#334155" />
                      </svg>
                    </div>
                  )}
                </div>
              </>
            )}

            {/* Normalized overlay regions [left, top, right, bottom] */}
            {pageRegions.map((box) => {
              const [l, t, r, b] = box.bbox
              return (
                <div
                  key={box.id}
                  style={{
                    left: `${l * 100}%`,
                    top: `${t * 100}%`,
                    width: `${(r - l) * 100}%`,
                    height: `${(b - t) * 100}%`,
                  }}
                  className="absolute z-20 border-2 border-amber-500/80 bg-amber-400/10 rounded pointer-events-none"
                >
                  <span className="absolute -top-4 left-0 inline-block px-1.5 py-0.5 text-[10px] font-sans font-semibold bg-amber-500 text-slate-950 rounded-t whitespace-nowrap">
                    {box.label}
                  </span>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}

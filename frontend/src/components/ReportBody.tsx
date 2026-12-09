import React, { useState } from 'react'
import { BookOpen, ExternalLink, FileCheck2 } from 'lucide-react'
import { BookExcerpt, formatHalfMarks, ScriptFeedbackItem, StudentReportSnapshot } from '../types/scoreclick'
import { MarkValue, StatusChip } from './SharedUI'

export const ReportBody: React.FC<{
  snapshot: StudentReportSnapshot
  tutorControls?: (item: ScriptFeedbackItem) => React.ReactNode
}> = ({ snapshot, tutorControls }) => {
  const [openedExcerpt, setOpenedExcerpt] = useState<BookExcerpt | null>(null)
  const pct = snapshot.maxHalfMarks > 0 ? ((100 * snapshot.totalHalfMarks) / snapshot.maxHalfMarks).toFixed(1) : '0.0'

  const groupedAdvice = snapshot.revisionAdvice.reduce<Record<string, ScriptFeedbackItem[]>>((acc, item) => {
    const key = item.citation?.chapter ?? 'General Exam Technique'
    acc[key] = acc[key] ?? []
    acc[key].push(item)
    return acc
  }, {})

  return (
    <div className="space-y-6">
      {/* Report Identity */}
      <section className="bg-[#202023] border border-[#323238] rounded-xl p-5 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <div className="text-xs uppercase tracking-wider text-[#E3CAA0] font-semibold">
              {snapshot.centreName} · {snapshot.className}
            </div>
            <h1 className="text-xl font-semibold text-[#F6F3ED] mt-1">{snapshot.examTitle}</h1>
            <p className="text-xs text-[#A9A49A] mt-1">
              Report {snapshot.reportRevisionId} · Version v{snapshot.version} · Released {new Date(snapshot.releasedAt).toLocaleString()}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {snapshot.isAmended && (
              <StatusChip tone="gold" label={`Amended Replacement (supersedes ${snapshot.supersedesReportRevisionId ?? 'v1'})`} />
            )}
            <StatusChip tone="success" label={`Score ${snapshot.scoreRevision}`} />
          </div>
        </div>

        {/* Score Summary with keyboard-focus anchor links to deductions */}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 pt-2 border-t border-[#323238]">
          <div className="bg-[#101011] border border-[#323238] rounded-lg p-3.5">
            <div className="text-xs text-[#A9A49A]">Total Awarded</div>
            <div className="text-2xl font-bold text-[#E3CAA0] mt-1 font-mono tabular-nums">
              {formatHalfMarks(snapshot.totalHalfMarks)} / {formatHalfMarks(snapshot.maxHalfMarks)}
            </div>
            <div className="text-xs text-[#A9A49A] mt-0.5">{pct}% · {snapshot.totalHalfMarks} / {snapshot.maxHalfMarks} half-marks</div>
          </div>
          <div className="sm:col-span-2 bg-[#101011] border border-[#323238] rounded-lg p-3.5 space-y-2">
            <div className="text-xs font-semibold text-[#F6F3ED]">Summary Note &amp; Jump to Deductions</div>
            <p className="text-xs text-[#A9A49A] leading-relaxed">{snapshot.summaryNote}</p>
            <div className="flex flex-wrap gap-1.5 pt-1">
              {snapshot.revisionAdvice
                .filter((it) => it.awardedHalfMarks < it.maxHalfMarks)
                .map((it) => (
                  <a
                    key={it.questionId}
                    href={`#feedback-${it.questionId}`}
                    onClick={(e) => {
                      e.preventDefault()
                      const el = document.getElementById(`feedback-${it.questionId}`)
                      if (el) {
                        el.scrollIntoView({ behavior: 'smooth', block: 'center' })
                        el.focus()
                      }
                    }}
                    className="px-2 py-1 rounded bg-[#202023] border border-[#323238] text-xs text-[#E3CAA0] hover:border-[#E3CAA0] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E3CAA0]"
                  >
                    {it.questionId} ({formatHalfMarks(it.awardedHalfMarks)}/{formatHalfMarks(it.maxHalfMarks)})
                  </a>
                ))}
            </div>
          </div>
        </div>
      </section>

      {/* Question Marks Overview */}
      <section className="bg-[#202023] border border-[#323238] rounded-xl p-5 space-y-3">
        <div className="flex items-center gap-2">
          <FileCheck2 className="w-4 h-4 text-[#E3CAA0]" />
          <h2 className="text-sm font-semibold text-[#F6F3ED]">Question-by-Question Marks</h2>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs border-collapse">
            <thead>
              <tr className="border-b border-[#323238] text-[#A9A49A]">
                <th className="py-2 pr-3 font-medium">Question</th>
                <th className="py-2 pr-3 font-medium">Topic / Prompt</th>
                <th className="py-2 text-right font-medium">Marks</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[#323238]/70">
              {snapshot.questionMarks.map((qm) => (
                <tr key={qm.questionId} className="hover:bg-[#27272b]">
                  <td className="py-2.5 pr-3 font-mono font-semibold text-[#E3CAA0]">{qm.questionId}</td>
                  <td className="py-2.5 pr-3 text-[#F6F3ED]">{qm.prompt}</td>
                  <td className="py-2.5 text-right whitespace-nowrap">
                    <MarkValue awarded={qm.awardedHalfMarks} max={qm.maxHalfMarks} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* Question Feedback List */}
      <section className="space-y-3">
        <h2 className="text-sm font-semibold text-[#F6F3ED]">Question Feedback &amp; Deductions</h2>
        <div className="space-y-3">
          {snapshot.revisionAdvice.map((item) => (
            <article
              key={item.questionId}
              id={`feedback-${item.questionId}`}
              tabIndex={-1}
              className="bg-[#202023] border border-[#323238] rounded-xl p-4 space-y-3 focus:outline-none focus:ring-2 focus:ring-[#E3CAA0]"
            >
              <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-[#323238]">
                <div className="flex items-center gap-2">
                  <span className="font-mono font-semibold text-sm text-[#E3CAA0]">{item.questionId}</span>
                  <StatusChip
                    tone={item.issueKind === 'credit' ? 'success' : item.issueKind === 'slip' ? 'warning' : 'danger'}
                    label={item.issueKind.replace('_', ' ')}
                  />
                  {item.diagnosisPending && <StatusChip tone="warning" label="Diagnosis Pending" />}
                </div>
                <MarkValue awarded={item.awardedHalfMarks} max={item.maxHalfMarks} highlight />
              </div>

              <div className="grid grid-cols-1 md:grid-cols-3 gap-3 text-xs">
                <div className="bg-[#101011] border border-[#323238] rounded-lg p-3">
                  <div className="text-[#A9A49A] font-medium mb-1">What you wrote</div>
                  <div className="text-[#F6F3ED] leading-relaxed">{item.whatStudentWrote}</div>
                </div>
                <div className="bg-[#101011] border border-[#323238] rounded-lg p-3">
                  <div className="text-[#A9A49A] font-medium mb-1">Earned &amp; Lost</div>
                  <div className="text-[#F6F3ED] leading-relaxed">{item.earnedAndLost}</div>
                </div>
                <div className="bg-[#101011] border border-[#323238] rounded-lg p-3">
                  <div className="text-[#A9A49A] font-medium mb-1">Practical Correction</div>
                  <div className="text-[#E3CAA0] leading-relaxed">{item.practicalCorrection}</div>
                </div>
              </div>

              {item.citation && (
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs pt-1">
                  <span className="text-[#A9A49A] inline-flex items-center gap-1.5">
                    <BookOpen className="w-3.5 h-3.5 text-[#E3CAA0]" />
                    <span>
                      {item.citation.edition} · {item.citation.chapter} · Printed Page <strong>{item.citation.printedPage}</strong>
                    </span>
                  </span>
                  <button
                    type="button"
                    onClick={() => setOpenedExcerpt(item.citation!)}
                    className="inline-flex items-center gap-1 text-[#E3CAA0] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[#E3CAA0] rounded px-1.5 py-1"
                  >
                    <span>Open PDF Page {item.citation.pdfPage} Excerpt</span>
                    <ExternalLink className="w-3.5 h-3.5" />
                  </button>
                </div>
              )}

              {tutorControls && <div className="pt-2 border-t border-[#323238]">{tutorControls(item)}</div>}
            </article>
          ))}
        </div>
      </section>

      {/* Revision Advice Grouped by Textbook Section */}
      <section className="bg-[#202023] border border-[#323238] rounded-xl p-5 space-y-3">
        <h2 className="text-sm font-semibold text-[#F6F3ED]">Revision Plan by Textbook Chapter</h2>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
          {Object.entries(groupedAdvice).map(([chapter, group]) => (
            <div key={chapter} className="bg-[#101011] border border-[#323238] rounded-lg p-3.5 space-y-2 text-xs">
              <div className="font-semibold text-[#E3CAA0]">{chapter}</div>
              <ul className="space-y-1 text-[#A9A49A]">
                {group.map((g) => (
                  <li key={g.questionId} className="flex items-start justify-between gap-2">
                    <span>
                      <strong className="text-[#F6F3ED]">{g.questionId}:</strong> {g.practicalCorrection}
                    </span>
                    {g.citation && (
                      <button
                        type="button"
                        onClick={() => setOpenedExcerpt(g.citation!)}
                        className="shrink-0 text-[#E3CAA0] hover:underline"
                      >
                        p.{g.citation.printedPage}
                      </button>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
      </section>

      {/* Textbook Excerpt Modal showing distinct printedPage vs pdfPage locator */}
      {openedExcerpt && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="bg-[#202023] border border-[#E3CAA0]/50 rounded-xl max-w-lg w-full p-5 space-y-3">
            <div className="flex items-start justify-between gap-2">
              <div>
                <div className="text-xs font-semibold text-[#E3CAA0]">{openedExcerpt.edition} · {openedExcerpt.chapter}</div>
                <h3 className="text-sm font-semibold text-[#F6F3ED] mt-0.5">{openedExcerpt.section}</h3>
              </div>
              <span className="text-xs font-mono text-[#A9A49A] whitespace-nowrap shrink-0">
                Printed p.{openedExcerpt.printedPage} (PDF p.{openedExcerpt.pdfPage})
              </span>
            </div>
            <blockquote className="bg-[#101011] border-l-2 border-[#E3CAA0] p-3 text-xs text-[#F6F3ED] leading-relaxed rounded-r">
              {openedExcerpt.excerpt}
            </blockquote>
            <div className="flex justify-end">
              <button
                type="button"
                onClick={() => setOpenedExcerpt(null)}
                className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold"
              >
                Close Excerpt
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

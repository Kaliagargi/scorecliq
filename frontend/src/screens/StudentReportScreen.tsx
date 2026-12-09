import React, { useEffect, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Download, Printer, ShieldAlert } from 'lucide-react'
import { useScoreClick } from '../context/ScoreClickContext'
import { StudentShell } from '../components/Shell'
import { ReportBody } from '../components/ReportBody'
import { fetchBlobObjectUrl } from '../api/liveClient'
import { StudentReportSnapshot } from '../types/scoreclick'

export const StudentReportScreen: React.FC = () => {
  const { releaseId, reportId } = useParams<{ releaseId: string; reportId: string }>()
  const { actor, receipts, dataMode, fetchLiveReportSnapshot } = useScoreClick()
  const [pdfNotice, setPdfNotice] = useState<string | null>(null)
  const [liveSnapshot, setLiveSnapshot] = useState<StudentReportSnapshot | null>(null)

  const receipt = receipts.find((r) => r.releaseId === releaseId)
  const snapshot = (reportId ? receipt?.reportSnapshots[reportId] : undefined) ?? liveSnapshot ?? undefined

  useEffect(() => {
    if (dataMode === 'live' && releaseId && reportId && !receipt?.reportSnapshots[reportId]) {
      void fetchLiveReportSnapshot(releaseId, reportId).then((snap) => {
        if (snap) setLiveSnapshot(snap)
      })
    }
  }, [dataMode, releaseId, reportId, receipt, fetchLiveReportSnapshot])

  const isAuthorizedStaff = actor?.role === 'tutor' || actor?.role === 'owner'
  const isIntendedStudent = actor?.role === 'student' && snapshot && actor.actorId === snapshot.recipientRef

  return (
    <StudentShell>
      {!snapshot || !(isAuthorizedStaff || isIntendedStudent) ? (
        <div className="bg-[#202023] border border-[#323238] rounded-xl p-8 text-center space-y-3">
          <ShieldAlert className="w-8 h-8 text-amber-300 mx-auto" />
          <h1 className="text-base font-semibold text-[#F6F3ED]">Report Unavailable</h1>
          <p className="text-xs text-[#A9A49A] max-w-md mx-auto">
            This report is either outside your account scope or has not been published to your account. Switch accounts in the header or check your authorized link.
          </p>
        </div>
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 print:hidden">
            <span className="text-xs text-[#A9A49A]">
              Authorized recipient: <strong className="text-[#E3CAA0] font-mono">{snapshot.recipientRef}</strong>
            </span>
            <div className="flex flex-wrap gap-2">
              {dataMode === 'live' && actor && (
                <button
                  type="button"
                  onClick={async () => {
                    try {
                      const url = await fetchBlobObjectUrl(`/v1/releases/${releaseId}/reports/${reportId}/pdf`, actor)
                      window.open(url, '_blank', 'noopener,noreferrer')
                    } catch (err) {
                      setPdfNotice(err instanceof Error ? err.message : 'PDF download failed')
                    }
                  }}
                  className="tap-target px-4 py-2 rounded-lg border border-[#323238] text-[#E3CAA0] text-xs font-semibold inline-flex items-center gap-1.5"
                >
                  <Download className="w-4 h-4" />
                  <span>Download Server PDF</span>
                </button>
              )}
              <button
                type="button"
                onClick={() => window.print()}
                className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold inline-flex items-center gap-1.5"
              >
                <Printer className="w-4 h-4" />
                <span>Print / Save PDF</span>
              </button>
            </div>
          </div>
          {pdfNotice && <div className="text-xs text-rose-300">{pdfNotice}</div>}
          <ReportBody snapshot={snapshot} />
        </div>
      )}
    </StudentShell>
  )
}

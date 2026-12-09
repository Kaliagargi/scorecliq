import React, { useState } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { FileBarChart2, FolderKanban, ListChecks, LogOut, Send, Shield, UserCheck } from 'lucide-react'
import { DEMO_ACTORS, useScoreClick } from '../context/ScoreClickContext'
import { BrandMark } from './BrandMark'

export const TutorShell: React.FC<{
  children: React.ReactNode
  hideMobileBottomNav?: boolean
}> = ({ children, hideMobileBottomNav = false }) => {
  const { actor, signInAs, signOut, activeBatchId, batches, setActiveBatchId, announcement, dataMode, setDataMode, checkLiveHealth, liveBackendHealthy } =
    useScoreClick()
  const navigate = useNavigate()
  const location = useLocation()
  const [batchPickerDest, setBatchPickerDest] = useState<'queue' | 'releases' | null>(null)
  const [accountOpen, setAccountOpen] = useState(false)

  const handleBatchDestination = (dest: 'queue' | 'releases') => {
    if (activeBatchId) {
      navigate(`/batches/${activeBatchId}/${dest}`)
    } else {
      setBatchPickerDest(dest)
    }
  }

  // Signed-out guard returns cleanly via sign-in
  if (!actor) {
    return (
      <div className="min-h-screen bg-[#101011] flex items-center justify-center p-4">
        <div className="bg-[#202023] border border-[#323238] rounded-xl max-w-md w-full p-6 space-y-4">
          <div className="flex items-center gap-3">
            <BrandMark />
            <div>
              <h1 className="text-lg font-semibold text-[#F6F3ED]">Sign in to ScoreClick</h1>
              <p className="text-xs text-[#A9A49A]">Pragati Education · Returns to {location.pathname}</p>
            </div>
          </div>
          <div className="space-y-2">
            {DEMO_ACTORS.map((a) => (
              <button
                key={a.actorId}
                type="button"
                onClick={() => signInAs(a.actorId)}
                className="w-full tap-target px-4 py-2.5 rounded-lg border border-[#323238] bg-[#101011] text-left text-xs font-medium text-[#F6F3ED] hover:border-[#E3CAA0]"
              >
                {a.displayName} ({a.role})
              </button>
            ))}
          </div>
        </div>
      </div>
    )
  }

  // Prevent student role from entering TutorShell
  if (actor.role === 'student') {
    return (
      <div className="min-h-screen bg-[#101011] flex items-center justify-center p-4">
        <div className="bg-[#202023] border border-rose-500/40 rounded-xl max-w-md w-full p-6 space-y-4 text-center">
          <Shield className="w-8 h-8 text-rose-400 mx-auto" />
          <h1 className="text-base font-semibold text-[#F6F3ED]">Tutor Workspace Restricted</h1>
          <p className="text-xs text-[#A9A49A]">
            Signed in as <strong>{actor.displayName}</strong>. Student accounts can only view authorized reports.
          </p>
          <div className="flex flex-wrap justify-center gap-2">
            <button
              type="button"
              onClick={() => navigate('/releases/rel_mock3_001/reports/rep_mock3_vivaan_v1')}
              className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold"
            >
              Open My Student Report
            </button>
            <button
              type="button"
              onClick={() => signInAs('tutor_anjali')}
              className="tap-target px-4 py-2 rounded-lg border border-[#323238] text-xs text-[#F6F3ED]"
            >
              Switch to Tutor Account
            </button>
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-[#101011] text-[#F6F3ED] flex flex-col lg:flex-row">
      {/* Screen reader status announcements */}
      <div aria-live="polite" className="sr-only">
        {announcement}
      </div>

      {/* Desktop Left Navigation Rail */}
      <aside className="hidden lg:flex lg:w-64 lg:flex-col lg:fixed lg:inset-y-0 bg-[#202023] border-r border-[#323238]">
        <div className="p-4 border-b border-[#323238] flex items-center gap-3">
          <BrandMark />
          <div className="min-w-0">
            <div className="text-sm font-semibold text-[#F6F3ED] truncate">ScoreClick</div>
            <div className="text-xs text-[#E3CAA0] truncate">{actor.centreName}</div>
          </div>
        </div>

        <nav aria-label="Tutor primary navigation" className="flex-1 p-3 space-y-1.5">
          <NavLink
            to="/batches"
            end
            className={({ isActive }) =>
              `flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm font-medium transition ${
                isActive ? 'bg-[#E3CAA0] text-[#101011]' : 'text-[#F6F3ED] hover:bg-[#27272b]'
              }`
            }
          >
            <FolderKanban className="w-4 h-4" />
            <span>Batches</span>
          </NavLink>

          <button
            type="button"
            onClick={() => handleBatchDestination('queue')}
            className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm font-medium text-left transition ${
              location.pathname.includes('/queue') || location.pathname.includes('/scripts/')
                ? 'bg-[#E3CAA0] text-[#101011]'
                : 'text-[#F6F3ED] hover:bg-[#27272b]'
            }`}
          >
            <ListChecks className="w-4 h-4" />
            <span>Queue</span>
          </button>

          <button
            type="button"
            onClick={() => handleBatchDestination('releases')}
            className={`w-full flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm font-medium text-left transition ${
              location.pathname.includes('/releases')
                ? 'bg-[#E3CAA0] text-[#101011]'
                : 'text-[#F6F3ED] hover:bg-[#27272b]'
            }`}
          >
            <Send className="w-4 h-4" />
            <span>Releases</span>
          </button>

          <NavLink
            to="/reports"
            className={({ isActive }) =>
              `flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm font-medium transition ${
                isActive ? 'bg-[#E3CAA0] text-[#101011]' : 'text-[#F6F3ED] hover:bg-[#27272b]'
              }`
            }
          >
            <FileBarChart2 className="w-4 h-4" />
            <span>Reports</span>
          </NavLink>
        </nav>

        {/* Active Batch + Account / Mode Footer */}
        <div className="p-3 border-t border-[#323238] space-y-2.5 text-xs">
          <div className="bg-[#101011] border border-[#323238] rounded-lg p-2.5">
            <div className="text-[#A9A49A]">Active Batch</div>
            <select
              aria-label="Active batch selector"
              value={activeBatchId ?? ''}
              onChange={(e) => setActiveBatchId(e.target.value || null)}
              className="mt-1 w-full bg-[#202023] border border-[#323238] rounded px-2 py-1 text-xs text-[#F6F3ED]"
            >
              <option value="">None selected</option>
              {batches.map((b) => (
                <option key={b.batchId} value={b.batchId}>
                  {b.className} · {b.batchId}
                </option>
              ))}
            </select>
          </div>

          <div className="flex items-center justify-between gap-2 px-1">
            <span className="text-[#A9A49A]">API Mode:</span>
            <button
              type="button"
              onClick={async () => {
                if (dataMode === 'fixture') {
                  setDataMode('live')
                  await checkLiveHealth()
                } else {
                  setDataMode('fixture')
                }
              }}
              className="px-2 py-1 rounded border border-[#323238] bg-[#101011] text-[#E3CAA0] hover:border-[#E3CAA0]"
            >
              {dataMode === 'fixture' ? 'Fixture Adapter' : liveBackendHealthy ? 'Live API (OK)' : 'Live API (Offline)'}
            </button>
          </div>

          <button
            type="button"
            onClick={() => setAccountOpen(true)}
            className="w-full tap-target px-3 py-2 rounded-lg border border-[#323238] bg-[#101011] flex items-center justify-between text-left hover:border-[#E3CAA0]"
          >
            <span className="truncate font-medium">{actor.displayName}</span>
            <UserCheck className="w-4 h-4 text-[#E3CAA0] shrink-0" />
          </button>
        </div>
      </aside>

      {/* Mobile Top Header */}
      <header className="lg:hidden sticky top-0 z-30 bg-[#202023] border-b border-[#323238] px-4 py-2.5 flex items-center justify-between gap-3">
        <div className="flex items-center gap-2.5 min-w-0">
          <BrandMark className="w-8 h-8 shrink-0" />
          <div className="min-w-0">
            <div className="text-sm font-semibold truncate">ScoreClick</div>
            <div className="text-[11px] text-[#E3CAA0] truncate">{actor.centreName}</div>
          </div>
        </div>
        <button
          type="button"
          onClick={() => setAccountOpen(true)}
          className="tap-target px-3 py-1.5 rounded-lg border border-[#323238] text-xs font-medium text-[#F6F3ED]"
        >
          {actor.actorId}
        </button>
      </header>

      {/* Main Content Area */}
      <main className={`flex-1 lg:pl-64 ${hideMobileBottomNav ? 'pb-24 lg:pb-8' : 'pb-20 lg:pb-8'}`}>
        <div className="max-w-7xl mx-auto px-4 lg:px-8 py-5">{children}</div>
      </main>

      {/* Mobile Bottom Nav (4 shared items, >=44px tap targets) */}
      {!hideMobileBottomNav && (
        <nav
          aria-label="Mobile navigation"
          className="lg:hidden fixed bottom-0 inset-x-0 z-30 bg-[#202023] border-t border-[#323238] grid grid-cols-4 px-2 py-1"
        >
          <NavLink
            to="/batches"
            end
            className={({ isActive }) =>
              `tap-target flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium rounded-lg ${
                isActive ? 'text-[#E3CAA0]' : 'text-[#A9A49A]'
              }`
            }
          >
            <FolderKanban className="w-5 h-5" />
            <span>Batches</span>
          </NavLink>
          <button
            type="button"
            onClick={() => handleBatchDestination('queue')}
            className={`tap-target flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium rounded-lg ${
              location.pathname.includes('/queue') ? 'text-[#E3CAA0]' : 'text-[#A9A49A]'
            }`}
          >
            <ListChecks className="w-5 h-5" />
            <span>Queue</span>
          </button>
          <button
            type="button"
            onClick={() => handleBatchDestination('releases')}
            className={`tap-target flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium rounded-lg ${
              location.pathname.includes('/releases') ? 'text-[#E3CAA0]' : 'text-[#A9A49A]'
            }`}
          >
            <Send className="w-5 h-5" />
            <span>Releases</span>
          </button>
          <NavLink
            to="/reports"
            className={({ isActive }) =>
              `tap-target flex flex-col items-center justify-center gap-0.5 text-[11px] font-medium rounded-lg ${
                isActive ? 'text-[#E3CAA0]' : 'text-[#A9A49A]'
              }`
            }
          >
            <FileBarChart2 className="w-5 h-5" />
            <span>Reports</span>
          </NavLink>
        </nav>
      )}

      {/* Batch Picker Modal when Queue/Releases pressed without active batch */}
      {batchPickerDest && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="bg-[#202023] border border-[#323238] rounded-xl max-w-md w-full p-5 space-y-3">
            <h2 className="text-base font-semibold">Select a Batch to Open {batchPickerDest === 'queue' ? 'Queue' : 'Releases'}</h2>
            <div className="space-y-2">
              {batches.map((b) => (
                <button
                  key={b.batchId}
                  type="button"
                  onClick={() => {
                    setActiveBatchId(b.batchId)
                    const dest = batchPickerDest
                    setBatchPickerDest(null)
                    navigate(`/batches/${b.batchId}/${dest}`)
                  }}
                  className="w-full tap-target p-3 rounded-lg border border-[#323238] bg-[#101011] text-left hover:border-[#E3CAA0]"
                >
                  <div className="text-sm font-medium text-[#F6F3ED]">{b.examTitle}</div>
                  <div className="text-xs text-[#A9A49A] mt-0.5">{b.className} · {b.submittedCount} scripts</div>
                </button>
              ))}
            </div>
            <div className="flex justify-end">
              <button type="button" onClick={() => setBatchPickerDest(null)} className="tap-target px-4 py-2 text-xs text-[#A9A49A]">
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Account & Role Switcher Modal */}
      {accountOpen && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="bg-[#202023] border border-[#323238] rounded-xl max-w-md w-full p-5 space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold">Account &amp; Role Access</h2>
              <button
                type="button"
                onClick={() => {
                  setAccountOpen(false)
                  signOut()
                }}
                className="inline-flex items-center gap-1 text-xs text-rose-300 hover:underline"
              >
                <LogOut className="w-3.5 h-3.5" /> Sign Out
              </button>
            </div>
            <p className="text-xs text-[#A9A49A]">Switch between Tutor, Centre Owner, or Student accounts to test role isolation &amp; report scoping:</p>
            <div className="space-y-2">
              {DEMO_ACTORS.map((a) => (
                <button
                  key={a.actorId}
                  type="button"
                  onClick={() => {
                    signInAs(a.actorId)
                    setAccountOpen(false)
                  }}
                  className={`w-full tap-target px-3.5 py-2.5 rounded-lg border text-left text-xs font-medium ${
                    actor.actorId === a.actorId ? 'border-[#E3CAA0] bg-[#E3CAA0]/10 text-[#E3CAA0]' : 'border-[#323238] bg-[#101011] text-[#F6F3ED]'
                  }`}
                >
                  {a.displayName} · <span className="uppercase">{a.role}</span>
                </button>
              ))}
            </div>
            <div className="flex justify-end">
              <button type="button" onClick={() => setAccountOpen(false)} className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold">
                Done
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

export const StudentShell: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const { actor, signInAs, signOut } = useScoreClick()
  const navigate = useNavigate()
  const [accountOpen, setAccountOpen] = useState(false)

  if (!actor) {
    return (
      <div className="min-h-screen bg-[#101011] flex items-center justify-center p-4">
        <div className="bg-[#202023] border border-[#323238] rounded-xl max-w-md w-full p-6 space-y-4">
          <div className="flex items-center gap-3">
            <BrandMark />
            <div>
              <h1 className="text-base font-semibold text-[#F6F3ED]">Sign in to View Your Report</h1>
              <p className="text-xs text-[#A9A49A]">Your session expired; sign in to return directly to this report.</p>
            </div>
          </div>
          <div className="space-y-2">
            {DEMO_ACTORS.map((a) => (
              <button
                key={a.actorId}
                type="button"
                onClick={() => signInAs(a.actorId)}
                className="w-full tap-target px-4 py-2.5 rounded-lg border border-[#323238] bg-[#101011] text-left text-xs text-[#F6F3ED] hover:border-[#E3CAA0]"
              >
                {a.displayName}
              </button>
            ))}
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="min-h-screen bg-[#101011] text-[#F6F3ED]">
      <header className="bg-[#202023] border-b border-[#323238] px-4 lg:px-8 py-3 flex items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <BrandMark className="w-8 h-8" />
          <div>
            <div className="text-sm font-semibold">ScoreClick Student Report</div>
            <div className="text-xs text-[#E3CAA0]">{actor.centreName}</div>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {actor.role !== 'student' && (
            <button
              type="button"
              onClick={() => navigate('/reports')}
              className="tap-target px-3 py-1.5 rounded-lg border border-[#323238] text-xs text-[#E3CAA0] hover:bg-[#27272b]"
            >
              Back to Tutor Reports
            </button>
          )}
          <button
            type="button"
            onClick={() => setAccountOpen(true)}
            className="tap-target px-3 py-1.5 rounded-lg border border-[#323238] text-xs font-medium"
          >
            {actor.actorId}
          </button>
        </div>
      </header>
      <main className="max-w-4xl mx-auto px-4 py-6">{children}</main>

      {accountOpen && (
        <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4">
          <div className="bg-[#202023] border border-[#323238] rounded-xl max-w-md w-full p-5 space-y-3">
            <div className="flex items-center justify-between">
              <h2 className="text-base font-semibold">Student Access Switcher</h2>
              <button type="button" onClick={() => { setAccountOpen(false); signOut() }} className="text-xs text-rose-300 hover:underline">
                Sign Out
              </button>
            </div>
            <div className="space-y-2">
              {DEMO_ACTORS.map((a) => (
                <button
                  key={a.actorId}
                  type="button"
                  onClick={() => { signInAs(a.actorId); setAccountOpen(false) }}
                  className="w-full tap-target px-3 py-2 rounded-lg border border-[#323238] bg-[#101011] text-left text-xs text-[#F6F3ED] hover:border-[#E3CAA0]"
                >
                  {a.displayName}
                </button>
              ))}
            </div>
            <div className="flex justify-end">
              <button type="button" onClick={() => setAccountOpen(false)} className="tap-target px-4 py-2 rounded-lg bg-[#E3CAA0] text-[#101011] text-xs font-semibold">
                Close
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

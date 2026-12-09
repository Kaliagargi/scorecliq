import { SessionActor } from '../types/scoreclick'

function authHeaders(actor: SessionActor): Record<string, string> {
  return {
    'X-Actor-Id': actor.actorId,
    'X-Centre-Id': actor.centreId,
    'X-Role': actor.role,
  }
}

export async function apiJson<T>(path: string, actor: SessionActor, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: {
      ...authHeaders(actor),
      ...(init?.body && !(init.body instanceof FormData) ? { 'Content-Type': 'application/json' } : {}),
      ...(init?.headers ?? {}),
    },
  })
  if (!res.ok) {
    let msg = `HTTP ${res.status}`
    try {
      const err = await res.json()
      msg = err?.detail?.message ?? JSON.stringify(err)
    } catch {
      /* ignore */
    }
    throw new Error(msg)
  }
  return (await res.json()) as T
}

export async function fetchBlobObjectUrl(blobUrl: string, actor: SessionActor): Promise<string> {
  const res = await fetch(blobUrl, { headers: authHeaders(actor) })
  if (!res.ok) throw new Error(`Blob fetch failed (${res.status})`)
  const blob = await res.blob()
  return URL.createObjectURL(blob)
}

export async function apiUploadExam(
  actor: SessionActor,
  params: {
    examId: string
    edition: string
    expectedTotalHalfMarks: number
    paperPdf: File
    keyPdf: File
    textbookPdf?: File | null
  },
) {
  const fd = new FormData()
  fd.append('exam_id', params.examId)
  fd.append('edition', params.edition)
  fd.append('expected_total_half_marks', String(params.expectedTotalHalfMarks))
  fd.append('paper_pdf', params.paperPdf)
  fd.append('key_pdf', params.keyPdf)
  if (params.textbookPdf) fd.append('textbook_pdf', params.textbookPdf)
  return apiJson<Record<string, unknown>>('/v1/exams/ingest', actor, { method: 'POST', body: fd })
}

export async function apiUploadScript(
  actor: SessionActor,
  batchId: string,
  params: { studentRef: string; scriptId?: string; expectedPages?: number; file: File },
) {
  const fd = new FormData()
  fd.append('student_ref', params.studentRef)
  if (params.scriptId) fd.append('script_id', params.scriptId)
  if (params.expectedPages) fd.append('expected_pages', String(params.expectedPages))
  fd.append('file', params.file)
  return apiJson<Record<string, unknown>>(`/v1/batches/${batchId}/scripts/upload`, actor, {
    method: 'POST',
    body: fd,
  })
}

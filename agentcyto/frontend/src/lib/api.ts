import { PREFIX } from './prefix'
import { getAdminSession, adminSignOut } from './adminAuth'
const BASE = PREFIX

/** X-Admin-Token for KB writes (verified by the BFF against outsie), when signed in. */
function adminHeaders(): Record<string, string> {
  const admin = getAdminSession()
  return admin ? { 'X-Admin-Token': admin.token } : {}
}

/** Only an expired/revoked admin token ends the admin session (not e.g. a basic-auth 401). */
async function checkAdminExpired(res: Response) {
  if (res.status !== 401 || !getAdminSession()) return
  const body = await res.clone().json().catch(() => ({}))
  if (/admin sign-in/i.test(String(body?.detail ?? ''))) {
    adminSignOut()
    window.dispatchEvent(new Event('agentcyto-admin-signed-out'))
  }
}

async function apiJson(path: string, options: RequestInit = {}): Promise<any> {
  const res = await fetch(`${BASE}/api/${path}`, {
    ...options,
    headers: {
      'Content-Type': 'application/json',
      ...adminHeaders(),
      ...options.headers,
    },
  })
  await checkAdminExpired(res)
  if (!res.ok) {
    let detail: any = res.statusText
    try {
      const body = await res.json()
      detail = body.detail || detail
    } catch (_) {
      /* keep statusText */
    }
    const msg = typeof detail === 'string' ? detail : (detail?.message || JSON.stringify(detail))
    throw Object.assign(new Error(msg), { status: res.status, detail })
  }
  if (res.status === 204) return null
  return res.json()
}

export async function apiGet(path: string) {
  return apiJson(path)
}

export async function apiPost(path: string, body: any) {
  return apiJson(path, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export async function apiDelete(path: string) {
  return apiJson(path, { method: 'DELETE' })
}

export async function apiPatch(path: string, body: any) {
  return apiJson(path, {
    method: 'PATCH',
    body: JSON.stringify(body),
  })
}

export interface Message {
  role: 'user' | 'assistant' | 'system'
  content: string
  model?: string | null
  meta?: any
  id?: number
  archived?: number
}

export interface SearchResult {
  kind: 'session' | 'message'
  session_id: string
  session_name: string
  message_id?: number
  role?: string
  snippet: string
  match?: string
  updated: number
}

export interface Job {
  id: string
  session_id: string
  mode: string
  role: string
  model: string
  status: string
  attempts: number
  resolved_model?: string | null
  error?: string | null
  created_at?: number
  updated_at?: number
}

export interface Session {
  id: string
  name: string
  created_at?: number
  updated_at?: number
}

export interface SessionDetail extends Session {
  messages: Message[]
  jobs: Job[]
}

export interface ModeConfig {
  label: string
  chat: string
  agent: string
  paid: boolean
  description: string
}

export interface ModesConfig {
  default_mode: string
  daily_budget_usd: number
  allow_paid: boolean
  request_timeout_seconds: number
  modes: Record<string, ModeConfig>
  chat_models: string[]
  agent_models: string[]
  price_usd_per_million: Record<string, number>
  retrieval?: { model?: string; plan_model?: string; rerank_model?: string }
  web_search_available?: boolean
}

export interface Health {
  status: string
  gateway: string
}

export interface Usage {
  spent_usd: number
  budget_usd: number
  recent: any[]
}

export interface KbStatus {
  source_dir: string
  source_dir_exists: boolean
  source_files: number
  documents: number
  total_nodes: number
  total_equations: number
  total_symbols: number
  latest_ingestion: any | null
  skills?: number
  default_skill?: string
  writable?: boolean
  active_ingestion?: KbActiveIngestion | null
}

export interface KbActiveIngestion {
  id: string
  total: number
  done: number
  current: string | null
  failed: number
}

export type KbFileState = 'ready' | 'changed' | 'new' | 'failed' | 'missing'

export interface KbSkillFile {
  file_name: string
  doc_id: string
  size: number
  modified: number | null
  state: KbFileState
  title: string
  nodes: number
  equations: number
  error?: string | null
  ingested_at?: number | null
}

export interface KbSkill {
  skill: string
  title: string
  documents: number
  nodes: number
  equations: number
  source_files: number
  updated?: number | null
}

export interface KbDocument {
  id: string
  skill?: string | null
  file_name: string
  title?: string | null
  status: string
  node_count: number
  equation_count: number
}

export interface KbSearchResult {
  id: string
  type: string
  title?: string | null
  label?: string | null
  content: string
  line_start: number
  line_end: number
  document_name?: string | null
  document_title?: string | null
  parent_title?: string | null
  parent_type?: string | null
  score?: number
}

export interface KbStats {
  [key: string]: number
}

// API methods
export const api = {
  health: () => apiGet('health') as Promise<Health>,
  modes: () => apiGet('modes') as Promise<ModesConfig>,
  usage: () => apiGet('usage') as Promise<Usage>,

  sessions: () => apiGet('sessions') as Promise<Session[]>,
  createSession: (name: string) => apiPost('sessions', { name }) as Promise<Session>,
  getSession: (id: string) => apiGet(`sessions/${id}`) as Promise<SessionDetail>,
  renameSession: (id: string, name: string) =>
    apiPatch(`sessions/${id}`, { name }) as Promise<SessionDetail>,
  autonameSession: (id: string) => apiPost(`sessions/${id}/autoname`, {}) as Promise<Session>,
  deleteSession: (id: string) => apiDelete(`sessions/${id}`),

  search: (q: string) => apiGet(`search?q=${encodeURIComponent(q)}`) as Promise<{ query: string; results: SearchResult[] }>,
  compressSession: (id: string, body: { action: 'summarize' | 'clear'; model?: string; byok?: any }) =>
    apiPost(`sessions/${id}/compress`, body) as Promise<{ status: string; archived: number; summary: string }>,
  byokModels: (byok: any) => apiPost('byok/models', { byok }) as Promise<{ models: string[] }>,

  chat: (body: any) => apiPost('chat', body),
  getJob: (id: string) => apiGet(`jobs/${id}`) as Promise<Job>,
  cancelJob: (id: string) => apiPost(`jobs/${id}/cancel`, {}),

  kbStatus: () => apiGet('kb/status') as Promise<KbStatus>,
  kbDocuments: () => apiGet('kb/documents') as Promise<KbDocument[]>,
  kbDocument: (id: string) => apiGet(`kb/documents/${id}`),
  kbDeleteDocument: (id: string) => apiDelete(`kb/documents/${id}`),
  kbIngest: (skill?: string) => apiPost(skill ? `kb/ingest?skill=${encodeURIComponent(skill)}` : 'kb/ingest', {}),
  kbSkills: () => apiGet('kb/skill-list') as Promise<{ skills: KbSkill[]; default: string }>,
  kbReindex: () => apiPost('kb/reindex', {}),
  kbClear: () => apiDelete('kb/clear'),
  kbSearch: (params: { q?: string; type?: string; doc?: string; limit?: number }) => {
    const qs = new URLSearchParams()
    if (params.q) qs.set('q', params.q)
    if (params.type) qs.set('type', params.type)
    if (params.doc) qs.set('doc', params.doc)
    if (params.limit) qs.set('limit', String(params.limit))
    return apiGet(`kb/search?${qs.toString()}`) as Promise<{ results: KbSearchResult[]; count: number }>
  },
  kbStats: () => apiGet('kb/stats') as Promise<KbStats>,
  kbEquations: (doc?: string, limit = 50) =>
    apiGet(`kb/equations?${new URLSearchParams(doc ? { doc } : {}).toString()}&limit=${limit}`),
  kbSymbols: (doc?: string, limit = 50) =>
    apiGet(`kb/symbols?${new URLSearchParams(doc ? { doc } : {}).toString()}&limit=${limit}`),
  kbDerivations: (doc?: string) =>
    apiGet(`kb/derivations${doc ? `?doc=${doc}` : ''}`),
  kbConcepts: (doc?: string) =>
    apiGet(`kb/concepts${doc ? `?doc=${doc}` : ''}`),
  kbIngestions: () => apiGet('kb/ingestions'),
  kbIngestion: (id: string) => apiGet(`kb/ingestions/${id}`),
  kbCreateSkill: (skill: string) => apiPost(`kb/skills/${encodeURIComponent(skill)}`, {}) as Promise<KbSkill>,
  kbDeleteSkill: (skill: string) => apiDelete(`kb/skills/${encodeURIComponent(skill)}`),
  kbSkillFiles: (skill: string) =>
    apiGet(`kb/skills/${encodeURIComponent(skill)}/files`) as Promise<{ skill: string; title: string; exists: boolean; files: KbSkillFile[] }>,
  kbDeleteFile: (skill: string, name: string) =>
    apiDelete(`kb/skills/${encodeURIComponent(skill)}/files/${encodeURIComponent(name)}`),
  kbUploadFile,
  kbEnrich: (model: string) => apiPost('kb/enrich', { model }),

  pdfAccount: () => apiGet('pdf/account') as Promise<PdfAccount>,
  pdfSaveKey: (key: string) => apiJson('pdf/key', { method: 'PUT', body: JSON.stringify({ key }) }) as Promise<{ key: PdfKeyStatus; balance: number; spend_per_hr: number }>,
  pdfRemoveKey: () => apiDelete('pdf/key') as Promise<{ key: PdfKeyStatus }>,
  pdfKill: () => apiPost('pdf/kill', {}) as Promise<PdfKillResult>,
  pdfPause: () => apiPost('pdf/pause', {}),
  pdfResume: () => apiPost('pdf/resume', {}),
  pdfJobs: () => apiGet('pdf/jobs') as Promise<{ jobs: PdfJob[] }>,
  pdfJob: (id: string) => apiGet(`pdf/jobs/${encodeURIComponent(id)}`) as Promise<PdfJobDetail>,
  pdfCreateJob: (body: { upload_id: string; file_name: string; skill?: string; images: boolean }) => apiPost('pdf/jobs', body) as Promise<PdfJob>,
  pdfConfirm: (id: string) => apiPost(`pdf/jobs/${encodeURIComponent(id)}/confirm`, {}) as Promise<PdfJob>,
  pdfDeleteJob: (id: string) => apiDelete(`pdf/jobs/${encodeURIComponent(id)}`),
  pdfZip: (id: string) => apiGet(`pdf/jobs/${encodeURIComponent(id)}/zip`) as Promise<{ url: string; expires_in: number }>,
  pdfCancel: (id: string) => apiPost(`pdf/jobs/${encodeURIComponent(id)}/cancel`, {}),
  pdfRetry: (id: string) => apiPost(`pdf/jobs/${encodeURIComponent(id)}/retry`, {}),
  pdfPreview: (id: string, cleaner: string) => apiGet(`pdf/jobs/${encodeURIComponent(id)}/preview?cleaner=${encodeURIComponent(cleaner)}`) as Promise<PdfPreview>,
  pdfIngest: (id: string, body: { skill: string; file_name: string; title?: string; cleaner: string; replace: boolean }) =>
    apiPost(`pdf/jobs/${encodeURIComponent(id)}/ingest`, body) as Promise<{ status: string; document_id: string; skill: string; file_name: string; title: string; nodes: number; replaced: boolean }>,
  handouts: () => apiGet('handouts') as Promise<{ handouts: Handout[]; web_search: boolean }>,
  handout: (id: string) => apiGet(`handouts/${encodeURIComponent(id)}`) as Promise<Handout>,
  createHandout: (body: HandoutRequest) => apiPost('handouts', body) as Promise<Handout>,
  deleteHandout: (id: string) => apiDelete(`handouts/${encodeURIComponent(id)}`),
  resumeHandout: (id: string) => apiPost(`handouts/${encodeURIComponent(id)}/resume`, {}) as Promise<Handout>,
  downloadHandoutMarkdown,
}

export type HandoutRequest = { exam: string; subject: string; focus?: string; skills?: string[]; count?: number; web?: boolean }
export type HandoutSource = { id?: string; doc: string; path?: string[]; label?: string | null; lines?: string; text?: string }
export type HandoutEntry = {
  n: number; title: string; topic?: string; kind?: 'equation' | 'rule' | 'factoid' | string
  latex?: string; description?: string; special_cases?: string
  sources?: HandoutSource[]; derivation_in_cite?: boolean
  /** fields the server's LaTeX check could not repair */
  latex_issues?: string[]
}
export type Handout = {
  id: string; exam: string; subject: string
  params: { focus?: string; skills?: string[]; count?: number; web?: boolean }
  status: 'queued' | 'running' | 'done' | 'error'; stage?: string | null; error?: string | null
  research?: { sources?: { url: string; title: string; site?: string }[]; most_asked?: { topic: string; weight?: string; note?: string }[]; note?: string } | null
  entries?: HandoutEntry[] | null; markdown?: string | null; n_entries?: number | null
  created_by?: string | null; created: number; updated: number
  log?: HandoutLogLine[] | null; resumable?: boolean | number
}
export type HandoutLogLine = { t: number; msg: string; level?: 'info' | 'stage' | 'warn' | 'error' }

/** Fetch the Markdown with the admin header and save it as a file. */
export async function downloadHandoutMarkdown(id: string) {
  const res = await fetch(`${BASE}/api/handouts/${encodeURIComponent(id)}/markdown`, { headers: adminHeaders() })
  await checkAdminExpired(res)
  if (!res.ok) throw new Error(res.status === 404 ? 'The handout is not ready yet.' : res.statusText)
  const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') || '')?.[1] || 'handout.md'
  const url = URL.createObjectURL(await res.blob())
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 2000)
}

/** Upload a file in chunks: each request stays below nginx's 1 MB default body limit. */
const UPLOAD_CHUNK = 512 * 1024

export async function kbUploadFile(skill: string, name: string, file: Blob, onProgress?: (fraction: number) => void) {
  const url = `${BASE}/api/kb/skills/${encodeURIComponent(skill)}/files/${encodeURIComponent(name)}`
  let offset = 0
  let result: any = null
  do {
    const chunk = file.slice(offset, offset + UPLOAD_CHUNK)
    const final = offset + chunk.size >= file.size
    const res = await fetch(`${url}?offset=${offset}${final ? '&final=true' : ''}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/octet-stream', ...adminHeaders() },
      body: chunk,
    })
    await checkAdminExpired(res)
    if (!res.ok) {
      let detail = res.status === 413 ? 'File chunk rejected by the server (too large).' : res.statusText
      try { detail = (await res.json()).detail || detail } catch (_) { /* keep */ }
      throw new Error(detail)
    }
    result = await res.json()
    offset += chunk.size
    onProgress?.(file.size ? offset / file.size : 1)
  } while (offset < file.size)
  return result as { status: string; file_name: string; size: number; doc_id: string; replaced: boolean }
}

export type PdfKeyStatus = { set: boolean; last4: string | null; updated: number | null }
export type PdfWarning = { code: string; level: string; message: string; action_label: string; auto: boolean }
export type PdfPod = { id: string; gpu: string; api: string | null; pps: number; seqs: number; cost_per_hr: number }
export type PdfAccount = {
  key: PdfKeyStatus
  worker_online: boolean
  status_at: number | null
  paused: boolean
  kill_pending: boolean
  status: {
    no_key?: boolean; balance?: number | null; spend_per_hr?: number | null; pps?: number | null; eta_min?: number | null
    warnings?: PdfWarning[]; pod?: PdfPod | null; spent_today?: number; other_pods?: { id: string; name?: string; costPerHr?: number }[]
  }
  live?: { balance: number; spend_per_hr: number; pods: { id: string; name?: string; costPerHr?: number; ours: boolean }[] }
  live_error?: string
}
export type PdfKillResult = { cancelled: number; terminated: string[]; still_billing: string[]; foreign: string[]; verified: boolean; note?: string; spend_per_hr?: number }
export type PdfJob = {
  id: string; file_name: string; pages: number; pages_done: number; skill: string | null; status: string; stage_detail: string | null
  est_usd: number | null; spent_usd: number; error: string | null; cancel_requested: number; created: number; updated: number
  options: Record<string, unknown>
  result: { pages?: number; headings?: number; flagged?: number; unrepaired?: number; spent_usd?: number; zip_ready?: boolean; archived_at?: number | null
    document_id?: string | null; kb_skill?: string | null; kb_file?: string | null; kb_title?: string | null; kb_cleaner?: string | null; ingested_at?: number | null } | null
}
export type PdfJobDetail = PdfJob & {
  chunks: { start: number; end: number; status: string; attempts: number; seconds: number | null }[]
  flags: { page: number; kind: string; detail: string; action: string | null }[]
  events: { at: number; msg: string }[]
}

export type PdfPreview = {
  cleaner: string; cleaners: string[]; outline: { level: number; title: string }[]
  stats: { pages: number; equations: number; display_equations: number; figures: number; chars: number; headings?: number; flagged?: number; unrepaired?: number }
  sample: string; suggested_file: string; suggested_title: string; skill: string | null; document_id: string | null
}

/** PDF upload for Books from PDF: 512 KB pieces through the bff (nginx's 1 MB body limit), then the job. */
export async function pdfUpload(file: File, onProgress?: (fraction: number) => void): Promise<string> {
  const start = await apiPost('pdf/uploads', { file_name: file.name, size: file.size }) as { upload_id: string; chunk_bytes: number }
  const step = start.chunk_bytes || UPLOAD_CHUNK
  let offset = 0
  while (offset < file.size) {
    const chunk = file.slice(offset, offset + step)
    const res = await fetch(`${BASE}/api/pdf/uploads/${start.upload_id}?offset=${offset}`, {
      method: 'PUT', headers: { 'Content-Type': 'application/octet-stream', ...adminHeaders() }, body: chunk,
    })
    await checkAdminExpired(res)
    if (!res.ok) {
      let detail = res.statusText
      try { detail = (await res.json()).detail || detail } catch (_) { /* keep */ }
      throw new Error(detail)
    }
    offset += chunk.size
    onProgress?.(offset / file.size)
  }
  return start.upload_id
}

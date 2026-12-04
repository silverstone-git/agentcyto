import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertTriangle, BookOpen, Check, ChevronDown, Download, FileScan, KeyRound, Library, Loader2, OctagonX, Pause, Play, RotateCcw, Trash2, Upload, X } from 'lucide-react'
import { api, pdfUpload, type KbSkill, type PdfAccount, type PdfJob, type PdfJobDetail, type PdfPreview } from '../../lib/api'

type Notify = (kind: 'ok' | 'err' | 'info', text: string) => void

const ACTIVE = new Set(['queued', 'claimed', 'starting', 'ocr', 'audit', 'repair', 'merge'])
const usd = (n: number | null | undefined, d = 2) => (n == null ? '—' : `$${n.toFixed(d)}`)

function ago(ts: number | null | undefined) {
  if (!ts) return 'never'
  const s = Math.max(0, Date.now() / 1000 - ts)
  if (s < 60) return `${Math.floor(s)} s ago`
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  return `${Math.floor(s / 3600)} h ago`
}

const MAX_MB = 300

/** Preview a finished book (outline, stats, sample) and add it to the Knowledge Bank. */
function BookIngestModal({ job, skills, notify, onClose, onDone }: {
  job: PdfJob; skills: KbSkill[]; notify: Notify; onClose: () => void; onDone: () => void
}) {
  const r = job.result ?? {}
  const [cleaner, setCleaner] = useState(r.kb_cleaner || 'generic')
  const [pv, setPv] = useState<PdfPreview | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [title, setTitle] = useState(r.kb_title || '')
  const [skill, setSkill] = useState(r.kb_skill || job.skill || '')
  const [file, setFile] = useState(r.kb_file || '')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let live = true
    setPv(null); setErr(null)
    api.pdfPreview(job.id, cleaner).then((p) => {
      if (!live) return
      setPv(p)
      setTitle((t) => t || p.suggested_title)
      setFile((f) => f || p.suggested_file)
      setSkill((s) => s || p.skill || '')
    }).catch((e) => { if (live) setErr((e as Error).message) })
    return () => { live = false }
  }, [job.id, cleaner])

  const submit = async () => {
    setBusy(true)
    const body = { skill, file_name: file.trim(), title: title.trim() || undefined, cleaner }
    try {
      let res
      try { res = await api.pdfIngest(job.id, { ...body, replace: false }) } catch (e) {
        const x = e as Error & { status?: number; detail?: { exists?: boolean; message?: string } }
        if (x.status !== 409 || !x.detail?.exists) throw e
        if (!window.confirm(x.detail.message || 'This file already exists. Replace it?')) return
        res = await api.pdfIngest(job.id, { ...body, replace: true })
      }
      notify('ok', `${res.replaced ? 'Replaced' : 'Added'} "${res.title}" in ${res.skill}/${res.file_name}: ${res.nodes.toLocaleString()} sections, doc ${res.document_id}.`)
      onDone()
    } catch (e) { notify('err', (e as Error).message) } finally { setBusy(false) }
  }

  const s = pv?.stats
  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={onClose}>
      <div className="card max-w-3xl w-full max-h-[85vh] overflow-auto p-5 space-y-3" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-2">
          <BookOpen className="w-4 h-4 text-ink-400" />
          <div className="flex-1 font-medium text-ink-100 truncate">{job.file_name}</div>
          <button onClick={onClose}><X className="w-4 h-4 text-ink-400" /></button>
        </div>
        {r.document_id && (
          <div className="text-xs text-emerald-400">In the Knowledge Bank as {r.kb_skill}/{r.kb_file} · doc {r.document_id}</div>
        )}
        {err ? <div className="text-sm text-red-400">{err}</div> : !pv ? (
          <div className="text-sm text-ink-500 flex items-center gap-2"><Loader2 className="w-4 h-4 animate-spin" /> Preparing preview…</div>
        ) : (
          <>
            <div className="text-xs text-ink-400">
              {s?.pages ?? '—'} pages · {(s?.chars ?? 0).toLocaleString()} characters · {s?.equations ?? 0} equations ({s?.display_equations ?? 0} display) · {s?.figures ?? 0} figures · {pv.outline.length} headings
              {(s?.flagged ?? 0) > 0 && <span className="text-amber-300"> · {s?.flagged} flagged pages{s?.unrepaired ? `, ${s.unrepaired} unrepaired` : ''}</span>}
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <div className="text-xs text-ink-500 mb-1">Outline</div>
                <div className="text-xs text-ink-300 max-h-64 overflow-auto rounded bg-surface-border/30 p-2 space-y-0.5">
                  {pv.outline.length === 0 ? <div className="text-ink-500">No headings found.</div> : pv.outline.map((h, i) => (
                    <div key={i} className="truncate" style={{ paddingLeft: `${(h.level - 1) * 12}px` }}>{h.title}</div>
                  ))}
                </div>
              </div>
              <div>
                <div className="text-xs text-ink-500 mb-1">Start of the cleaned text</div>
                <pre className="text-[11px] leading-relaxed text-ink-300 whitespace-pre-wrap max-h-64 overflow-auto rounded bg-surface-border/30 p-2">{pv.sample}</pre>
              </div>
            </div>
          </>
        )}
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="text-xs text-ink-500">Cleaner
            <select value={cleaner} onChange={(e) => setCleaner(e.target.value)} className="field text-sm w-full mt-1">
              {(pv?.cleaners ?? [cleaner]).map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </label>
          <label className="text-xs text-ink-500">Skill
            <select value={skill} onChange={(e) => setSkill(e.target.value)} className="field text-sm w-full mt-1">
              <option value="">Choose a skill…</option>
              {skills.map((k) => <option key={k.skill} value={k.skill}>{k.title}</option>)}
            </select>
          </label>
          <label className="text-xs text-ink-500">Display title
            <input value={title} onChange={(e) => setTitle(e.target.value)} maxLength={200} className="field text-sm w-full mt-1" />
          </label>
          <label className="text-xs text-ink-500">File name
            <input value={file} onChange={(e) => setFile(e.target.value)} className="field text-sm w-full mt-1 font-mono" />
          </label>
        </div>
        <div className="flex justify-end gap-2">
          <button className="btn-ghost text-sm" onClick={onClose}>Close</button>
          <button className="btn-primary text-sm inline-flex items-center gap-2" disabled={busy || !pv || !skill || !file.trim()} onClick={submit}>
            {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Library className="w-4 h-4" />}
            {busy ? 'Adding…' : r.document_id ? 'Update in Knowledge Bank' : 'Add to Knowledge Bank'}
          </button>
        </div>
      </div>
    </div>
  )
}

/** Books from PDF (Chandra OCR on RunPod): account + key, warnings, upload, jobs, ZIP, kill switch. */
export default function PdfBooksPanel({ skills, notify }: { skills: KbSkill[]; notify: Notify }) {
  const [open, setOpen] = useState(false)
  const [acct, setAcct] = useState<PdfAccount | null>(null)
  const [jobs, setJobs] = useState<PdfJob[]>([])
  const [unavailable, setUnavailable] = useState<string | null>(null)
  const [keyInput, setKeyInput] = useState('')
  const [editingKey, setEditingKey] = useState(false)
  const [busy, setBusy] = useState<string | null>(null)
  const [detail, setDetail] = useState<PdfJobDetail | null>(null)
  const [ingestJob, setIngestJob] = useState<PdfJob | null>(null)
  const [skill, setSkill] = useState('')
  const [images, setImages] = useState(true)
  const [uploads, setUploads] = useState<{ name: string; frac: number; err?: string }[]>([])
  const [dragging, setDragging] = useState(false)
  const picker = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    try {
      const [a, j] = await Promise.all([api.pdfAccount(), api.pdfJobs()])
      setAcct(a); setJobs(j.jobs); setUnavailable(null)
    } catch (e) { setUnavailable((e as Error).message) }
  }, [])

  const st = acct?.status ?? {}
  const live = acct?.live
  const rate = acct?.worker_online ? st.spend_per_hr : live?.spend_per_hr
  const balance = acct?.worker_online ? st.balance : live?.balance
  const ourPod = st.pod ?? null
  const billing = !!ourPod || (live?.pods ?? []).some((p) => p.ours)
  const active = jobs.some((j) => ACTIVE.has(j.status))

  useEffect(() => { if (open) load() }, [open, load])
  useEffect(() => {
    if (!open) return
    const t = setInterval(load, active || billing ? 3000 : 30000)
    return () => clearInterval(t)
  }, [open, active, billing, load])

  const act = async (name: string, fn: () => Promise<unknown>, ok?: string) => {
    setBusy(name)
    try { await fn(); if (ok) notify('ok', ok); await load() } catch (e) { notify('err', (e as Error).message) } finally { setBusy(null) }
  }

  const saveKey = () => act('key', async () => {
    await api.pdfSaveKey(keyInput.trim()); setKeyInput(''); setEditingKey(false)
  }, 'RunPod key saved.')

  const removeKey = () => {
    if (!window.confirm('Remove the RunPod key? Any of our pods are terminated first.')) return
    act('key', () => api.pdfRemoveKey(), 'RunPod key removed.')
  }

  const kill = () => {
    if (!window.confirm('Stop everything? This cancels all conversions and terminates every agentcyto GPU pod.')) return
    act('kill', async () => {
      const r = await api.pdfKill()
      if (r.verified) notify('ok', r.note || `Stopped. ${r.terminated.length} pod(s) terminated, nothing of ours is billing.`)
      else notify('err', `Still billing: ${r.still_billing.join(', ')}. Press again or check the RunPod console.`)
    })
  }

  const addFiles = async (files: FileList | File[]) => {
    const list = Array.from(files)
    for (const f of list) {
      if (!/\.pdf$/i.test(f.name)) { notify('err', `${f.name}: only PDF files.`); continue }
      if (f.size > MAX_MB * 1024 * 1024) { notify('err', `${f.name}: larger than ${MAX_MB} MB.`); continue }
      setUploads((u) => [...u, { name: f.name, frac: 0 }])
      const set = (patch: Partial<{ frac: number; err: string }>) => setUploads((u) => u.map((x) => (x.name === f.name ? { ...x, ...patch } : x)))
      try {
        const id = await pdfUpload(f, (frac) => set({ frac }))
        await api.pdfCreateJob({ upload_id: id, file_name: f.name, skill: skill || undefined, images })
        setUploads((u) => u.filter((x) => x.name !== f.name))
        notify('info', `${f.name} uploaded. The worker counts its pages and prices it before any GPU starts.`)
        await load()
      } catch (e) { set({ err: (e as Error).message }) }
    }
  }

  const download = async (id: string) => {
    try { const r = await api.pdfZip(id); window.location.href = r.url } catch (e) { notify('err', (e as Error).message) }
  }

  const removeJob = (j: PdfJob) => {
    if (!window.confirm(`Delete ${j.file_name} and its files (also the ZIP in storage)?`)) return
    act('job', () => api.pdfDeleteJob(j.id), 'Deleted.')
  }

  const openJob = async (id: string) => {
    try { setDetail(await api.pdfJob(id)) } catch (e) { notify('err', (e as Error).message) }
  }

  return (
    <div className="card overflow-hidden">
      <button onClick={() => setOpen(!open)} className="w-full flex items-center gap-3 px-5 py-4 text-left hover:bg-surface-border/30 transition-colors">
        <FileScan className="w-4 h-4 text-ink-500" />
        <div className="flex-1">
          <div className="text-sm font-medium text-ink-100 flex items-center gap-2">
            Books from PDF
            {billing && <span className="text-[11px] px-1.5 py-0.5 rounded bg-red-500/15 text-red-400">billing {usd(rate)}/h</span>}
          </div>
          <div className="text-xs text-ink-500">Turn PDF books into searchable Markdown with Chandra OCR on a RunPod GPU.</div>
        </div>
        <ChevronDown className={`w-4 h-4 text-ink-500 transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && (
        <div className="px-5 pb-5 space-y-4 border-t border-surface-border pt-4">
          {unavailable ? (
            <div className="text-sm text-ink-400">{unavailable}</div>
          ) : !acct ? (
            <div className="text-sm text-ink-500 flex items-center gap-2"><Loader2 className="w-4 h-4 animate-spin" /> Loading…</div>
          ) : (
            <>
              {/* account card */}
              <div className="grid gap-3 sm:grid-cols-3">
                <div className="rounded-lg border border-surface-border p-3">
                  <div className="text-xs text-ink-500">RunPod balance</div>
                  <div className="text-lg text-ink-100">{usd(balance)}</div>
                  <div className="text-xs text-ink-500">spending {usd(rate, 3)}/h · today {usd(st.spent_today)}</div>
                </div>
                <div className="rounded-lg border border-surface-border p-3">
                  <div className="text-xs text-ink-500">Worker</div>
                  <div className={`text-sm ${acct.worker_online ? 'text-emerald-400' : 'text-amber-400'}`}>
                    {acct.worker_online ? (acct.paused ? 'online · paused' : 'online') : 'offline'}
                  </div>
                  <div className="text-xs text-ink-500">last report {ago(acct.status_at)}</div>
                  {ourPod && <div className="text-xs text-ink-400 mt-1">pod {ourPod.id} · {ourPod.gpu} · {usd(ourPod.cost_per_hr)}/h</div>}
                </div>
                <div className="rounded-lg border border-surface-border p-3">
                  <div className="text-xs text-ink-500 flex items-center gap-1"><KeyRound className="w-3 h-3" /> API key</div>
                  {acct.key.set && !editingKey ? (
                    <>
                      <div className="text-sm text-ink-100 font-mono">rpa_••••{acct.key.last4}</div>
                      <div className="flex gap-3 mt-1 text-xs">
                        <button className="text-ink-300 hover:text-ink-100" onClick={() => setEditingKey(true)}>Replace</button>
                        <button className="text-red-400 hover:text-red-300" disabled={busy === 'key'} onClick={removeKey}>Remove</button>
                      </div>
                    </>
                  ) : (
                    <div className="flex gap-2 mt-1">
                      <input type="password" autoComplete="off" value={keyInput} onChange={(e) => setKeyInput(e.target.value)}
                        placeholder="rpa_…" className="field flex-1 min-w-0 text-sm" />
                      <button className="btn-primary text-xs px-2" disabled={busy === 'key' || keyInput.trim().length < 20} onClick={saveKey}>
                        {busy === 'key' ? <Loader2 className="w-3 h-3 animate-spin" /> : 'Save'}
                      </button>
                      {editingKey && <button className="text-xs text-ink-400" onClick={() => { setEditingKey(false); setKeyInput('') }}>Cancel</button>}
                    </div>
                  )}
                </div>
              </div>

              {acct.live_error && <div className="text-xs text-amber-400">RunPod: {acct.live_error}</div>}

              {/* warnings from the worker's monitor */}
              {(st.warnings ?? []).map((w) => (
                <div key={w.code} className={`flex gap-2 text-sm rounded-lg p-3 ${w.level === 'critical' ? 'bg-red-500/10 text-red-300' : 'bg-amber-500/10 text-amber-300'}`}>
                  <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
                  <div>{w.message} <span className="text-ink-400">→ {w.action_label}{w.auto ? ' (automatic)' : ''}</span></div>
                </div>
              ))}

              {/* pods on the account that aren't ours */}
              {(() => {
                const others = acct.worker_online ? (st.other_pods ?? []) : (live?.pods ?? []).filter((p) => !p.ours)
                return others.length ? (
                  <div className="text-xs text-ink-500">Other pods on this RunPod account (not ours, never touched): {others.map((p) => `${p.name || p.id} (${usd(p.costPerHr)}/h)`).join(', ')}</div>
                ) : null
              })()}

              {/* controls */}
              <div className="flex flex-wrap gap-2">
                <button onClick={kill} disabled={busy === 'kill'}
                  className="inline-flex items-center gap-2 px-3 py-2 rounded-lg bg-red-600 hover:bg-red-500 text-white text-sm font-medium">
                  {busy === 'kill' ? <Loader2 className="w-4 h-4 animate-spin" /> : <OctagonX className="w-4 h-4" />}
                  {busy === 'kill' ? 'Stopping and verifying…' : 'Stop everything'}
                </button>
                {acct.paused ? (
                  <button className="btn-ghost text-sm inline-flex items-center gap-1" disabled={!!busy} onClick={() => act('pause', api.pdfResume, 'Queue resumed.')}><Play className="w-4 h-4" /> Resume queue</button>
                ) : (
                  <button className="btn-ghost text-sm inline-flex items-center gap-1" disabled={!!busy} onClick={() => act('pause', api.pdfPause, 'Queue paused after the current chunk.')}><Pause className="w-4 h-4" /> Pause queue</button>
                )}
              </div>

              {/* upload */}
              <div
                onDragOver={(e) => { e.preventDefault(); setDragging(true) }}
                onDragLeave={() => setDragging(false)}
                onDrop={(e) => { e.preventDefault(); setDragging(false); addFiles(e.dataTransfer.files) }}
                className={`rounded-lg border-2 border-dashed p-4 transition-colors ${dragging ? 'border-brand-500 bg-brand-500/5' : 'border-surface-border'}`}>
                <div className="flex flex-wrap items-center gap-3">
                  <Upload className="w-5 h-5 text-ink-500" />
                  <div className="flex-1 min-w-[12rem] text-sm text-ink-300">
                    Drop PDF books here or <button className="text-brand-500 underline" onClick={() => picker.current?.click()}>choose files</button>
                    <div className="text-xs text-ink-500">Up to {MAX_MB} MB / 2,000 pages each. About $0.72 per 1,000 pages per hour on the default GPU; anything over $10 or 10 h waits for your confirmation.</div>
                  </div>
                  <select value={skill} onChange={(e) => setSkill(e.target.value)} className="field text-sm w-auto">
                    <option value="">Skill: decide later</option>
                    {skills.map((s) => <option key={s.skill} value={s.skill}>{s.title}</option>)}
                  </select>
                  <label className="text-xs text-ink-400 flex items-center gap-1">
                    <input type="checkbox" checked={images} onChange={(e) => setImages(e.target.checked)} /> keep images
                  </label>
                </div>
                <input ref={picker} type="file" accept="application/pdf,.pdf" multiple className="hidden"
                  onChange={(e) => { if (e.target.files) addFiles(e.target.files); e.target.value = '' }} />
                {uploads.map((u) => (
                  <div key={u.name} className="mt-2 text-xs">
                    <div className="flex justify-between text-ink-400"><span className="truncate">{u.name}</span><span>{u.err ? '' : `${Math.round(u.frac * 100)}%`}</span></div>
                    {u.err ? <div className="text-red-400">{u.err} <button className="underline" onClick={() => setUploads((x) => x.filter((y) => y.name !== u.name))}>dismiss</button></div>
                      : <div className="h-1 rounded bg-surface-border overflow-hidden"><div className="h-full bg-brand-500" style={{ width: `${u.frac * 100}%` }} /></div>}
                  </div>
                ))}
              </div>

              {/* jobs */}
              <div>
                <div className="text-xs uppercase tracking-wide text-ink-500 mb-2">Books</div>
                {jobs.length === 0 ? (
                  <div className="text-sm text-ink-500">No books yet.</div>
                ) : (
                  <div className="divide-y divide-surface-border rounded-lg border border-surface-border">
                    {jobs.map((j) => (
                      <div key={j.id} className="flex items-center gap-3 px-3 py-2 text-sm">
                        <button className="flex-1 min-w-0 text-left" onClick={() => openJob(j.id)}>
                          <div className="truncate text-ink-100">{j.file_name}</div>
                          <div className="text-xs text-ink-500">
                            {j.status} · {j.stage_detail || `${j.pages_done}/${j.pages} pages`} · est {usd(j.est_usd)} · spent {usd(j.spent_usd)}
                            {j.error && <span className="text-red-400"> · {j.error}</span>}
                          </div>
                          {j.result?.document_id && (
                            <div className="text-xs text-emerald-400 truncate">Knowledge Bank: {j.result.kb_skill}/{j.result.kb_file} · doc {j.result.document_id}</div>
                          )}
                          {ACTIVE.has(j.status) && j.pages > 0 && (
                            <div className="h-1 mt-1 rounded bg-surface-border overflow-hidden"><div className="h-full bg-brand-500" style={{ width: `${(100 * j.pages_done) / j.pages}%` }} /></div>
                          )}
                        </button>
                        {j.status === 'confirm' && (
                          <button title="Start (accept the estimate)" className="inline-flex items-center gap-1 text-xs px-2 py-1 rounded bg-brand-500/15 text-brand-500"
                            onClick={() => { if (window.confirm(`Start ${j.file_name}? Estimated ${usd(j.est_usd)} for ${j.pages} pages.`)) act('job', () => api.pdfConfirm(j.id), 'Confirmed.') }}>
                            <Check className="w-3 h-3" /> Confirm {usd(j.est_usd)}
                          </button>
                        )}
                        {(j.status === 'ready' || j.status === 'ingested') && (
                          <button title={j.status === 'ingested' ? 'Preview / update in Knowledge Bank' : 'Preview / add to Knowledge Bank'}
                            className="inline-flex items-center gap-1 text-xs px-2 py-1 rounded bg-brand-500/15 text-brand-500" onClick={() => setIngestJob(j)}>
                            <Library className="w-3 h-3" /> {j.status === 'ingested' ? 'In KB' : 'Add to KB'}
                          </button>
                        )}
                        {j.result?.zip_ready && (
                          <button title="Download ZIP" className="text-ink-400 hover:text-ink-100" onClick={() => download(j.id)}><Download className="w-4 h-4" /></button>
                        )}
                        {(ACTIVE.has(j.status) || j.status === 'confirm') && !j.cancel_requested && (
                          <button title="Cancel" className="text-ink-400 hover:text-red-400" onClick={() => act('job', () => api.pdfCancel(j.id), 'Cancelling…')}><X className="w-4 h-4" /></button>
                        )}
                        {(j.status === 'error' || j.status === 'cancelled') && (
                          <button title="Retry" className="text-ink-400 hover:text-ink-100" onClick={() => act('job', () => api.pdfRetry(j.id), 'Queued again.')}><RotateCcw className="w-4 h-4" /></button>
                        )}
                        {['ready', 'ingested', 'error', 'cancelled', 'confirm'].includes(j.status) && (
                          <button title="Delete" className="text-ink-500 hover:text-red-400" onClick={() => removeJob(j)}><Trash2 className="w-4 h-4" /></button>
                        )}
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      )}

      {detail && (
        <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center p-4" onClick={() => setDetail(null)}>
          <div className="card max-w-2xl w-full max-h-[80vh] overflow-auto p-5 space-y-3" onClick={(e) => e.stopPropagation()}>
            <div className="flex items-center gap-2">
              <div className="flex-1 font-medium text-ink-100 truncate">{detail.file_name}</div>
              <button onClick={() => setDetail(null)}><X className="w-4 h-4 text-ink-400" /></button>
            </div>
            <div className="text-xs text-ink-400">{detail.status} · {detail.pages_done}/{detail.pages} pages · spent {usd(detail.spent_usd)}</div>
            {detail.chunks.length > 0 && (
              <div className="text-xs text-ink-400">Chunks: {detail.chunks.map((c) => `p${c.start}-${c.end} ${c.status}${c.attempts > 1 ? ` ×${c.attempts}` : ''}`).join(' · ')}</div>
            )}
            {detail.flags.length > 0 && (
              <div className="text-xs text-amber-300">Flagged pages: {detail.flags.map((f) => `${f.page} ${f.kind}${f.action ? ` (${f.action})` : ''}`).join(', ')}</div>
            )}
            <pre className="text-[11px] leading-relaxed text-ink-300 whitespace-pre-wrap bg-surface-border/30 rounded p-2">
              {detail.events.map((e) => `${new Date(e.at * 1000).toLocaleTimeString()}  ${e.msg}`).join('\n') || 'No log lines yet.'}
            </pre>
          </div>
        </div>
      )}

      {ingestJob && (
        <BookIngestModal job={ingestJob} skills={skills} notify={notify} onClose={() => setIngestJob(null)}
          onDone={() => { setIngestJob(null); load() }} />
      )}
    </div>
  )
}

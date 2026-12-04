import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertTriangle, ChevronDown, Download, FileDown, FileText, Globe, Loader2, NotebookPen, RotateCcw, ScrollText, Sparkles, Trash2, X } from 'lucide-react'
import { api, type Handout, type HandoutLogLine, type KbSkill } from '../../lib/api'
import { PREFIX } from '../../lib/prefix'
import HandoutDocument, { fitFormulas } from './HandoutDocument'

const EXAMS = ['GATE Physics', 'CSIR NET Physical Sciences', 'TIFR GS Physics', 'JEST Physics', 'BARC OCES Physics', 'IIT JAM Physics']
const SUBJECTS = ['Quantum Mechanics', 'Classical Mechanics', 'Electromagnetic Theory', 'Thermodynamics & Statistical Mechanics',
  'Atomic & Molecular Physics', 'Condensed Matter Physics', 'Nuclear & Particle Physics', 'Electronics', 'Mathematical Physics']

function ago(ts: number) {
  const s = Math.max(0, Date.now() / 1000 - ts)
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return new Date(ts * 1000).toLocaleDateString()
}

// Opened in the SAME tab: the admin sign-in lives in this tab's sessionStorage, which a new tab
// (target=_blank + noreferrer) doesn't get, so a new tab answered "Admin sign-in required".
export function printUrl(id: string, auto = true) {
  return `${PREFIX}/admin/handouts/${encodeURIComponent(id)}/print${auto ? '?auto=1' : ''}`
}

export default function HandoutsPanel({ skills, notify }: { skills: KbSkill[]; notify: (kind: 'ok' | 'err' | 'info', text: string) => void }) {
  const [open, setOpen] = useState(true)
  const [list, setList] = useState<Handout[]>([])
  const [web, setWeb] = useState(true)
  const [webAvailable, setWebAvailable] = useState(true)
  const [exam, setExam] = useState(EXAMS[0])
  const [subject, setSubject] = useState(SUBJECTS[0])
  const [focus, setFocus] = useState('')
  const [count, setCount] = useState(30)
  const [useSkills, setUseSkills] = useState<string[]>([])
  const [busy, setBusy] = useState(false)
  const [viewing, setViewing] = useState<Handout | null>(null)
  const announced = useRef<Set<string>>(new Set())
  const [logOpen, setLogOpen] = useState<Record<string, boolean>>({})

  const load = useCallback(async () => {
    try {
      const r = await api.handouts()
      setList(r.handouts)
      setWebAvailable(r.web_search)
      return r.handouts
    } catch { return null }
  }, [])

  useEffect(() => { load() }, [load])
  const running = list.some((h) => h.status === 'queued' || h.status === 'running')
  useEffect(() => {
    const t = setInterval(async () => {
      const hs = await load()
      hs?.forEach((h) => {
        if ((h.status === 'done' || h.status === 'error') && Date.now() / 1000 - h.updated < 30 && !announced.current.has(h.id)) {
          announced.current.add(h.id)
          notify(h.status === 'done' ? 'ok' : 'err', h.status === 'done' ? `Handout ready: ${h.subject} (${h.exam}).` : `Handout failed: ${h.error || 'unknown error'}`)
        }
      })
    }, running ? 4000 : 30000)
    return () => clearInterval(t)
  }, [running, load, notify])

  const create = async () => {
    if (!exam.trim() || !subject.trim()) return
    setBusy(true)
    try {
      const h = await api.createHandout({ exam: exam.trim(), subject: subject.trim(), focus: focus.trim() || undefined,
        skills: useSkills.length ? useSkills : undefined, count, web: web && webAvailable })
      setList((l) => [h, ...l])
      notify('info', `Writing the ${subject} handout… this takes a few minutes.`)
      setFocus('')
    } catch (e) { notify('err', (e as Error).message) } finally { setBusy(false) }
  }

  const openViewer = async (id: string) => {
    try { setViewing(await api.handout(id)) } catch (e) { notify('err', (e as Error).message) }
  }

  const remove = async (h: Handout) => {
    if (!window.confirm(`Delete the ${h.subject} handout?`)) return
    try { await api.deleteHandout(h.id); setList((l) => l.filter((x) => x.id !== h.id)) } catch (e) { notify('err', (e as Error).message) }
  }

  const resume = async (h: Handout) => {
    try {
      const r = await api.resumeHandout(h.id)
      setList((l) => l.map((x) => (x.id === h.id ? { ...x, ...r } : x)))
      setLogOpen((o) => ({ ...o, [h.id]: true }))
      notify('info', `Resuming the ${h.subject} handout from its last finished step.`)
    } catch (e) { notify('err', (e as Error).message) }
  }

  const downloadMd = async (id: string) => {
    try { await api.downloadHandoutMarkdown(id) } catch (e) { notify('err', (e as Error).message) }
  }

  return (
    <div className="card overflow-hidden">
      <button onClick={() => setOpen(!open)} className="w-full flex items-center gap-3 px-5 py-4 text-left hover:bg-surface-border/30 transition-colors">
        <NotebookPen className="w-4 h-4 text-ink-500" />
        <div className="flex-1">
          <div className="text-sm font-medium text-ink-100">Exam handouts</div>
          <div className="text-xs text-ink-500">The most-asked formulas, rules and facts for an exam and subject, cited from your books. Export as PDF or Markdown.</div>
        </div>
        {running && <Loader2 className="w-4 h-4 animate-spin text-brand-500" />}
        <ChevronDown className={`w-4 h-4 text-ink-500 transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>
      {open && (
        <div className="border-t border-surface-border p-5 space-y-5 fade-in">
          <form onSubmit={(e) => { e.preventDefault(); create() }} className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <label className="block text-xs text-ink-500 mb-1.5" htmlFor="ho-exam">Exam</label>
              <input id="ho-exam" list="ho-exams" value={exam} onChange={(e) => setExam(e.target.value)} className="field" maxLength={120} />
              <datalist id="ho-exams">{EXAMS.map((x) => <option key={x} value={x} />)}</datalist>
            </div>
            <div>
              <label className="block text-xs text-ink-500 mb-1.5" htmlFor="ho-subject">Subject</label>
              <input id="ho-subject" list="ho-subjects" value={subject} onChange={(e) => setSubject(e.target.value)} className="field" maxLength={160} />
              <datalist id="ho-subjects">{SUBJECTS.map((x) => <option key={x} value={x} />)}</datalist>
            </div>
            <div className="md:col-span-2">
              <label className="block text-xs text-ink-500 mb-1.5" htmlFor="ho-focus">Syllabus subtopic <span className="text-ink-600">(optional)</span></label>
              <input id="ho-focus" value={focus} onChange={(e) => setFocus(e.target.value)} className="field" maxLength={300}
                placeholder="e.g. Angular momentum and spin, or Op-amp circuits" />
            </div>
            <div className="md:col-span-2 flex flex-wrap items-center gap-x-5 gap-y-3">
              <label className="flex items-center gap-2 text-xs text-ink-400">
                Entries
                <select value={count} onChange={(e) => setCount(Number(e.target.value))} className="field !w-auto !py-1.5">
                  {[15, 20, 25, 30, 40, 50].map((n) => <option key={n} value={n}>{n}</option>)}
                </select>
              </label>
              <label className={`flex items-center gap-2 text-xs ${webAvailable ? 'text-ink-400' : 'text-ink-600'}`} title={webAvailable ? '' : 'Web search is not configured on the server'}>
                <input type="checkbox" checked={web && webAvailable} disabled={!webAvailable} onChange={(e) => setWeb(e.target.checked)} />
                <Globe className="w-3.5 h-3.5" /> Research most-asked topics on the web
              </label>
              <div className="flex flex-wrap items-center gap-1.5 text-xs text-ink-500">
                Books:
                {skills.map((k) => {
                  const on = useSkills.includes(k.skill)
                  return (
                    <button type="button" key={k.skill} onClick={() => setUseSkills((s) => on ? s.filter((x) => x !== k.skill) : [...s, k.skill])}
                      className={`px-2.5 py-1 rounded-full border ${on ? 'border-brand-500/50 bg-brand-500/10 text-brand-500' : 'border-surface-border text-ink-400 hover:text-ink-100'}`}>
                      {k.title}
                    </button>
                  )
                })}
                {!useSkills.length && <span className="text-ink-600">(all)</span>}
              </div>
              <button type="submit" disabled={busy || !exam.trim() || !subject.trim()} className="btn-primary md:ml-auto">
                {busy ? <Loader2 className="w-4 h-4 animate-spin" /> : <Sparkles className="w-4 h-4" />} Generate handout
              </button>
            </div>
          </form>

          {list.length > 0 && (
            <ul className="space-y-2">
              {list.map((h) => (
                <li key={h.id} className="p-3 rounded-2xl border border-surface-border bg-surface-base/40">
                  <div className="flex items-start gap-3">
                    <div className="w-9 h-9 rounded-xl bg-surface-border text-ink-300 flex items-center justify-center shrink-0">
                      {h.status === 'running' || h.status === 'queued' ? <Loader2 className="w-4 h-4 animate-spin text-brand-500" />
                        : h.status === 'error' ? <AlertTriangle className="w-4 h-4 text-danger" /> : <FileText className="w-4 h-4" />}
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="text-sm font-medium text-ink-50 truncate">{h.subject}{h.params?.focus ? ` · ${h.params.focus}` : ''}</div>
                      <div className="text-[11px] text-ink-500 break-words">
                        {h.exam} · {h.status === 'done' ? `${h.n_entries ?? h.entries?.length ?? 0} entries` : h.status === 'error' ? <span className="text-danger">{h.error}</span> : h.stage} · {ago(h.created)}
                        {' · '}{h.params?.skills?.length ? `books: ${h.params.skills.join(', ')}` : 'books: all'}
                      </div>
                    </div>
                    <button type="button" onClick={() => remove(h)} className="btn-icon shrink-0" aria-label="Delete handout"><Trash2 className="w-4 h-4" /></button>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-1 sm:pl-12">
                    {h.status === 'done' && (<>
                      <button type="button" onClick={() => openViewer(h.id)} className="btn-ghost !px-3 !py-1.5 text-xs">View</button>
                      <a href={printUrl(h.id)} className="btn-ghost !px-3 !py-1.5 text-xs flex items-center gap-1"><FileDown className="w-3.5 h-3.5" /> PDF</a>
                      <button type="button" onClick={() => downloadMd(h.id)} className="btn-ghost !px-3 !py-1.5 text-xs flex items-center gap-1"><Download className="w-3.5 h-3.5" /> Markdown</button>
                    </>)}
                    {h.status === 'error' && !!h.resumable && (
                      <button type="button" onClick={() => resume(h)} className="btn-primary !px-3 !py-1.5 text-xs flex items-center gap-1"><RotateCcw className="w-3.5 h-3.5" /> Resume</button>
                    )}
                    <button type="button" onClick={() => setLogOpen((o) => ({ ...o, [h.id]: !(o[h.id] ?? isActive(h)) }))}
                      className="btn-ghost !px-3 !py-1.5 text-xs flex items-center gap-1">
                      <ScrollText className="w-3.5 h-3.5" /> {(logOpen[h.id] ?? isActive(h)) ? 'Hide log' : 'Log'}
                    </button>
                  </div>
                  {(logOpen[h.id] ?? isActive(h)) && <HandoutLog id={h.id} live={isActive(h)} />}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      {viewing && <Viewer h={viewing} onClose={() => setViewing(null)} onMarkdown={() => downloadMd(viewing.id)} />}
    </div>
  )
}

function Viewer({ h, onClose, onMarkdown }: { h: Handout; onClose: () => void; onMarkdown: () => void }) {
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose() }
    window.addEventListener('keydown', onKey)
    document.fonts.ready.then(() => ref.current && fitFormulas(ref.current))
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="fixed inset-0 z-50 flex flex-col bg-black/70 backdrop-blur-sm" onClick={onClose}>
      <div className="flex items-center gap-2 px-4 py-3 bg-surface-card border-b border-surface-border" onClick={(e) => e.stopPropagation()}>
        <div className="min-w-0 flex-1 text-sm font-medium text-ink-50 truncate">{h.subject} · {h.exam}</div>
        <a href={printUrl(h.id)} className="btn-primary !px-3 !py-1.5 text-xs flex items-center gap-1 shrink-0" aria-label="PDF"><FileDown className="w-3.5 h-3.5" /> PDF</a>
        <button type="button" onClick={onMarkdown} className="btn-ghost !px-3 !py-1.5 text-xs flex items-center gap-1 shrink-0" aria-label="Markdown"><Download className="w-3.5 h-3.5" /><span className="hidden sm:inline"> Markdown</span><span className="sm:hidden">MD</span></button>
        <button type="button" onClick={onClose} className="btn-icon shrink-0" aria-label="Close"><X className="w-4 h-4" /></button>
      </div>
      <div className="flex-1 overflow-y-auto ink-scroll p-3 md:p-8" onClick={(e) => e.stopPropagation()}>
        <div ref={ref} className="max-w-3xl mx-auto"><HandoutDocument h={h} /></div>
      </div>
    </div>
  )
}

const isActive = (h: Handout) => h.status === 'queued' || h.status === 'running'

/** The job's persisted progress log (stored in the DB, so it survives reloads and server restarts). */
function HandoutLog({ id, live }: { id: string; live: boolean }) {
  const [lines, setLines] = useState<HandoutLogLine[] | null>(null)
  const box = useRef<HTMLDivElement>(null)
  const stick = useRef(true)
  useEffect(() => {
    let stop = false
    const pull = async () => {
      try { const h = await api.handout(id); if (!stop) setLines(h.log || []) } catch { /* keep the last copy */ }
    }
    pull()
    const t = live ? setInterval(pull, 3000) : undefined
    return () => { stop = true; if (t) clearInterval(t) }
  }, [id, live])
  useEffect(() => {
    if (box.current && stick.current) box.current.scrollTop = box.current.scrollHeight
  }, [lines])
  const t0 = lines?.[0]?.t ?? 0
  const fmt = (t: number) => { const s = Math.round(t - t0); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}` }
  return (
    <div ref={box} onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 24 }}
      className="mt-2 max-h-72 overflow-y-auto ink-scroll rounded-xl bg-black/30 border border-surface-border p-2.5 font-mono text-[11px] leading-relaxed">
      {lines === null ? <div className="text-ink-500">Loading log…</div>
        : !lines.length ? <div className="text-ink-500">No log for this handout (made before logging existed).</div>
        : lines.map((l, i) => (
          <div key={i} className={`flex gap-2 ${l.level === 'error' ? 'text-danger' : l.level === 'warn' ? 'text-amber-400' : l.level === 'stage' ? 'text-ink-100 font-semibold' : 'text-ink-400'}`}>
            <span className="text-ink-600 shrink-0 tabular-nums" title={new Date(l.t * 1000).toLocaleString()}>{fmt(l.t)}</span>
            <span className="whitespace-pre-wrap break-words min-w-0">{l.msg}</span>
          </div>
        ))}
      {live && <div className="text-ink-600 flex items-center gap-1 mt-1"><Loader2 className="w-3 h-3 animate-spin" /> working…</div>}
    </div>
  )
}

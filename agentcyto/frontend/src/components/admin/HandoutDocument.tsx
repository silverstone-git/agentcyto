import katex from 'katex'
import 'katex/dist/katex.min.css'
import './handout.css'
import type { Handout, HandoutEntry, HandoutSource } from '../../lib/api'

// --------------------------------------------------------------------------- //
// Text helpers (entries are model-written: LaTeX formulas + plain text with a_b / x^2 notation)
// --------------------------------------------------------------------------- //

const esc = (s: unknown) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')

/** Render one formula. A bad formula is isolated: it shows as a red-outlined fallback, the rest still renders. */
function tex(src: string, display: boolean): string {
  try {
    return katex.renderToString(src, { displayMode: display, throwOnError: true, strict: 'ignore', output: 'html' })
  } catch (err) {
    const why = esc(String((err as Error)?.message || err).split('\n')[0])
    try {
      return `<span class="ho-bad" title="${why}">${katex.renderToString(src, { displayMode: display, throwOnError: false, strict: 'ignore', output: 'html' })}</span>`
    } catch {
      return `<code class="ho-bad" title="${why}">${esc(src)}</code>`
    }
  }
}

const RAW_TEX = /\\[a-zA-Z]+|\\[,;!{}]|[_^]\{/

/** Problems in one field: KaTeX parse errors, odd $, LaTeX left outside $…$ (it would print as raw text). */
export function fieldProblems(field: string, value: unknown): string[] {
  const s = String(value ?? '')
  if (!s.trim()) return []
  const out: string[] = []
  const tryTex = (src: string, display: boolean) => {
    try { katex.renderToString(src, { displayMode: display, throwOnError: true, strict: 'ignore' }) }
    catch (err) { out.push(String((err as Error)?.message || err).split('\n')[0]) }
  }
  if (field === 'latex') {
    splitTop(s.trim().replace(/^\$+|\$+$/g, '')).forEach((p) => tryTex(p, true))
    return out
  }
  if ((s.match(/\$/g) || []).length % 2) return ['odd number of $']
  for (const m of s.matchAll(/\$([^$]+)\$/g)) tryTex(m[1], false)
  const raw = RAW_TEX.exec(s.replace(/\$[^$]+\$/g, ' '))
  if (raw) out.push(`LaTeX outside $…$ ("${raw[0]}")`)
  return out
}

/** Every failing field in the handout, e.g. [{n: 3, field: 'description', msg: …}]. */
export function handoutProblems(entries: HandoutEntry[]) {
  const out: { n: number; field: string; msg: string }[] = []
  for (const e of entries) {
    for (const field of ['latex', 'title', 'description', 'special_cases'] as const) {
      for (const msg of fieldProblems(field, e[field])) out.push({ n: e.n, field, msg })
    }
  }
  return out
}

/** a_{bc} / a_b -> subscript, a^{bc} / a^b -> superscript, in already-escaped plain text. */
function scripts(t: string): string {
  let prev
  do {
    prev = t
    t = t.replace(/\^\{([^{}]*)\}/g, '<sup>$1</sup>').replace(/_\{([^{}]*)\}/g, '<sub>$1</sub>')
  } while (t !== prev)
  return t
    .replace(/\^(\(([^()]*)\))/g, '<sup>$2</sup>')
    .replace(/\^([−\-+]?(?:[\p{L}\p{N}∗*′∞]+(?:\.\d+)?)|[+−\-](?![\p{L}\p{N}]))/gu, '<sup>$1</sup>')
    .replace(/(?<=[\p{L}\p{N})⟩\]↑↓])_([A-Za-z0-9]+|[α-ωΑ-Ωµ])/gu, '<sub>$1</sub>')
}

/** Plain text with optional inline $…$ math. */
export function rich(s: unknown): string {
  return String(s ?? '')
    .split(/(\$[^$]+\$)/g)
    .map((p) => (/^\$[^$]+\$$/.test(p) ? tex(p.slice(1, -1), false)
      : RAW_TEX.test(p) ? `<span class="ho-bad" title="LaTeX outside $…$">${scripts(esc(p))}</span>` : scripts(esc(p))))
    .join('')
}

/** Split a long formula at top-level \quad / \qquad so the pieces can wrap across lines. */
function splitTop(src: string): string[] {
  const pieces: string[] = []
  let depth = 0
  let cur = ''
  for (let i = 0; i < src.length; ) {
    const c = src[i]
    if (c === '{') depth++
    if (c === '}') depth--
    if (depth === 0) {
      const m = /^[,;]?\s*\\(?:qquad|quad)\b\s*/.exec(src.slice(i))
      const lefts = (cur.match(/\\left\b/g) || []).length - (cur.match(/\\right\b/g) || []).length
      const envs = (cur.match(/\\begin\{/g) || []).length - (cur.match(/\\end\{/g) || []).length
      if (m && lefts === 0 && envs === 0) {
        if (cur.trim()) pieces.push(cur.trim())
        cur = ''
        i += m[0].length
        continue
      }
    }
    cur += c
    i++
  }
  if (cur.trim()) pieces.push(cur.trim().replace(/[,;]\s*$/, ''))
  return pieces
}

function dedupe(sources: HandoutSource[] = []) {
  const seen = new Set<string>()
  return sources.filter((s) => {
    const k = `${s.doc}|${(s.path || []).join('|')}|${s.label || ''}`
    if (seen.has(k)) return false
    seen.add(k)
    return true
  })
}

export function accentFor(subject: string): string {
  let h = 0
  for (const ch of subject) h = (h * 31 + ch.charCodeAt(0)) % 360
  return `hsl(${h} 62% 38%)`
}

// --------------------------------------------------------------------------- //
// Components
// --------------------------------------------------------------------------- //

function Entry({ e }: { e: HandoutEntry }) {
  const kind = ({ equation: 'Equation', rule: 'Rule', factoid: 'Fact' } as Record<string, string>)[e.kind || ''] || ''
  const latex = (e.latex || '').trim().replace(/^\$+|\$+$/g, '')
  const sources = dedupe(e.sources)
  return (
    <article className="ho-entry">
      <header>
        <span className="ho-num">{e.n}</span>
        <div className="ho-ht">
          <h2 dangerouslySetInnerHTML={{ __html: rich(e.title) }} />
          <div className="ho-meta">
            {e.topic && <span className="ho-chip">{e.topic}</span>}
            {kind && <span className="ho-chip ho-k">{kind}</span>}
          </div>
        </div>
      </header>
      {latex && (
        <div className="ho-eq">
          {splitTop(latex).map((p, i) => <span key={i} className="ho-piece" dangerouslySetInnerHTML={{ __html: tex(p, true) }} />)}
        </div>
      )}
      {e.description && <p className="ho-desc" dangerouslySetInnerHTML={{ __html: rich(e.description) }} />}
      {e.special_cases?.trim() && (
        <div className="ho-sc"><b>Special cases &amp; limits</b><p dangerouslySetInnerHTML={{ __html: rich(e.special_cases) }} /></div>
      )}
      {sources.length ? (
        <div className="ho-src">
          <b>Read further{e.derivation_in_cite ? ' · derivation' : ''}</b>
          <ul>
            {sources.map((s, i) => (
              <li key={i}>
                <span className="ho-book" dangerouslySetInnerHTML={{ __html: rich(s.doc) }} />
                {(s.path || []).filter(Boolean).length > 0 && <span dangerouslySetInnerHTML={{ __html: ' › ' + rich((s.path || []).filter(Boolean).join(' › ')) }} />}
                {s.label ? `, eq. (${s.label})` : ''}
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <div className="ho-src ho-none">Not yet covered by the Knowledge Bank textbooks.</div>
      )}
    </article>
  )
}

/** The handout as a printable "paper" (light theme regardless of the app theme). */
export default function HandoutDocument({ h }: { h: Handout }) {
  const entries = h.entries || []
  const cited = entries.filter((e) => (e.sources || []).length).length
  const topics = (h.research?.most_asked || []).filter((t) => t && t.topic)
  const sources = h.research?.sources || []
  const problems = handoutProblems(entries)
  return (
    <div className="ho-paper" style={{ ['--ho-a' as any]: accentFor(h.subject) }}>
      {problems.length > 0 && (
        <div className="ho-warn">
          <b>{problems.length} maths problem{problems.length > 1 ? 's' : ''} (outlined in red; not shown in print)</b>
          <ul>{problems.slice(0, 12).map((p, i) => <li key={i}>#{p.n} {p.field}: {p.msg}</li>)}</ul>
          {problems.length > 12 && <div>… and {problems.length - 12} more</div>}
        </div>
      )}
      <section className="ho-cover">
        <div className="ho-kicker">Exam handout · {h.exam}</div>
        <h1>{h.subject}</h1>
        {h.params?.focus && <div className="ho-focus">{h.params.focus}</div>}
        <p>
          The {entries.length} highest-yield formulas, rules and facts, ordered by how often past papers need them.
          Each entry gives the general form, with special cases folded in, and where to read the derivation.
        </p>
        <div className="ho-stats">
          <span><b>{entries.length}</b>entries</span>
          <span><b>{cited}</b>with textbook references</span>
        </div>
        {topics.length > 0 && (
          <div className="ho-topics">
            <b>Most-asked topics</b>
            <div>{topics.slice(0, 16).map((t, i) => <span key={i} className={`ho-tchip ho-w-${t.weight || 'medium'}`}>{t.topic}</span>)}</div>
          </div>
        )}
      </section>
      {entries.map((e) => <Entry key={e.n} e={e} />)}
      {sources.length > 0 && (
        <section className="ho-refs">
          <b>Research sources (most-asked topics)</b>
          <ol>{sources.map((s, i) => <li key={i}>{s.title || s.url} — <span className="ho-url">{s.url}</span></li>)}</ol>
        </section>
      )}
    </div>
  )
}

/** Shrink formula pieces that are still wider than their box (after fonts load). */
export function fitFormulas(root: ParentNode = document) {
  root.querySelectorAll<HTMLElement>('.ho-eq .ho-piece').forEach((p) => {
    p.style.fontSize = ''
    const box = (p.parentElement?.clientWidth || 0) - 12
    const w = p.scrollWidth
    if (box > 0 && w > box) p.style.fontSize = `${((box / w) * 100).toFixed(1)}%`
  })
}

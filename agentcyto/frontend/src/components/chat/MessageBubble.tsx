import { useRef, useState } from 'react'
import { Loader2, Reply, CornerUpLeft, Globe, ExternalLink, Copy, Check } from 'lucide-react'
import Markdown from './Markdown'

type MessageBubbleProps = {
  role: 'user' | 'assistant' | 'system'
  content: string
  model?: string
  meta?: { attempt?: number | null; streaming?: boolean }
  sources?: any[] // retrieval hits: [n] in the text refers to sources[n-1]
  onCite?: (n: number) => void
  onReply?: () => void
  images?: string[] // attached image URLs (user messages)
}

// Server wraps replies as: [In reply to my|the assistant's earlier message: "..."]\n\n<text>
const REPLY_RE = /^\[In reply to (my|the assistant's) earlier message: "([\s\S]*?)"\]\n\n([\s\S]*)$/

export function parseReply(content: string): { who: 'user' | 'assistant'; quote: string; body: string } | null {
  const m = content.match(REPLY_RE)
  if (!m) return null
  return { who: m[1] === 'my' ? 'user' : 'assistant', quote: m[2], body: m[3] }
}

export function QuoteChip({ who, quote, onClear }: { who: 'user' | 'assistant'; quote: string; onClear?: () => void }) {
  return (
    <div className="flex items-stretch gap-2 rounded-lg bg-black/25 overflow-hidden">
      <div className={`w-1 shrink-0 ${who === 'user' ? 'bg-brand-400' : 'bg-success'}`} />
      <div className="py-1.5 pr-2 min-w-0 flex-1">
        <div className={`text-[10px] font-semibold ${who === 'user' ? 'text-brand-400' : 'text-success'}`}>{who === 'user' ? 'You' : 'AI'}</div>
        <div className="text-xs text-ink-300 line-clamp-2 break-words">{quote}</div>
      </div>
      {onClear && (
        <button type="button" onClick={onClear} className="px-2 text-ink-400 hover:text-ink-100" aria-label="Cancel reply">✕</button>
      )}
    </div>
  )
}

export default function MessageBubble({ role, content, model, meta, sources = [], onCite, onReply, images = [] }: MessageBubbleProps) {
  const citations = sources.length
  const webHits = sources.filter((h) => h.kind === 'web' && h.url)
  const webSet = new Set<number>(webHits.map((h) => h.n))
  // Only list web pages the answer actually cited (all of them while streaming / if none cited).
  const cited = new Set<number>(Array.from(content.matchAll(/\[(\d{1,2})\]/g), (m) => parseInt(m[1], 10)))
  const shownWeb = webHits.some((h) => cited.has(h.n)) ? webHits.filter((h) => cited.has(h.n)) : webHits
  const isUser = role === 'user'
  const reply = isUser ? parseReply(content) : null
  const body = reply ? reply.body : content

  // Swipe right to reply. The gesture locks to a direction after a few px: it only becomes a swipe when
  // it runs within 30° of the x axis; anything steeper is a scroll and is ignored until the finger lifts.
  // Touches that start inside wide math / code / tables are left to scroll those horizontally.
  const start = useRef<{ x: number; y: number; lock: 'none' | 'swipe' | 'scroll' } | null>(null)
  const [dx, setDx] = useState(0)
  const onTouchStart = (e: React.TouchEvent) => {
    if (!onReply || e.touches.length !== 1) { start.current = null; return }
    const t = e.target as HTMLElement
    if (t.closest?.('.katex, .katex-display, pre, table, a, button')) { start.current = null; return }
    start.current = { x: e.touches[0].clientX, y: e.touches[0].clientY, lock: 'none' }
  }
  const onTouchMove = (e: React.TouchEvent) => {
    const s0 = start.current
    if (!s0 || s0.lock === 'scroll') return
    const mx = e.touches[0].clientX - s0.x
    const my = e.touches[0].clientY - s0.y
    if (s0.lock === 'none') {
      if (Math.hypot(mx, my) < 12) return
      // tan(30°) ≈ 0.577: steeper than 30° from horizontal, or leftwards → not a reply swipe
      s0.lock = mx > 0 && Math.abs(my) <= mx * 0.577 ? 'swipe' : 'scroll'
      if (s0.lock === 'scroll') return
      s0.x = e.touches[0].clientX // start counting from here, so the dead zone doesn't jump the bubble
    }
    setDx(Math.max(0, Math.min(e.touches[0].clientX - s0.x, 90)))
  }
  const onTouchEnd = () => {
    if (dx > 70) { onReply?.(); if (navigator.vibrate) navigator.vibrate(10) }
    setDx(0); start.current = null
  }

  // Copy the answer as Markdown (the raw text the model wrote, math and citations included).
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(body)
    } catch {
      const ta = document.createElement('textarea')
      ta.value = body; ta.style.position = 'fixed'; ta.style.opacity = '0'
      document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove()
    }
    setCopied(true); setTimeout(() => setCopied(false), 1500)
  }
  const canCopy = !!body && !meta?.streaming
  const copyBtn = (
    <button type="button" onClick={copy} title="Copy as Markdown" aria-label="Copy as Markdown"
      className="flex items-center gap-1 px-1.5 py-0.5 -my-0.5 rounded-md text-[10px] text-ink-500 hover:text-ink-100 hover:bg-surface-border">
      {copied ? <Check className="w-3.5 h-3.5 text-success" /> : <Copy className="w-3.5 h-3.5" />}
      <span>{copied ? 'Copied' : 'Copy'}</span>
    </button>
  )

  const bubbleClass = isUser
    ? 'bg-brand-600 text-white border-brand-600/30 rounded-tl-none rounded-tr-xl rounded-bl-xl rounded-br-xl'
    : 'bg-surface-card text-ink-50 border-surface-border rounded-tr-none rounded-tl-xl rounded-br-xl rounded-bl-xl'

  const metaItems: React.ReactNode[] = []
  if (model) metaItems.push(
    <span key="model" className="flex items-center gap-1"><span className="w-1.5 h-1.5 rounded-full bg-brand-500" /><span>{model}</span></span>
  )
  if (meta?.attempt != null) metaItems.push(
    <span key="attempt" className="flex items-center gap-1"><span className="w-1.5 h-1.5 rounded-full bg-ink-500" /><span>attempt {meta.attempt}</span></span>
  )
  if (meta?.streaming) metaItems.push(
    <span key="streaming" className="flex items-center gap-1 animate-pulse"><Loader2 className="w-3 h-3 text-brand-500 animate-spin" /><span className="text-brand-400">streaming…</span></span>
  )

  return (
    <div
      className={`group relative flex ${isUser ? 'justify-end' : 'justify-start'} mb-4`}
      onTouchStart={onTouchStart} onTouchMove={onTouchMove} onTouchEnd={onTouchEnd}
    >
      {dx > 8 && (
        <div className="absolute left-2 top-1/2 -translate-y-1/2 text-brand-400" style={{ opacity: Math.min(1, dx / 55), transform: `translateY(-50%) scale(${0.7 + Math.min(0.5, dx / 110)})` }}>
          <CornerUpLeft className="w-5 h-5" />
        </div>
      )}
      <div
        className={`relative max-w-[88%] md:max-w-[80%] px-4 py-3 rounded-2xl text-sm leading-relaxed shadow-glow border break-words ${bubbleClass}`}
        style={{ transform: `translateX(${dx}px)`, transition: dx ? 'none' : 'transform .2s ease' }}
      >
        {reply && <div className="mb-2"><QuoteChip who={reply.who} quote={reply.quote} /></div>}
        {images.length > 0 && (
          <div className={`mb-2 grid gap-1.5 ${images.length > 1 ? 'grid-cols-2' : 'grid-cols-1'}`}>
            {images.map((src, i) => (
              <a key={i} href={src} target="_blank" rel="noreferrer noopener" title="Open image">
                <img src={src} alt={`Attached image ${i + 1}`} loading="lazy"
                  className="block max-h-64 w-full rounded-lg object-cover bg-black/20" />
              </a>
            ))}
          </div>
        )}
        {isUser
          ? <div className="whitespace-pre-wrap">{body}</div>
          : <Markdown text={body} citations={citations} onCite={onCite} web={webSet} />}
        {!isUser && shownWeb.length > 0 && (
          <div className="mt-3 pt-2 border-t border-surface-border/50">
            <div className="flex items-center gap-1 text-[10px] uppercase tracking-wide text-ink-500 mb-1.5"><Globe className="w-3 h-3" /> Web sources</div>
            <div className="flex flex-wrap gap-1.5">
              {shownWeb.map((h) => (
                <a key={h.n} href={h.url} target="_blank" rel="noreferrer noopener" title={h.title || h.url}
                  className="inline-flex items-center gap-1.5 max-w-full sm:max-w-[18rem] pl-1 pr-2 py-0.5 rounded-full bg-success/10 border border-success/30 text-[11px] text-ink-200 hover:bg-success/20">
                  <span className="cite-chip cite-web !m-0 !cursor-pointer">{h.n}</span>
                  <span className="truncate"><span className="text-ink-400">{h.site}</span>{h.title ? ` · ${h.title}` : ''}</span>
                  <ExternalLink className="w-3 h-3 shrink-0 text-ink-500" />
                </a>
              ))}
            </div>
          </div>
        )}
        {!isUser && (meta || canCopy) && (
          <div className="mt-3 pt-2 border-t border-surface-border/50 flex items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-[10px] text-ink-600 min-w-0 flex-wrap">{metaItems}</div>
            {canCopy && copyBtn}
          </div>
        )}
        {onReply && (
          <button
            type="button" onClick={onReply} title="Reply"
            className={`hidden md:flex absolute top-1 ${isUser ? '-left-9' : '-right-9'} h-7 w-7 items-center justify-center rounded-full bg-surface-card border border-surface-border text-ink-300 opacity-0 group-hover:opacity-100 transition-opacity hover:text-ink-50`}
          >
            <Reply className="w-3.5 h-3.5" />
          </button>
        )}
      </div>
    </div>
  )
}

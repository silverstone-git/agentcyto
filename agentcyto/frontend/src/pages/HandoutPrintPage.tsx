import { useEffect, useState } from 'react'
import { useParams, useSearchParams } from 'react-router-dom'
import { api, type Handout } from '../lib/api'
import { PREFIX } from '../lib/prefix'
import HandoutDocument, { fitFormulas } from '../components/admin/HandoutDocument'

/** Bare page with only the handout, for the browser's "Save as PDF". Opened from the admin page. */
export default function HandoutPrintPage() {
  const { id = '' } = useParams()
  const [search] = useSearchParams()
  const [h, setH] = useState<Handout | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    document.documentElement.style.colorScheme = 'light'
    api.handout(id).then(setH).catch((e) => setError((e as Error).message))
  }, [id])

  useEffect(() => {
    if (!h) return
    document.title = `${h.subject} — ${h.exam} handout`
    let cancelled = false
    document.fonts.ready.then(() => {
      if (cancelled) return
      fitFormulas()
      if (search.get('auto') === '1') setTimeout(() => window.print(), 300)
    })
    return () => { cancelled = true }
  }, [h, search])

  const back = () => { if (window.history.length > 1) window.history.back(); else window.location.assign(`${PREFIX}/admin`) }
  if (error) return (
    <div style={{ padding: 24, fontFamily: 'sans-serif', lineHeight: 1.6 }}>
      Couldn't load the handout: {error}
      {/sign-in/i.test(error) && <div>Sign in on the <a href={`${PREFIX}/admin`}>admin page</a>, then press PDF again.</div>}
    </div>
  )
  if (!h) return <div style={{ padding: 24, fontFamily: 'sans-serif' }}>Loading…</div>
  return (
    <div className="ho-print-root">
      <div className="ho-print-bar" style={{ position: 'sticky', top: 0, zIndex: 5, display: 'flex', gap: 12, alignItems: 'center',
        justifyContent: 'center', flexWrap: 'wrap', padding: '10px 16px', background: '#1c1917', color: '#fafaf9', fontFamily: 'sans-serif', fontSize: 13 }}>
        <button type="button" onClick={back}
          style={{ background: 'transparent', color: '#fafaf9', border: '1px solid #57534e', borderRadius: 8, padding: '6px 12px', cursor: 'pointer' }}>
          ← Back
        </button>
        <span style={{ flex: '1 1 220px', minWidth: 0, textAlign: 'center' }}>Choose “Save as PDF” as the printer. Turn off headers and footers for a clean page.</span>
        <button type="button" onClick={() => window.print()}
          style={{ background: '#fafaf9', color: '#1c1917', border: 0, borderRadius: 8, padding: '6px 14px', fontWeight: 600, cursor: 'pointer' }}>
          Print / Save as PDF
        </button>
      </div>
      <div className="ho-print-wrap">
        <HandoutDocument h={h} />
      </div>
    </div>
  )
}

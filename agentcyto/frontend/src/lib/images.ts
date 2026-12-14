/** Images attached to a chat message: read, shrink, send as data URLs (BFF: bff/attachments.py).
 *
 * nginx in front of the BFF keeps its default 1 MB request limit, so every image is fitted into
 * MAX_DATA_URL characters (4 x 220 KB plus the text stays under it). Small images are sent as they are
 * (diagrams stay crisp); bigger ones are re-encoded as JPEG at <= 1568 px (what Claude uses anyway).
 */
export const MAX_IMAGES = 4
const MAX_DATA_URL = 220_000
const MAX_SIDE = 1568

const readAsDataUrl = (f: Blob) => new Promise<string>((resolve, reject) => {
  const r = new FileReader()
  r.onload = () => resolve(String(r.result))
  r.onerror = () => reject(r.error)
  r.readAsDataURL(f)
})

const loadImage = (url: string) => new Promise<HTMLImageElement>((resolve, reject) => {
  const i = new Image()
  i.onload = () => resolve(i)
  i.onerror = () => reject(new Error('could not read the image'))
  i.src = url
})

function encode(img: HTMLImageElement, side: number, quality: number): string {
  const k = Math.min(1, side / Math.max(img.naturalWidth, img.naturalHeight))
  const c = document.createElement('canvas')
  c.width = Math.max(1, Math.round(img.naturalWidth * k))
  c.height = Math.max(1, Math.round(img.naturalHeight * k))
  const ctx = c.getContext('2d')!
  ctx.fillStyle = '#fff' // transparent PNGs -> white, not black
  ctx.fillRect(0, 0, c.width, c.height)
  ctx.drawImage(img, 0, 0, c.width, c.height)
  return c.toDataURL('image/jpeg', quality)
}

/** A data URL for an image file that fits the request budget. */
export async function imageToDataUrl(file: File): Promise<string> {
  if (!/^image\/(png|jpeg|gif|webp)$/.test(file.type)) throw new Error(`${file.name || 'file'}: only PNG, JPEG, GIF and WebP images`)
  const url = await readAsDataUrl(file)
  const img = await loadImage(url)
  if (url.length <= MAX_DATA_URL && Math.max(img.naturalWidth, img.naturalHeight) <= MAX_SIDE) return url
  let side = MAX_SIDE
  for (let i = 0; i < 8; i++) {
    for (const q of [0.85, 0.72, 0.6]) {
      const out = encode(img, side, q)
      if (out.length <= MAX_DATA_URL) return out
    }
    side = Math.round(side * 0.8)
  }
  throw new Error(`${file.name || 'image'} is too detailed to send; crop it and try again`)
}

/** Image files from a paste or drop. */
export function imageFiles(list: DataTransfer | null): File[] {
  if (!list) return []
  return Array.from(list.files || []).filter((f) => f.type.startsWith('image/'))
}

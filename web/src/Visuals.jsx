/**
 * Safarnaama's imagery: destination photos (Wikimedia Commons, credited), the trip hero banner, photo trip cards and a
 * drifting strip of places for the home screen. Places without a photo get a warm gradient with a contour pattern
 * (in the personal space: a palette colour with the initial, like the personal space's cards).
 */
import { Info } from 'lucide-react'
import { useEffect, useState } from 'react'
import { PHOTOS } from './photos'
import { cardColour, usePersonal } from './skin'

export const photoFor = (name) => {
  const key = Object.keys(PHOTOS).find((k) => k.toLowerCase() === String(name ?? '').trim().toLowerCase())
  return key ? PHOTOS[key] : null
}

/** Licences a photo may carry to be shown here (with its credit): Creative Commons, public domain, Free Art. */
export const FREE_LICENCE = /\b(?:CC|Public domain|PD|FAL)\b/i

const found = new Map() // name → photo | null, for this visit
/** "File:Ubud_(4981).jpg" from an image URL, plain or a thumbnail (…/thumb/5/5d/Ubud_(4981).jpg/3840px-Ubud_(4981).jpg?…). */
export function commonsFile(src) {
  try {
    const parts = new URL(src).pathname.split('/').filter(Boolean)
    const at = parts.indexOf('thumb')
    const name = at >= 0 && parts.length > at + 3 ? parts[at + 3] : parts.at(-1)
    return name ? `File:${decodeURIComponent(name)}` : null
  } catch {
    return null
  }
}
const WIKI_IMAGE = /^https:\/\/(?:upload|thumb)\.wikimedia\.org\//
/** A photo for a place outside the bundled set: its Wikipedia article's lead image, credited from Wikimedia Commons.
 * Fetched by the browser (both APIs allow it), once per place per visit; nothing when there's no free image. */
export async function lookUpPhoto(name, fetcher = fetch) {
  const key = String(name ?? '').trim().toLowerCase()
  if (!key) return null
  if (found.has(key)) return found.get(key)
  let photo = null
  try {
    const page = await fetcher(`https://en.wikipedia.org/api/rest_v1/page/summary/${encodeURIComponent(String(name).trim().replace(/ /g, '_'))}`).then((r) => (r.ok ? r.json() : {}))
    const file = page.type === 'standard' ? commonsFile(page.originalimage?.source ?? page.thumbnail?.source) : null
    if (file) {
      const q = new URLSearchParams({ action: 'query', titles: file, prop: 'imageinfo', iiprop: 'url|extmetadata', iiurlwidth: '1280', format: 'json', origin: '*' })
      const info = await fetcher(`https://en.wikipedia.org/w/api.php?${q}`).then((r) => (r.ok ? r.json() : {}))
      const ii = Object.values(info.query?.pages ?? {})[0]?.imageinfo?.[0] ?? {}
      const licence = ii.extmetadata?.LicenseShortName?.value ?? ''
      const author = String(ii.extmetadata?.Artist?.value ?? '').replace(/<[^>]+>/g, '').trim()
      if (WIKI_IMAGE.test(ii.thumburl ?? '') && FREE_LICENCE.test(licence))
        photo = { src: ii.thumburl, landmark: page.title ?? name, author: author.slice(0, 80) || 'unknown', license: licence.slice(0, 40), source: ii.descriptionurl ?? '' }
    }
  } catch {
    return null // offline or blocked: the gradient stays, and the next visit tries again
  }
  found.set(key, photo)
  return photo
}

/** The bundled photo for a place, else one looked up (null while looking, or when there is none). */
export function usePlacePhoto(name) {
  const bundled = photoFor(name)
  const [looked, setLooked] = useState(null)
  useEffect(() => {
    if (bundled || !name) return undefined
    let alive = true
    void lookUpPhoto(name).then((p) => alive && setLooked(p))
    return () => {
      alive = false
    }
  }, [bundled, name])
  return bundled ?? (looked && looked.landmark ? looked : null)
}

/** Licence credit for a photo (required by CC BY / BY-SA): author, licence and a link to the source file. */
export function PhotoCredit({ photo, className = '' }) {
  const [open, setOpen] = useState(false)
  if (!photo) return null
  return (
    // -m-2: a 40 px target for a thumb around the same small 24 px circle, in the same place.
    <span className={`absolute z-10 -m-2 ${className}`}>
      <button
        type="button"
        aria-label={`Photo credit: ${photo.landmark}`}
        aria-expanded={open}
        onClick={(e) => (e.stopPropagation(), e.preventDefault(), setOpen((o) => !o))}
        className="group grid size-10 place-items-center rounded-full"
      >
        <span className="grid size-6 place-items-center rounded-full bg-black/35 text-[#fff]/85 backdrop-blur transition group-hover:bg-black/55 group-hover:text-[#fff]">
          <Info className="size-3.5" />
        </span>
      </button>
      {open && (
        <span className="absolute right-2 bottom-10 w-56 rounded-lg bg-black/80 p-2.5 text-left text-[11px] leading-snug text-[#fff]/90 shadow-xl backdrop-blur">
          {photo.landmark}. Photo: {photo.author}, {photo.license}, via{' '}
          <a href={photo.source} target="_blank" rel="noopener noreferrer" className="underline" onClick={(e) => e.stopPropagation()}>
            Wikimedia Commons
          </a>
          .
        </span>
      )}
    </span>
  )
}

/** A photo, or a warm gradient placeholder for places we have no picture of. */
export function PlaceImage({ name, className = '', eager = false }) {
  const photo = usePlacePhoto(name)
  const personal = usePersonal()
  if (!photo && personal)
    return (
      <div className={`relative grid size-full place-items-center ${className}`} style={cardColour(1)}>
        <span className="pc-head text-[clamp(28px,6vw,56px)] leading-none">{String(name ?? '?').trim()}</span>
      </div>
    )
  if (photo)
    return <img src={photo.src} alt={photo.landmark === name ? name : `${photo.landmark}, ${name}`} loading={eager ? 'eager' : 'lazy'} decoding="async" className={`size-full object-cover ${className}`} />
  return (
    <div className={`relative size-full bg-gradient-to-br from-amber-400 via-orange-500 to-rose-500 ${className}`}>
      <div className="absolute inset-0 opacity-25 [background:repeating-radial-gradient(circle_at_70%_40%,transparent_0_14px,rgb(255_255_255/0.5)_15px_16px)]" />
      <span className="pa-display absolute right-4 bottom-2 text-[64px] leading-none text-[#fff]/35">{String(name ?? '?').trim().charAt(0)}</span>
    </div>
  )
}

/** The big banner at the top of a trip: photo of the first destination, title in the travelogue serif. */
export function TripHero({ trip, chips, actions }) {
  const first = trip.destinations?.[0]?.name ?? trip.city?.name
  const photo = usePlacePhoto(first)
  const personal = usePersonal()
  if (personal) return <PersonalHero trip={trip} chips={chips} actions={actions} first={first} photo={photo} />
  return (
    <section className="relative overflow-hidden rounded-3xl bg-ink-900 shadow-[0_30px_60px_-30px_rgb(0_0_0/0.45)]">
      <div className="absolute inset-0">
        <PlaceImage name={first} eager />
        <div className="absolute inset-0 bg-[linear-gradient(to_top,rgb(0_0_0/0.78),rgb(0_0_0/0.35)_55%,rgb(0_0_0/0.1))]" />
      </div>
      <div className="relative flex min-h-[230px] flex-col justify-end p-5 text-[#fff] sm:min-h-[280px] sm:p-7">
        <div className="absolute top-4 right-4 flex flex-wrap justify-end gap-2 sm:top-5 sm:right-5">{actions}</div>
        <p className="text-[12px] font-medium tracking-wide text-[#fff]/75 uppercase">{(trip.destinations ?? []).map((d) => d.name).join(' → ')}</p>
        <h1 className="pa-display mt-1 max-w-3xl text-[34px] leading-[1.05] font-semibold sm:text-[46px]">{trip.title}</h1>
        {trip.summary && <p className="mt-2 max-w-2xl text-[14px] leading-snug text-[#fff]/80">{trip.summary}</p>}
        <div className="mt-3 flex flex-wrap gap-1.5">{chips}</div>
      </div>
      <PhotoCredit photo={photo} className="right-4 bottom-4" />
    </section>
  )
}

/** The trip hero in the personal space: a tilted colour card, the title in Oswald, the photo framed beside it. */
function PersonalHero({ trip, chips, actions, first, photo }) {
  return (
    <section className="pc-card relative grid gap-4 p-4 sm:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)] sm:gap-6 sm:p-6" style={{ ...cardColour(0), transform: 'rotate(-0.6deg)' }}>
      <div className="flex min-w-0 flex-col justify-end sm:py-2">
        <p className="pc-head text-[13px] tracking-[0.1em]">{(trip.destinations ?? []).map((d) => d.name).join(' → ')}</p>
        <h1 className="pc-head mt-1 text-[32px] leading-[0.95] sm:text-[48px]">{trip.title}</h1>
        {trip.summary && <p className="mt-2 max-w-2xl text-[14px] leading-snug font-medium opacity-85">{trip.summary}</p>}
        <div className="mt-3.5 flex flex-wrap gap-1.5">{chips}</div>
        <div className="mt-4 flex flex-wrap gap-2">{actions}</div>
      </div>
      <div className="relative order-first h-44 overflow-hidden rounded-[18px] sm:order-none sm:h-auto sm:min-h-[260px]">
        <PlaceImage name={first} eager />
        <PhotoCredit photo={photo} className="right-3 bottom-3" />
      </div>
    </section>
  )
}

/** Small frosted chip for the hero (readable on any photo); a plain pill on the personal space's colour card. */
export function HeroChip({ children, tone }) {
  const personal = usePersonal()
  if (personal) return <span className={`pc-chip ${tone ? 'ring-1 ring-current' : ''}`}>{children}</span>
  const tones = { good: 'bg-emerald-400/30 text-[#fff]', warn: 'bg-amber-400/30 text-[#fff]' }
  return <span className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[12px] font-medium backdrop-blur-md ${tones[tone] ?? 'bg-[#fff]/15 text-[#fff]'}`}>{children}</span>
}

/** Home screen: a slow strip of real places. Tap one to plan it. It pauses on hover, while you type in a form, and is
 * still with reduced motion. The list runs twice for a seamless loop; the second copy is hidden from screen readers. */
export function DestinationStrip({ onPick }) {
  const items = Object.entries(PHOTOS).slice(0, 18) // a mood strip, not the catalogue: every photo is credited below
  const personal = usePersonal()
  const tile = (name, i) => ({
    key: i,
    type: 'button',
    onClick: () => onPick?.(name),
    'aria-label': i < items.length ? `Plan a trip to ${name}` : undefined,
    'aria-hidden': i >= items.length || undefined,
    tabIndex: i >= items.length ? -1 : undefined,
  })
  if (personal)
    return (
      <div className="relative -mx-4 overflow-hidden py-4 [mask-image:linear-gradient(90deg,transparent,#000_8%,#000_92%,transparent)]">
        <div className="pa-drift flex w-max gap-5 py-2">
          {[...items, ...items].map(([name, p], i) => (
            <button {...tile(name, i)} className="pc-card m-0 w-32 shrink-0 cursor-pointer p-2 text-left sm:w-40" style={{ ...cardColour(i), transform: `rotate(${[-4, 3, -2, 4, -3][i % 5]}deg)` }}>
              <img src={p.src} alt="" loading="lazy" decoding="async" className="h-32 w-full rounded-[18px] object-cover sm:h-40" />
              <span className="pc-head block px-1 pt-1.5 pb-0.5 text-[14px] leading-tight">{name}</span>
            </button>
          ))}
        </div>
      </div>
    )
  return (
    <div className="relative -mx-4 overflow-hidden [mask-image:linear-gradient(90deg,transparent,#000_8%,#000_92%,transparent)]">
      <div className="pa-drift flex w-max gap-3 py-1">
        {[...items, ...items].map(([name, p], i) => (
          <button {...tile(name, i)} className="relative h-36 w-28 shrink-0 cursor-pointer overflow-hidden rounded-2xl text-left transition hover:brightness-110 sm:h-44 sm:w-36">
            <img src={p.src} alt="" loading="lazy" decoding="async" className="size-full object-cover" />
            <span className="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-2.5 pt-6 pb-2 text-[11.5px] leading-tight font-medium text-[#fff]">
              {name}
              <span className="block text-[10px] font-normal text-[#fff]/75">{p.landmark}</span>
            </span>
          </button>
        ))}
      </div>
    </div>
  )
}

/** All photo credits in one place (linked from the home screen). */
export function PhotoCredits() {
  return (
    <details className="text-[11.5px] text-ink-500">
      <summary className="cursor-pointer hover:text-ink-300">Photo credits</summary>
      <ul className="mt-2 grid gap-1 sm:grid-cols-2">
        {Object.entries(PHOTOS).map(([name, p]) => (
          <li key={name}>
            {name} ({p.landmark}): {p.author}, {p.license},{' '}
            <a className="underline hover:text-ink-300" href={p.source} target="_blank" rel="noopener noreferrer">source</a>
          </li>
        ))}
      </ul>
    </details>
  )
}

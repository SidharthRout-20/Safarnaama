/**
 * While Safarnaama works: the wait becomes part of the trip.
 *
 *   JourneyLoader – while the itinerary is planned (30–60 s): a plane flies the route from where you start to the
 *                   destination, moving with the planner's real progress; each finished step lands as a passport
 *                   stamp carrying its real result ("Jaipur, India", "20 activities across 3 days", "18/20 places
 *                   pinned"); and "pack while you wait": once the forecast is in, the trip's packing list drops into an
 *                   open suitcase, tap anything else you'll need and it flies in too (it goes onto the trip's packing
 *                   list when the trip opens: packingWithPicks), and when the plan is ready the bag shuts.
 *   CostDraft     – while the guide works out the costs: a receipt prints line by line, with placeholder bars where
 *                   the figures go (no number shows before the real ones arrive).
 *
 * Nothing here is invented: the stamps are the stream's own steps, the elapsed time is real, and when a plan takes
 * longer than usual it says why. Motion follows the reduced-motion setting (MotionConfig reducedMotion="user").
 */
import {
  Banknote, BatteryCharging, Bug, Check, CloudSun, Cookie, Footprints, GlassWater, Glasses, Hand, IdCard, Map as MapIcon, MapPin, MessageSquareText,
  Package, Pill, Plane, PlugZap, Route, ScrollText, ShieldCheck, Shirt, Snowflake, Sparkles, Sun, Ticket, Umbrella, UtensilsCrossed, Waves, Wind,
} from 'lucide-react'
import { AnimatePresence, motion, MotionConfig, useMotionValueEvent, useSpring } from 'motion/react'
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
import { cardColour } from './skin'

/** The planner's steps, in the order the server sends them (service.plan), as stamps. */
const STAMPS = [
  { id: 'understand', label: 'Request read', icon: MessageSquareText },
  { id: 'geocode', label: 'On the map', icon: MapPin },
  { id: 'weather', label: 'Forecast', icon: CloudSun },
  { id: 'plan', label: 'Itinerary drafted', icon: ScrollText },
  { id: 'map', label: 'Places pinned', icon: MapIcon },
  { id: 'meals', label: 'Meals', icon: UtensilsCrossed },
  { id: 'wellbeing', label: 'Routes timed', icon: Route },
]
const ORDER = STAMPS.map((s) => s.id)

// Things people forget, by the kind of place (the tags in choices.js: 'beaches', not 'beach') and whether the trip crosses a border.
const PACK = {
  always: ['Phone charger', 'Power bank', 'Personal medication', 'Some cash', 'ID and tickets'],
  beaches: ['Sunscreen', 'Swimwear', 'Flip-flops', 'Sunglasses'],
  hills: ['Warm jacket', 'Walking shoes', 'Lip balm', 'Thermals'],
  snow: ['Thermals', 'Gloves', 'Warm jacket'],
  spiritual: ['Clothes covering shoulders and knees', 'Socks for temples'],
  heritage: ['Comfortable walking shoes', 'A hat'],
  nature: ['Insect repellent', 'Refillable water bottle'],
  abroad: ['Passport and visa', 'Travel adapter', 'Travel insurance papers'],
}

/** Up to eight things worth remembering for this destination. */
export function packIdeas(dest) {
  const tags = dest?.tags ?? []
  const abroad = dest?.country && !/^india$/i.test(dest.country)
  const pool = [...(abroad ? PACK.abroad : []), ...tags.flatMap((t) => PACK[t] ?? []), ...PACK.always]
  return [...new Set(pool)].slice(0, 8)
}

/** Whether one packing item already covers another ("Sunscreen and hat" covers "Sunscreen"). */
const covers = (a, b) => {
  const [x, y] = [a.toLowerCase(), b.toLowerCase()]
  return x.includes(y) || y.includes(x)
}

/**
 * What the wait shows: `needs` is the trip's packing list from the forecast, length and party (the planner's `packing`
 * event), each with its reason (none for the essentials every trip gets); `extras` are the ideas for this kind of place
 * that it doesn't already cover, for the traveller to tap.
 */
export function packChoices(needs = [], ideas = []) {
  const listed = needs.filter((n) => n && typeof n.text === 'string').map((n) => ({ text: n.text, why: n.why && n.why !== 'always' ? String(n.why) : null }))
  return { needs: listed, extras: ideas.filter((i) => !listed.some((n) => covers(n.text, i))) }
}

/**
 * The trip's packing list with the traveller's picks in it: the server's list (forecast, length, party) first, then
 * each pick it doesn't already cover. Returns the checklists to save.
 */
export function packingWithPicks(checklists = [], picks = [], id = () => Math.random().toString(36).slice(2, 10)) {
  const lists = [...checklists]
  let i = lists.findIndex((c) => c.kind === 'packing')
  if (i < 0) {
    lists.unshift({ id: id(), title: 'Packing list', kind: 'packing', items: [] })
    i = 0
  }
  const add = picks.filter((p) => !lists[i].items.some((x) => covers(x.text, p)))
  lists[i] = { ...lists[i], items: [...lists[i].items, ...add.map((text) => ({ id: id(), text, done: false, why: 'You picked it while your trip was planned' }))] }
  return lists
}

function useElapsed(running) {
  const [s, setS] = useState(0)
  useEffect(() => {
    if (!running) return
    const t0 = Date.now()
    const id = window.setInterval(() => setS(Math.round((Date.now() - t0) / 1000)), 500)
    return () => window.clearInterval(id)
  }, [running])
  return s
}

/** The flight: a dashed route, the flown part drawn in, the plane on it. Progress 0–1, eased with a spring. */
function Flight({ progress, from, to }) {
  const path = useRef(null)
  const p = useSpring(0, { stiffness: 40, damping: 18 })
  const [at, setAt] = useState({ x: 40, y: 118, angle: -40 })
  useEffect(() => void p.set(Math.min(1, Math.max(0, progress))), [p, progress])
  useMotionValueEvent(p, 'change', (v) => {
    const el = path.current
    if (!el) return
    const len = el.getTotalLength()
    const a = el.getPointAtLength(len * v)
    const b = el.getPointAtLength(Math.min(len, len * v + 1))
    setAt({ x: a.x, y: a.y, angle: (Math.atan2(b.y - a.y, b.x - a.x) * 180) / Math.PI })
  })
  const d = 'M 40 118 C 170 6, 400 6, 520 100'
  return (
    <svg viewBox="0 0 560 150" className="h-auto w-full" role="img" aria-label={`Flying from ${from} to ${to}`}>
      <defs>
        <linearGradient id="sn-trail" x1="0" x2="1">
          <stop offset="0" stopColor="var(--pa-1)" />
          <stop offset="1" stopColor="var(--pa-3)" />
        </linearGradient>
      </defs>
      {[[90, 38, 0], [300, 22, 1], [440, 52, 2]].map(([x, y, i]) => (
        <g key={i} className="sn-cloud" style={{ animationDelay: `${i * -6}s` }} opacity="0.5">
          <ellipse cx={x} cy={y} rx="26" ry="9" fill="currentColor" opacity="0.12" />
          <ellipse cx={x + 14} cy={y - 6} rx="14" ry="8" fill="currentColor" opacity="0.12" />
        </g>
      ))}
      <path ref={path} d={d} fill="none" stroke="currentColor" strokeOpacity="0.22" strokeWidth="2" strokeDasharray="5 7" />
      <motion.path d={d} fill="none" stroke="url(#sn-trail)" strokeWidth="3.5" strokeLinecap="round" style={{ pathLength: p }} />
      <circle cx="40" cy="118" r="6" fill="currentColor" opacity="0.6" />
      <text x="40" y="142" textAnchor="middle" className="fill-current text-[12px] font-semibold opacity-70">{from}</text>
      <g transform="translate(520 100)">
        <circle r="14" fill="var(--pa-2)" opacity="0.18" className="sn-pulse" />
        <path d="M0 -16 C -8 -16 -12 -10 -12 -5 C -12 3 0 12 0 12 C 0 12 12 3 12 -5 C 12 -10 8 -16 0 -16 Z" fill="var(--pa-2)" transform="translate(0 -4)" />
        <circle cy="-9" r="4" fill="#fff" />
      </g>
      <text x="520" y="142" textAnchor="middle" className="fill-current text-[12px] font-semibold">{to}</text>
      <g transform={`translate(${at.x} ${at.y}) rotate(${at.angle + 45})`}>
        <circle r="15" fill="var(--color-ink-900, #fff)" opacity="0.9" />
        <Plane x="-9" y="-9" width="18" height="18" strokeWidth="2.2" />
      </g>
    </svg>
  )
}

function Stamp({ stamp, detail, i }) {
  const Icon = stamp.icon
  const tilt = [-4, 3, -2, 4, -3, 2, -1][i % 7]
  return (
    <motion.li
      initial={{ opacity: 0, scale: 1.7, rotate: tilt - 12 }}
      animate={{ opacity: 1, scale: 1, rotate: tilt }}
      transition={{ type: 'spring', stiffness: 520, damping: 16 }}
      className="sn-stamp rounded-xl px-3 py-2"
      style={cardColour(i)}
    >
      <p className="flex items-center gap-1.5 text-[10.5px] font-bold tracking-[0.14em] uppercase"><Icon className="size-3.5" /> {stamp.label}</p>
      <p className="mt-0.5 line-clamp-2 text-[12px] leading-snug font-medium opacity-90">{detail}</p>
    </motion.li>
  )
}

// Which icon a packing item gets in the bag (the first match wins; anything else is a parcel).
const ICONS = [
  [/sunglass/i, Glasses], [/umbrella|rain/i, Umbrella], [/sunscreen|\bhat\b/i, Sun], [/water bottle/i, GlassWater],
  [/power bank/i, BatteryCharging], [/charger|adapter/i, PlugZap], [/medic/i, Pill], [/snack|kids/i, Cookie],
  [/passport|\bid\b/i, IdCard], [/ticket|transfer/i, Ticket], [/insurance/i, ShieldCheck], [/cash/i, Banknote],
  [/swim/i, Waves], [/shoe|flip-flop|socks/i, Footprints], [/glove/i, Hand], [/warm|thermal|jacket/i, Snowflake],
  [/mask/i, Wind], [/insect|repellent/i, Bug], [/clothes/i, Shirt], [/lip balm/i, Sparkles],
]
export const packIcon = (text) => ICONS.find(([re]) => re.test(text))?.[1] ?? Package

/**
 * What goes in the bag: the trip's own list (from the forecast) first, then the traveller's picks that it doesn't
 * already cover, the way the trip's packing list will hold them (packingWithPicks).
 */
export function bagContents(needs = [], packed = []) {
  const listed = needs.map((n) => ({ text: n.text, why: n.why, mine: false }))
  return [...listed, ...packed.filter((p) => !listed.some((n) => covers(n.text, p))).map((text) => ({ text, mine: true }))]
}

// The case holds 3 rows of 5 tiles (40 px, 44 px apart so each keeps its whole touch area); under 360 px wide, 3 rows of 4.
const NARROW = '(max-width: 359px)'
const watchNarrow = (fn) => {
  const m = window.matchMedia(NARROW)
  m.addEventListener('change', fn)
  return () => m.removeEventListener('change', fn)
}
const useNarrow = () => useSyncExternalStore(watchNarrow, () => window.matchMedia(NARROW).matches, () => false)
const TILT = [-6, 4, -3, 7, -5, 3, -7, 5, -2, 6, -4, 2, -6, 4, -3]
// When the plan is ready the bag shuts: the lid swings over (about 0.6 s), the zip runs round, and the "Packed" stamp
// has landed by about 1.0 s. The planner opens the trip no sooner than BAG_SHUT_MS after the plan is ready, so the stamp
// is seen before the page changes (afterBagShuts).
const SHUT = { zip: 0.4, zipFor: 0.65, pull: 1.0, stamp: 0.7 }
export const BAG_SHUT_MS = 1700

/** Resolves once `work` has finished and the bag has had BAG_SHUT_MS to shut, whichever is later. */
export const afterBagShuts = (work, ms = BAG_SHUT_MS) =>
  Promise.all([Promise.resolve(work).catch(() => null), new Promise((r) => setTimeout(r, ms))]).then(([v]) => v)

const SHELL = { background: 'linear-gradient(135deg, var(--pa-1), var(--pa-2) 55%, var(--pa-3))' }
const LINING = { background: 'color-mix(in oklab, var(--pa-2) 9%, var(--color-ink-950, #0b0d14))' }

/**
 * The suitcase, open while the trip is planned: the trip's list drops in as tiles once the forecast is in, and a tapped
 * idea flies from its chip into the bag (a shared layout animation; tap it again to take it out). When the plan is
 * ready the lid swings shut, the zip runs round and a "Packed" stamp lands. The tag carries the destination and how
 * full the bag is.
 */
function Suitcase({ items, closed, to, onTakeOut }) {
  const cols = useNarrow() ? 4 : 5
  const SLOTS = cols * 3
  const over = items.length > SLOTS
  const shown = over ? items.slice(0, SLOTS - 1) : items
  const place = String(to ?? '').split(',')[0].trim()
  const W = cols * 44 + 28, H = 158 // 5 px of shell and 11 px of lining round the tiles
  return (
    <div className="relative mx-auto select-none pt-[86px] pb-20" style={{ width: W, perspective: '900px', perspectiveOrigin: '50% 30%' }}>
      {/* once the lid is shut, where it stood: a passport stamp */}
      <AnimatePresence>
        {closed && (
          <motion.div initial={{ opacity: 0, scale: 1.8, rotate: -18 }} animate={{ opacity: 1, scale: 1, rotate: -5 }} transition={{ type: 'spring', stiffness: 480, damping: 15, delay: SHUT.stamp }}
            className="sn-stamp absolute inset-x-8 top-3 rounded-xl px-3 py-2 text-center" style={cardColour(2)}>
            <p className="flex items-center justify-center gap-1.5 text-[10.5px] font-bold tracking-[0.14em] uppercase"><Check className="size-3.5" /> Packed</p>
            <p className="mt-0.5 text-[12px] font-medium opacity-90">{items.length} thing{items.length === 1 ? '' : 's'}{place ? ` for ${place}` : ''}</p>
          </motion.div>
        )}
      </AnimatePresence>
      <div className="relative" style={{ height: H, transformStyle: 'preserve-3d' }}>
        {/* the base: a shell rim round the lining, the tiles inside */}
        <div className="absolute inset-0 rounded-[18px] p-[5px] shadow-lg shadow-black/20" style={SHELL}>
          <div className="relative h-full rounded-[14px]" style={LINING}>
            <ul className="relative grid content-start gap-1 p-[11px]" style={{ gridTemplateColumns: `repeat(${cols}, 40px)` }} aria-label="In your bag">
              <AnimatePresence initial={false}>
                {shown.map((item, i) => {
                  const Icon = packIcon(item.text)
                  const tile = 'grid size-10 place-items-center rounded-lg shadow-sm shadow-black/20'
                  return item.mine ? (
                    <motion.li key={item.text} layoutId={`pack-${item.text}`} style={{ rotate: TILT[i % TILT.length] }}>
                      <button type="button" onClick={() => onTakeOut(item.text)} disabled={closed} aria-label={`Take ${item.text} out`} title={`${item.text} (tap to take it out)`}
                        className={`${tile} tap ring-2 ring-white/70 ring-offset-1 ring-offset-transparent`} style={cardColour(i)}>
                        <Icon className="size-[18px]" aria-hidden />
                      </button>
                    </motion.li>
                  ) : (
                    <motion.li key={item.text} title={item.why ? `${item.text}: ${item.why}` : item.text}
                      initial={{ opacity: 0, y: -46, scale: 1.25, rotate: TILT[i % TILT.length] - 30 }} animate={{ opacity: 1, y: 0, scale: 1, rotate: TILT[i % TILT.length] }}
                      exit={{ opacity: 0, scale: 0.6 }} transition={{ type: 'spring', stiffness: 380, damping: 17, delay: Math.min(i, 8) * 0.09 }}
                      className={tile} style={cardColour(i)}>
                      <Icon className="size-[18px]" aria-hidden />
                      <span className="sr-only">{item.text}</span>
                    </motion.li>
                  )
                })}
                {over && <li key="more" className="grid size-10 place-items-center rounded-lg border border-dashed border-white/25 text-[12px] font-semibold text-white">+{items.length - shown.length}</li>}
              </AnimatePresence>
            </ul>
            {!items.length && <p className="absolute inset-0 grid place-items-center text-[12px] text-ink-400">Your bag is open</p>}
          </div>
        </div>
        {/* the lid, hinged on the base's top edge: propped open, then it swings over and shuts */}
        <motion.div className="absolute inset-x-0 bottom-full origin-bottom" style={{ height: H, transformStyle: 'preserve-3d' }}
          initial={false} animate={{ rotateX: closed ? -180 : 56 }} transition={{ type: 'spring', stiffness: 80, damping: 14 }} aria-hidden>
          <div className="absolute inset-0 rounded-[18px] p-[5px]" style={{ ...SHELL, backfaceVisibility: 'hidden' }}>
            <div className="relative h-full rounded-[14px]" style={LINING}>
              <div className="absolute inset-x-4 top-4 bottom-8 rounded-xl border-2 border-dashed border-white/15 bg-[repeating-linear-gradient(45deg,transparent_0_6px,rgb(255_255_255/0.04)_6px_7px)]" />
              <p className="absolute inset-x-0 bottom-2 text-center text-[10px] font-bold tracking-[0.2em] text-white/40 uppercase">{place ? `Packing for ${place}` : 'Packing'}</p>
            </div>
          </div>
          <div className="absolute inset-0 overflow-hidden rounded-[18px]" style={{ ...SHELL, backfaceVisibility: 'hidden', transform: 'rotateX(180deg)' }}>
            {[0.22, 0.4, 0.6, 0.78].map((x) => <span key={x} className="absolute inset-y-3 w-[3px] rounded-full" style={{ left: `${x * 100}%`, background: 'rgb(0 0 0 / 0.1)' }} />)}
            <span className="absolute inset-x-0 top-0 h-1/2" style={{ background: 'linear-gradient(to bottom, rgb(255 255 255 / 0.28), transparent)' }} />
          </div>
        </motion.div>
        {/* the zip, once it's shut */}
        {closed && (
          <svg viewBox={`0 0 ${W} ${H}`} className="pointer-events-none absolute inset-0" aria-hidden>
            <motion.rect x="9" y="9" width={W - 18} height={H - 18} rx="16" fill="none" stroke="white" strokeOpacity="0.85" strokeWidth="2.5" strokeDasharray="1 4" strokeLinecap="round"
              initial={{ pathLength: 0 }} animate={{ pathLength: 1 }} transition={{ duration: SHUT.zipFor, delay: SHUT.zip, ease: 'easeInOut' }} />
            <motion.g initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: SHUT.pull }}>
              <rect x={W / 2 - 4} y="2" width="8" height="15" rx="3" fill="white" />
              <circle cx={W / 2} cy="13" r="1.6" fill="var(--pa-3)" />
            </motion.g>
          </svg>
        )}
      </div>
      {/* the handle, and the tag swinging from it */}
      <span className="absolute left-1/2 h-4 w-16 -translate-x-1/2 rounded-b-xl border-[5px] border-t-0" style={{ top: 86 + H, borderColor: 'var(--pa-3)' }} aria-hidden />
      <motion.div className="absolute origin-top" style={{ top: 86 + H + 12, left: 'calc(50% - 30px)' }}
        animate={{ rotate: closed ? [0, 14, -9, 5, 0] : [-4, 4] }} transition={closed ? { duration: 1.4, delay: 0.3 } : { duration: 2.4, repeat: Infinity, repeatType: 'mirror', ease: 'easeInOut' }}>
        <span className="mx-auto block h-2.5 w-0.5 rounded-full opacity-70" style={{ background: 'var(--pa-3)' }} aria-hidden />
        <div className="w-[104px] rounded-md px-2 py-1.5 shadow-md shadow-black/20" style={cardColour(0)}>
          <p className="truncate text-[11px] font-black tracking-[0.12em] uppercase">{place || 'Your trip'}</p>
          <div className="mt-1 h-1 overflow-hidden rounded-full bg-black/15" role="meter" aria-label="How full the bag is" aria-valuemin={0} aria-valuemax={SLOTS} aria-valuenow={Math.min(items.length, SLOTS)}>
            <motion.div className="h-full rounded-full bg-current" initial={false} animate={{ width: `${Math.min(1, items.length / SLOTS) * 100}%` }} transition={{ type: 'spring', stiffness: 120, damping: 20 }} />
          </div>
          <p className="mt-0.5 text-[10px] font-semibold opacity-80 tabular-nums">{items.length ? `${items.length} packed` : 'empty'}</p>
        </div>
      </motion.div>
    </div>
  )
}

/**
 * The packing list as the planner works it out: once the forecast is in, what the trip needs drops into the suitcase
 * and is listed with the reason ("lows of 10°C or less"). Tap anything else you'll need: it flies into the bag and goes
 * onto the packing list. When the plan is ready the bag shuts.
 */
function PackWhileYouWait({ needs: given, ideas, packed, setPacked, to, closed }) {
  const toggle = (item) => setPacked((p) => (p.includes(item) ? p.filter((x) => x !== item) : [...p, item]))
  const { needs, extras } = packChoices(given, ideas)
  const reasoned = needs.filter((n) => n.why)
  const basics = needs.filter((n) => !n.why)
  const left = extras.filter((x) => !packed.includes(x))
  return (
    <div className="rounded-2xl border border-white/[0.07] p-4">
      <p className="text-[13.5px] font-semibold text-white">Pack while you wait</p>
      <p className="text-[12px] text-ink-400">
        {closed ? 'All packed: everything in the bag is on this trip’s packing list.'
          : needs.length ? 'Your packing list, from the forecast and who’s going. Tap anything else you’ll need.' : 'Tap what you’ll need; it goes onto this trip’s packing list.'}
      </p>
      <div className="mt-3 grid gap-x-6 gap-y-4 sm:grid-cols-[auto_minmax(0,1fr)] sm:items-start">
        <Suitcase items={bagContents(needs, packed)} closed={closed} to={to} onTakeOut={toggle} />
        <div className="min-w-0 space-y-3">
          {needs.length > 0 && (
            <ul className="grid gap-1.5" aria-label="On your packing list">
              {reasoned.map((n, i) => {
                const Icon = packIcon(n.text)
                return (
                  <motion.li key={n.text} initial={{ opacity: 0, x: -8 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: i * 0.09 }}
                    className="flex items-start gap-2.5 rounded-xl bg-white/[0.04] px-3 py-2">
                    <span className="mt-0.5 grid size-6 shrink-0 place-items-center rounded-md" style={cardColour(i)} aria-hidden><Icon className="size-3.5" /></span>
                    <span className="min-w-0 text-[12.5px] leading-snug text-white">{n.text}<span className="block text-[11.5px] text-ink-400">{n.why}</span></span>
                  </motion.li>
                )
              })}
              {basics.length > 0 && (
                <motion.li initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: reasoned.length * 0.09 }}
                  className="flex items-start gap-2 px-3 py-1 text-[11.5px] leading-snug text-ink-400">
                  <Check className="mt-0.5 size-3.5 shrink-0" aria-hidden /> <span>And the essentials: {basics.map((n) => n.text).join(', ')}</span>
                </motion.li>
              )}
            </ul>
          )}
          {!closed && extras.length > 0 && (
            <div>
              <p className="mb-1.5 text-[11.5px] font-semibold text-ink-400">{left.length ? 'Add to your bag' : 'All in the bag. Nice.'}</p>
              <ul className="flex flex-wrap gap-x-1.5 gap-y-2">
                {left.map((item) => {
                  const Icon = packIcon(item)
                  return (
                    <motion.li key={item} layoutId={`pack-${item}`}>
                      <button type="button" onClick={() => toggle(item)} className="chip"><Icon className="size-3.5" aria-hidden /> {item}</button>
                    </motion.li>
                  )
                })}
              </ul>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

/** The planning wait: the flight, the stamps, the suitcase, and honest timing. */
export function JourneyLoader({ steps, busy, failed = false, title, from, to, subtitle, ideas = [], needs = [], packed = [], setPacked }) {
  const elapsed = useElapsed(busy)
  const done = useMemo(() => steps.filter((s) => s.done && ORDER.includes(s.name)), [steps])
  // Between steps the plane keeps creeping toward the next stamp, so it never looks stuck on a slow step.
  const sinceLast = useSinceChange(done.length, busy)
  const creep = busy ? (1 - Math.exp(-sinceLast / 14)) * 0.85 : 1
  const progress = Math.min(1, (done.length + (done.length < ORDER.length ? creep : 0)) / ORDER.length)
  const latest = done.at(-1)
  // Every step is in and the plan is ready: the suitcase shuts (not when planning failed).
  const ready = !busy && !failed && done.length === ORDER.length
  // Once the place is on the map, the route ends where the trip really goes ("Pakistan" → "Islamabad").
  const placed = (done.find((s) => s.name === 'geocode')?.detail ?? '').split(/[,(;]/)[0].trim()
  // Planning takes a minute or two: bring the progress into view as it starts (the Plan button is further down).
  const box = useRef(null)
  useEffect(() => {
    box.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [])
  return (
    <MotionConfig reducedMotion="user">
      <div ref={box} className="scroll-mt-20 space-y-4">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <div>
            <p className="text-[13px] text-ink-400">Planning</p>
            <h2 className="pc-head mt-0.5 text-2xl font-semibold tracking-tight text-white">{title ?? to}</h2>
            {subtitle && <p className="mt-0.5 text-[13px] text-ink-400">{subtitle}</p>}
          </div>
          <p className="text-[12.5px] text-ink-400 tabular-nums" aria-hidden>{Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, '0')}</p>
        </div>
        <div className="text-ink-300"><Flight progress={progress} from={from || 'You'} to={placed || to} /></div>
        <p className="sr-only" aria-live="polite">{latest ? `${STAMPS.find((s) => s.id === latest.name)?.label}: ${latest.detail}` : 'Reading your request'}</p>
        <ol className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
          <AnimatePresence initial={false}>
            {done.map((s, i) => <Stamp key={s.name} stamp={STAMPS.find((x) => x.id === s.name)} detail={s.detail} i={i} />)}
          </AnimatePresence>
          {busy && done.length < ORDER.length && (
            <li className="flex items-center rounded-xl border border-dashed border-white/[0.12] px-3 py-2 text-[11.5px] text-ink-400">
              <span className="sn-dots">{STAMPS[done.length]?.label ?? 'Finishing'}</span>
            </li>
          )}
        </ol>
        {busy && elapsed > 75 && (
          <p className="text-[12.5px] text-ink-400">Taking longer than usual: far-off or less-known places need more map lookups, and the free model is busy at times. Still working.</p>
        )}
        {setPacked && (ideas.length > 0 || needs.length > 0) && <PackWhileYouWait needs={needs} ideas={ideas} packed={packed} setPacked={setPacked} to={placed || to} closed={ready} />}
      </div>
    </MotionConfig>
  )
}

/** Seconds since `value` last changed (ticks while `running`). */
function useSinceChange(value, running) {
  const [now, setNow] = useState(() => Date.now())
  const [mark, setMark] = useState(() => ({ value, at: Date.now() }))
  if (mark.value !== value) setMark({ value, at: now }) // a new step: start counting again
  useEffect(() => {
    if (!running) return
    const id = window.setInterval(() => setNow(Date.now()), 400)
    return () => window.clearInterval(id)
  }, [running])
  return Math.max(0, (now - mark.at) / 1000)
}

const LINES = ['Stay', 'Food', 'Getting around', 'Things to do', 'Getting there']

/** While the guide is written: a receipt prints, its figures still rolling (decorative; the real ones follow). */
export function CostDraft({ month }) {
  const [tick, setTick] = useState(0)
  useEffect(() => {
    const id = window.setInterval(() => setTick((n) => n + 1), 110)
    return () => window.clearInterval(id)
  }, [])
  const shown = Math.min(LINES.length, 1 + Math.floor(tick / 9))
  return (
    <MotionConfig reducedMotion="user">
      <section className="pc-card p-5 sm:p-6" style={cardColour(2)} aria-busy="true">
        <p className="pc-head text-[13px] tracking-[0.1em]">What it'll likely cost</p>
        <p className="mt-1 text-[15px] font-semibold">Adding up your trip{month ? ` for ${month}` : ''}: stays, food, getting around and things to do…</p>
        <div className="sn-receipt mt-4 max-w-md rounded-xl px-4 py-3" aria-hidden>
          {LINES.slice(0, shown).map((label, i) => (
            <motion.p key={label} initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }} className="flex items-baseline gap-2 font-mono text-[13px]">
              <span>{label}</span>
              <span className="flex-1 border-b border-dotted border-current/40" />
              {/* a placeholder bar, never a number: made-up figures read as a first estimate (audit P1 7) */}
              <span className="h-2.5 animate-pulse rounded-full bg-current/25" style={{ width: `${3 + ((tick >> 3) + i * 2) % 4}em` }} />
            </motion.p>
          ))}
          <p className="mt-2 h-1 overflow-hidden rounded-full bg-current/10"><span className="sn-printing block h-full w-1/3 rounded-full bg-current/50" /></p>
        </div>
      </section>
    </MotionConfig>
  )
}

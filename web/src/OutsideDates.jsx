/**
 * A date the request named that the trip doesn't cover ("a New Year's Eve party on the 31st" on a trip ending the
 * 30th). The planner leaves it out instead of promising it; this says so and, for a date just after the trip, offers
 * to add the day and plan it around the request (POST /extend: one model call). Dismissing hides it in this browser.
 */
import { CalendarPlus, X } from 'lucide-react'
import { useState } from 'react'
import { errorText } from '@appcore/web/http'

const day = (iso) => new Date(`${iso}T00:00:00`).toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' })
const gapDays = (from, to) => Math.round((new Date(`${to}T00:00:00`) - new Date(`${from}T00:00:00`)) / 86_400_000)
const key = (id) => `safarnaama-outside-${id}`
const read = (id) => {
  try {
    return JSON.parse(localStorage.getItem(key(id)) ?? '[]')
  } catch {
    return []
  }
}

export function OutsideDates({ trip, api, owner, keep, setNote }) {
  const [hidden, setHidden] = useState(() => read(trip.id))
  const [busy, setBusy] = useState(null)
  const first = trip.days[0]?.date
  const last = trip.days.at(-1)?.date
  const list = (trip.outside ?? []).filter((x) => !hidden.includes(x.date))
  if (!list.length || !first || !last) return null
  const hide = (date) => {
    const next = [...hidden, date]
    setHidden(next)
    try {
      localStorage.setItem(key(trip.id), JSON.stringify(next))
    } catch {
      /* hidden for now only */
    }
  }
  const extend = async (x) => {
    const n = gapDays(last, x.date)
    setBusy(x.date)
    try {
      const out = await api.extend({ days: n, ask: x.said })
      keep(out.trip)
      setNote(out.explanation || `Added ${n} day${n === 1 ? '' : 's'} for ${x.said}.`)
    } catch (e) {
      setNote(errorText(e))
    } finally {
      setBusy(null)
    }
  }
  return (
    <section aria-label="Dates outside this trip" className="rounded-2xl border border-sky-400/25 bg-sky-400/[0.07] px-4 py-3">
      <ul className="space-y-2.5">
        {list.map((x) => {
          const n = x.after ? gapDays(last, x.date) : 0
          const canAdd = owner && x.after && n >= 1 && n <= 3 && trip.days.length + n <= 14
          return (
            <li key={x.date} className="flex items-start gap-2 text-[13px] text-ink-200">
              <CalendarPlus className="mt-0.5 size-4 shrink-0 text-sky-300" aria-hidden />
              <div className="min-w-0 flex-1">
                <p>
                  You asked about <strong className="text-white">{x.said}</strong> ({day(x.date)}), but this trip {x.after ? `ends on ${day(last)}` : `starts on ${day(first)}`}, so it isn't in the plan.
                </p>
                {canAdd && (
                  <button type="button" disabled={busy === x.date} onClick={() => void extend(x)} className="mt-1.5 min-h-[32px] rounded-lg bg-sky-300/90 px-3 py-1 text-[12.5px] font-semibold text-ink-950 hover:bg-sky-200 disabled:opacity-60">
                    {busy === x.date ? 'Adding and planning…' : `Add ${n} day${n === 1 ? '' : 's'} and plan it`}
                  </button>
                )}
              </div>
              <button type="button" aria-label={`Dismiss the note about ${x.said}`} onClick={() => hide(x.date)} className="grid size-7 shrink-0 place-items-center rounded-full text-ink-400 hover:text-white"><X className="size-3.5" /></button>
            </li>
          )
        })}
      </ul>
    </section>
  )
}

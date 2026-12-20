import { describe, expect, it } from 'vitest'
import { setBase } from './base'
import { costLeads, dayPart, endTime, groupByPart, groupTrips, hostOf, money, nextUp, pct, placeToSaved, placeToStop, safeLink, sectionOrder, shareUrl, stopsCentre, tripPhase } from './logic'

describe('TripWeaver itinerary helpers', () => {
  it('groups stops into morning, afternoon and evening, keeping indexes', () => {
    const acts = [{ time: '09:00' }, { time: '12:30' }, { time: '19:15' }, { time: '11:59' }]
    expect(dayPart('11:59')).toBe('morning')
    expect(dayPart('17:00')).toBe('evening')
    const g = groupByPart(acts)
    expect(g.map((x) => x.part)).toEqual(['morning', 'afternoon', 'evening'])
    expect(g[0].items.map((x) => x.index)).toEqual([0, 3])
    expect(endTime({ time: '23:30', duration_min: 90 })).toBe('23:55')
  })

  it('finds the current or next stop from local time', () => {
    const trip = { days: [{ day: 2, date: '2030-05-02', activities: [{ id: 'a', time: '09:00', duration_min: 60 }, { id: 'b', time: '14:00', duration_min: 60 }] }] }
    expect(nextUp(trip, new Date(2030, 4, 2, 9, 30))).toMatchObject({ day: 2, now: true, activity: { id: 'a' } })
    expect(nextUp(trip, new Date(2030, 4, 2, 11, 0))).toMatchObject({ now: false, activity: { id: 'b' } })
    expect(nextUp(trip, new Date(2030, 4, 2, 22, 0)).activity).toBeNull()
    expect(nextUp(trip, new Date(2030, 4, 3, 9, 0))).toBeNull()
  })
})

describe('TripWeaver discovery hand-offs', () => {
  const place = { name: 'Tasca', group: 'food', category: 'restaurant', cuisine: 'portuguese', lat: 1, lng: 2, distance_m: 120, website: 'https://t.example', osm_id: 'node/1', reservation: 'yes' }

  it('turns a discovered place into a stop that keeps provider fields', () => {
    const s = placeToStop(place, { time: '12:30', near: 'Castle' })
    expect(s).toMatchObject({ kind: 'food', time: '12:30', near: 'Castle', distance_m: 120, website: 'https://t.example', reservation: 'yes', added: 'discovery' })
    expect(s.note).toBe('restaurant · portuguese · 120 m from Castle')
    expect(placeToSaved(place, 'd1')).toMatchObject({ name: 'Tasca', group: 'food', destination: 'd1', osm_id: 'node/1' })
  })

  it('only opens safe provider links', () => {
    expect(safeLink('https://t.example')).toBe(true)
    expect(safeLink('tel:+351210')).toBe(true)
    expect(safeLink('javascript:alert(1)')).toBe(false)
    expect(hostOf('https://www.t.example/menu')).toBe('t.example')
  })
})

describe('TripWeaver trips and money', () => {
  it('groups trips by phase in a useful order', () => {
    const g = groupTrips([
      { id: 1, phase: 'past', end: '2029-01-02' },
      { id: 2, phase: 'upcoming', start: '2031-01-01' },
      { id: 3, phase: 'upcoming', start: '2030-06-01' },
      { id: 4, phase: 'active' },
    ], new Date(2030, 0, 1))
    expect(g.map((x) => x.phase)).toEqual(['active', 'upcoming', 'past'])
    expect(g[1].trips.map((t) => t.id)).toEqual([3, 2])
  })

  it("goes by the traveller's own date, not the server's", () => {
    const trip = { phase: 'upcoming', days: [{ date: '2026-12-20' }, { date: '2026-12-22' }, { date: '2026-12-21' }] }
    // 01:00 on the first morning in India is still the day before in UTC, so the server says "upcoming".
    expect(tripPhase(trip, new Date(2026, 11, 20, 1, 0))).toBe('active')
    expect(tripPhase(trip, new Date(2026, 11, 19, 23, 59))).toBe('upcoming')
    expect(tripPhase(trip, new Date(2026, 11, 22, 23, 59))).toBe('active')
    expect(tripPhase(trip, new Date(2026, 11, 23, 0, 0))).toBe('past')
    expect(tripPhase({ ...trip, status: 'archived' }, new Date(2026, 11, 21))).toBe('archived')
    expect(tripPhase({ days: [{ date: null }] })).toBe('planning')
    // A list summary has start and end in place of dated days.
    expect(tripPhase({ phase: 'past', days: 3, start: '2026-12-20', end: '2026-12-22' }, new Date(2026, 11, 21, 3))).toBe('active')
    expect(groupTrips([{ id: 1, phase: 'upcoming', start: '2026-12-20', end: '2026-12-22' }], new Date(2026, 11, 20, 1))[0].phase).toBe('active')
  })

  it('orders the guide for where the trip stands', () => {
    const all = sectionOrder('planning').toSorted()
    for (const p of ['planning', 'upcoming', 'active', 'past', 'archived']) expect(sectionOrder(p).toSorted()).toEqual(all)
    expect(sectionOrder('planning')[0]).toBe('stay')
    expect(sectionOrder('active').slice(0, 2)).toEqual(['days', 'money'])
    expect(sectionOrder('archived')).toEqual(sectionOrder('planning'))
    expect([costLeads('planning'), costLeads('upcoming'), costLeads('active'), costLeads('past')]).toEqual([true, true, false, false])
  })

  it('formats money and percentages', () => {
    expect(money(null)).toBe('—')
    expect(money(12.5, 'EUR')).toMatch(/12[.,]50/)
    expect(pct(50, 200)).toBe(25)
    expect(pct(500, 200)).toBe(100)
    setBase('/safarnaama') // embedded in the portfolio
    expect(shareUrl('https://x.app', 'abc', 'k y')).toBe('https://x.app/safarnaama/abc?share=k%20y')
    setBase('') // its own site
    expect(shareUrl('https://x.app', 'abc', 'k y')).toBe('https://x.app/abc?share=k%20y')
  })
})

describe('session errors', () => {
  it('explains an outdated backend instead of a bare status code', async () => {
    const { sessionError } = await import('@appcore/web/http')
    expect(sessionError('TripWeaver', 405, 'https://api.example.app')).toMatch(/api\.example\.app.*doesn't have TripWeaver yet.*older deployment/)
    expect(sessionError('EFI', 404, 'https://api.example.app')).toMatch(/doesn't have EFI yet/)
    expect(sessionError('EFI', 500, 'https://api.example.app')).toBe("EFI: couldn't start a session (500).")
  })
})

describe('Safarnaama dates', async () => {
  const { dateRange } = await import('./logic')
  it('reads like a person wrote it', () => {
    expect(dateRange('2026-11-23', '2026-11-25')).toBe('Mon 23 – Wed 25 Nov 2026')
    expect(dateRange('2026-11-30', '2026-12-02')).toBe('Mon 30 Nov – Wed 2 Dec 2026')
    expect(dateRange('2026-12-30', '2027-01-02')).toBe('Wed 30 Dec 2026 – Sat 2 Jan 2027')
    expect(dateRange('2026-11-23')).toBe('Mon 23 Nov 2026')
    expect(dateRange(null)).toBe('')
  })
})

describe('Safarnaama with an older server', async () => {
  const { rejectsExtras } = await import('./api')
  const res = (status, body) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
  it('recognises a rejection that is only about unknown fields', async () => {
    const extra = { detail: [{ type: 'extra_forbidden', loc: ['body', 'party'], msg: 'Extra inputs are not permitted' }] }
    expect(await rejectsExtras(res(422, extra))).toBe(true)
    expect(await rejectsExtras(res(422, { detail: [...extra.detail, { type: 'string_too_short', loc: ['body', 'prompt'] }] }))).toBe(false)
    expect(await rejectsExtras(res(422, { detail: 'nope' }))).toBe(false)
  })
})

describe('Safarnaama itinerary presentation', async () => {
  const { dayCheck, dayHighlights, isMoment } = await import('./logic')
  const day = {
    activities: [
      { id: 'a', name: 'Breakfast at Hotel', kind: 'food' },
      { id: 'b', name: 'Tata Tea Museum', kind: 'indoor' },
      { id: 'c', name: 'Lunch at Saravana Bhavan', kind: 'food' },
      { id: 'd', name: 'Drive to Eravikulam National Park', kind: 'outdoor' },
      { id: 'e', name: 'Eravikulam National Park', kind: 'outdoor' },
      { id: 'f', name: 'Return & Rest at Hotel', kind: 'indoor' },
    ],
    issues: [
      { type: 'unlocated', activity_id: 'd', text: 'Drive to Eravikulam National Park isn’t on the map yet.' },
      { type: 'unlocated', activity_id: 'e', text: 'Eravikulam National Park isn’t on the map yet.' },
      { type: 'overlap', activity_id: 'e', text: 'starts before you can get there' },
    ],
    insights: [{ type: 'pace', level: 'warn', text: 'A long day' }, { type: 'meal', level: 'info', text: 'tip' }],
  }
  it('tells moments of the day from places', () => {
    expect(day.activities.filter(isMoment).map((a) => a.id)).toEqual(['a', 'd', 'f'])
    expect(isMoment({ name: 'Anything', placeless: true })).toBe(true)
    const moments = ['Taxi to Patan', 'Arrive at Tribhuvan International Airport', 'Breakfast at Hotel', 'Short hike to the summit & viewpoint', 'Cable‑car descent & taxi back to Kathmandu', 'Check‑out and taxi to Tribhuvan International Airport']
    const places = ['Lunch – River view at Sundarijal Guesthouse', 'Patan Museum', 'ओम श्री खाद्य केन्द्र', 'Stop 3', 'Cable‑car ride to Chandragiri Hills']
    expect(moments.filter((name) => !isMoment({ name }))).toEqual([])
    expect(places.filter((name) => isMoment({ name }))).toEqual([])
  })
  it('highlights the real sights of the day', () => {
    expect(dayHighlights(day)).toEqual(['Tata Tea Museum', 'Eravikulam National Park'])
  })
  it('turns warnings into a short day check with problems first', () => {
    const c = dayCheck(day)
    expect(c.problems.map((p) => [p.activity_id, p.kind])).toEqual([['e', 'map'], ['e', 'timing']]) // the drive isn't a place
    expect(c.timing).toBe(1)
    expect(c.unmapped).toBe(1)
    expect(c.tips[0].important).toBe(true)
  })
})

describe('where a destination’s days happen', () => {
  it('is the middle of its mapped stops, or the destination itself', () => {
    const dest = { id: 'd1', lat: 10, lng: 20, start_day: 1, end_day: 2 }
    const trip = { days: [
      { day: 1, destination: 'd1', activities: [{ lat: 11, lng: 21 }, { lat: 13, lng: 23 }, { lat: null, lng: null }] },
      { day: 3, destination: 'd2', activities: [{ lat: 50, lng: 50 }] },
    ] }
    expect(stopsCentre(trip, dest)).toEqual({ lat: 12, lng: 22 })
    expect(stopsCentre({ days: [{ day: 1, activities: [] }] }, dest)).toEqual({ lat: 10, lng: 20 })
  })
})

describe('stopsCentre with stops in two areas', () => {
  it('centres on where most of the days happen, not between the areas', () => {
    const at = (lat, lng) => ({ lat, lng })
    const days = [
      { day: 1, activities: [at(15.544, 73.7553), at(15.0100, 74.0232), at(15.5553, 73.7517)] }, // Calangute, Palolem, Baga
      { day: 2, activities: [at(15.5733, 73.74), at(15.2832, 73.9862), at(15.598, 73.735)] }, // Anjuna, Betalbatim, Vagator
    ]
    const c = stopsCentre({ days }, { id: null, start_day: 1, end_day: 2, lat: 15.49, lng: 73.83 })
    expect(c.lat).toBeGreaterThan(15.54)
    expect(c.lng).toBeLessThan(73.76)
  })
})

import { describe, expect, it } from 'vitest'
import { composePrompt, customDestination, datesProblem, DESTINATIONS, filterPool, headcount, isoDate, PARTIES, partyLabel, rangeText, REQUESTS, searchDestinations, suggestDestinations, whenOptions } from './choices'

const goa = DESTINATIONS.find((d) => d.name === 'Goa')
const wed = new Date(2026, 10, 18) // Wednesday 18 Nov 2026

describe('Safarnaama quick planner: where', () => {
  it('suggests six different destinations, in-season ones first', () => {
    const picks = suggestDestinations(11, 7)
    expect(picks).toHaveLength(6)
    expect(new Set(picks.map((d) => d.name)).size).toBe(6)
    expect(picks.every((d) => d.months.includes(11) || d.months.includes(12))).toBe(true)
    expect(picks.some((d) => d.name === 'Leh')).toBe(false) // a summer place, not in November
  })

  it('shows other options for another seed, and the same ones for the same seed', () => {
    expect(suggestDestinations(11, 7).map((d) => d.name)).toEqual(suggestDestinations(11, 7).map((d) => d.name))
    expect(suggestDestinations(11, 8).map((d) => d.name)).not.toEqual(suggestDestinations(11, 7).map((d) => d.name))
  })

  it('accepts a destination typed by hand', () => {
    expect(customDestination('Shillong, India')).toMatchObject({ name: 'Shillong', country: 'India', days: 3 })
    expect(customDestination(' x ')).toBeNull()
  })

  it('keeps the pool honest: no duplicates, sensible stays', () => {
    expect(new Set(DESTINATIONS.map((d) => d.name)).size).toBe(DESTINATIONS.length)
    for (const d of DESTINATIONS) {
      expect(d.days).toBeGreaterThanOrEqual(2)
      expect(d.days).toBeLessThanOrEqual(14)
      expect(d.months.length).toBeGreaterThan(0)
    }
  })
})

describe('Safarnaama quick planner: when', () => {
  it('offers this weekend, next week, two weeks out and next month, as real dates', () => {
    const opts = whenOptions(wed, 4)
    expect(opts.map((o) => o.id)).toEqual(['weekend', 'next-week', 'in-two-weeks', 'next-month'])
    expect(isoDate(opts[0].start)).toBe('2026-11-21') // Saturday
    expect(opts[0].days).toBe(2)
    expect(isoDate(opts[1].start)).toBe('2026-11-23') // Monday
    expect(opts[1].days).toBe(4)
    expect(isoDate(opts[2].start)).toBe('2026-11-30')
    expect(isoDate(opts[3].start)).toBe('2026-12-05') // first Saturday of December
    expect(opts[3].label).toBe('December')
    expect(opts[0].range).toBe('Sat 21 – Sun 22 Nov')
  })

  it('never offers today: on a Saturday, "this weekend" is the next one', () => {
    expect(isoDate(whenOptions(new Date(2026, 10, 21), 3)[0].start)).toBe('2026-11-28')
  })
})

describe('Safarnaama quick planner: the request', () => {
  it('spells out dates, party, interests, pace and requests for the planner', () => {
    const [, nextWeek] = whenOptions(wed, goa.days)
    const prompt = composePrompt({ dest: goa, when: nextWeek, party: 'couple', interests: ['beaches', 'food'], requests: ['veg', 'slow'] })
    expect(prompt).toBe(
      '4 days in Goa, India, from 2026-11-23 to 2026-11-26, for a couple (2 travellers). Interests: beaches, local food. ' +
        'Pace: relaxed. Special requests: vegetarian food only; no early starts.',
    )
    expect(prompt.length).toBeGreaterThanOrEqual(10)
  })

  it('keeps family trips kid-friendly and caps the free-text note', () => {
    const [weekend] = whenOptions(wed, 3)
    const prompt = composePrompt({ dest: { name: 'Singapore', country: 'Singapore' }, when: weekend, party: 'family', note: 'x'.repeat(2000) })
    expect(prompt).toMatch(/^2 days in Singapore, from 2026-11-21 to 2026-11-22, for a family with kids/)
    expect(prompt).toContain('Keep it kid-friendly.')
    expect(prompt.length).toBeLessThanOrEqual(1000)
  })

  it('takes four taps at most: place, dates, party, plan (interests come pre-selected)', () => {
    expect(PARTIES).toHaveLength(4)
    expect(REQUESTS.every((r) => r.label && r.text)).toBe(true)
  })
})

describe('finding a place among many', () => {
  it('searches names first, then states and countries, then themes', () => {
    expect(searchDestinations('mana')[0].name).toBe('Manali')
    expect(searchDestinations('kerala').map((d) => d.name)).toEqual(expect.arrayContaining(['Kochi', 'Munnar', 'Varkala']))
    expect(searchDestinations('japan').map((d) => d.name)).toEqual(expect.arrayContaining(['Kyoto', 'Tokyo']))
    expect(searchDestinations('male')[0].name).toBe('Malé') // accents don't matter
    expect(searchDestinations('x')).toEqual([])
  })
  it('filters by India, abroad or theme', () => {
    expect(filterPool('india').every((d) => d.country === 'India')).toBe(true)
    expect(filterPool('abroad').some((d) => d.country === 'India')).toBe(false)
    expect(filterPool('beaches').every((d) => d.tags.includes('beaches'))).toBe(true)
    expect(filterPool('all')).toHaveLength(DESTINATIONS.length)
  })
  it('sends the state with the place, so a namesake elsewhere never wins', () => {
    const dest = DESTINATIONS.find((d) => d.name === 'Manali')
    const when = { start: new Date(2026, 11, 5), days: 4 }
    expect(composePrompt({ dest, when, party: 'couple' })).toContain('Manali, Himachal Pradesh, India')
  })
  it('keeps every destination well-formed and unique', () => {
    expect(new Set(DESTINATIONS.map((d) => d.name)).size).toBe(DESTINATIONS.length)
    for (const d of DESTINATIONS) {
      expect(d.months.every((m) => m >= 1 && m <= 12)).toBe(true)
      expect(d.days).toBeGreaterThanOrEqual(1)
      if (d.iata) expect(d.iata).toMatch(/^[A-Z]{3}$/)
    }
  })
})

describe('headcount', () => {
  const when = { start: new Date(2026, 11, 26), days: 5 }
  const goa = { name: 'Goa', country: 'India' }
  it('uses the count the traveller set, not the party’s usual size', () => {
    expect(headcount('friends', { adults: 3 })).toEqual({ adults: 3, kids: 0, travellers: 3 })
    expect(headcount('friends', null).travellers).toBe(4)
    expect(headcount('family', { adults: 2, kids: 1 }).travellers).toBe(3)
    expect(headcount('couple', { adults: 5 }).travellers).toBe(5) // a couple is never asked, but a count wins
  })
  it('spells the count out for the planner and the summary chip', () => {
    expect(composePrompt({ dest: goa, when, party: 'friends', people: { adults: 3 } })).toContain('for a group of 3 friends (3 travellers)')
    expect(composePrompt({ dest: goa, when, party: 'family', people: { adults: 2, kids: 1 } })).toContain('2 adults and 1 kid (3 travellers). ')
    expect(partyLabel('friends', { adults: 3 })).toBe('Friends · 3')
    expect(partyLabel('family', { adults: 1, kids: 2 })).toBe('Family · 1 adult, 2 kids')
    expect(partyLabel('solo')).toBe('Just me')
  })
})

describe('Safarnaama quick planner: dates typed by hand', () => {
  const today = new Date(2026, 11, 9)
  it('refuses a start date that has passed, and says why', () => {
    expect(datesProblem('2025-01-01', 10, today)).toMatch(/already passed/)
    expect(datesProblem('2026-12-09', 3, today)).toBeNull() // today is fine
  })
  it('says the 10-day limit instead of cutting 60 days to 10 silently', () => {
    expect(datesProblem('2027-02-14', 60, today)).toMatch(/up to 10 days/)
    expect(datesProblem('2027-02-14', 10, today)).toBeNull()
  })
  it('shows the year when the trip is not this year', () => {
    expect(rangeText(new Date(2027, 1, 14), 8, today)).toBe('Sun 14 – Sun 21 Feb 2027')
    expect(rangeText(new Date(2026, 11, 26), 3, today)).toBe('Sat 26 – Mon 28 Dec')
    expect(rangeText(new Date(2026, 11, 30), 4, today)).toBe('Wed 30 Dec 2026 – Sat 2 Jan 2027')
  })
})

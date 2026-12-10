import { describe, expect, it } from 'vitest'
import { bookingLinks, dayAfter, googleHotels, redbus, roomsFor, stays, travelLinks } from './booking'
import { destinationInfo } from './choices'

const jaipur = { name: 'Jaipur', country: 'India', checkin: '2026-11-23', checkout: '2026-11-26' }
const find = (groups, id, provider) => groups.find((g) => g.id === id)?.items.find((i) => i.provider === provider)

describe('Safarnaama booking hand-offs', () => {
  it('works out each destination’s stay from the itinerary dates (the last day is the day you leave)', () => {
    const trip = {
      destinations: [{ name: 'Lisbon', country: 'Portugal', start_day: 1, end_day: 2 }, { name: 'Porto', country: 'Portugal', start_day: 3, end_day: 4 }],
      days: [{ day: 1, date: '2026-12-30' }, { day: 2, date: '2026-12-31' }, { day: 3, date: '2027-01-01' }, { day: 4, date: '2027-01-02' }],
    }
    expect(stays(trip)).toEqual([
      { name: 'Lisbon', country: 'Portugal', checkin: '2026-12-30', checkout: '2027-01-01', nights: 2 },
      { name: 'Porto', country: 'Portugal', checkin: '2027-01-01', checkout: '2027-01-02', nights: 1 },
    ]) // 4 days, 3 nights
    const dayTrip = { destinations: [{ name: 'Agra', country: 'India', start_day: 1, end_day: 1 }], days: [{ day: 1, date: '2026-12-30' }] }
    expect(stays(dayTrip)[0]).toMatchObject({ nights: 0, checkin: null, checkout: null })
    expect(dayAfter('2028-02-28')).toBe('2028-02-29')
    expect(stays({ city: { name: 'Goa' }, days: [{ day: 1, date: null }] })[0]).toMatchObject({ checkin: null, checkout: null })
  })

  it('pre-fills place, dates and guests on the providers that accept them', () => {
    const g = bookingLinks({ place: jaipur, adults: 2, info: destinationInfo('Jaipur') })
    // Google reads the dates from the query text (it ignores checkin/checkout parameters, and the guest count either way)
    expect(decodeURIComponent(find(g, 'stay', 'google').url)).toBe('https://www.google.com/travel/search?q=hotels in Jaipur, India from 23 November 2026 to 26 November 2026')
    expect(find(g, 'stay', 'google').prefilled).toBe('dates')
    expect(decodeURIComponent(googleHotels('Hotel Arya, Jaipur'))).toBe('https://www.google.com/travel/search?q=Hotel Arya, Jaipur')
    expect(find(g, 'stay', 'airbnb').url).toBe('https://www.airbnb.com/s/Jaipur--India/homes?checkin=2026-11-23&checkout=2026-11-26&adults=2')
    expect(find(g, 'stay', 'booking').url).toContain('ss=Jaipur%2C%20India&checkin=2026-11-23&checkout=2026-11-26&group_adults=2')
  })

  it('offers MakeMyTrip for Indian destinations (dated search where the city code is known)', () => {
    const mmt = find(bookingLinks({ place: jaipur, adults: 3, info: destinationInfo('Jaipur') }), 'stay', 'makemytrip')
    expect(mmt.url).toBe('https://www.makemytrip.com/hotels/hotel-listing/?checkin=11232026&checkout=11262026&city=CTJAI&country=IN&locusId=CTJAI&locusType=city&roomStayQualifier=3e0e&searchText=Jaipur')
    expect(mmt.prefilled).toBe(false) // not verifiable automatically: say so in the UI
    const munnar = find(bookingLinks({ place: { name: 'Munnar', country: 'India' }, info: destinationInfo('Munnar') }), 'stay', 'makemytrip')
    expect(munnar.url).toBe('https://www.makemytrip.com/hotels/munnar-hotels.html')
    expect(find(bookingLinks({ place: { name: 'Lisbon', country: 'Portugal' } }), 'stay', 'makemytrip')).toBeUndefined()
  })

  it('adds travel options only once we know where the trip starts', () => {
    expect(bookingLinks({ place: jaipur }).some((g) => g.id === 'travel')).toBe(false)
    const g = bookingLinks({ place: { name: 'Munnar', country: 'India', checkin: '2026-11-23', checkout: '2026-11-26' }, from: 'Bengaluru', info: destinationInfo('Munnar') })
    const travel = g.find((x) => x.id === 'travel')
    expect(travel.title).toBe('Getting there (nearest airport: Kochi (COK))')
    expect(decodeURIComponent(find(g, 'travel', 'google-flights').url)).toContain('Flights to COK from Bengaluru on 2026-11-23 through 2026-11-26 for 2 adults')
    expect(find(g, 'travel', 'redbus').url).toBe('https://www.redbus.in/bus-tickets/bengaluru-to-munnar?onward=23-Nov-2026&doj=23-Nov-2026')
  })

  it('only ever links to https provider sites', () => {
    for (const g of bookingLinks({ place: jaipur, from: 'Delhi', info: destinationInfo('Jaipur') }))
      for (const i of g.items) expect(i.url).toMatch(/^https:\/\/(www\.)?(google|airbnb|booking|makemytrip|irctc|redbus|getyourguide)\.(com|co\.in|in)\//)
  })
})

describe('rooms', () => {
  it('searches the same rooms the cost estimate priced: two a room, an odd one out sharing', () => {
    expect(roomsFor(1)).toEqual([1])
    expect(roomsFor(2)).toEqual([2])
    expect(roomsFor(3)).toEqual([3])
    expect(roomsFor(5)).toEqual([2, 3])
    expect(roomsFor(6)).toEqual([2, 2, 2])
    const groups = bookingLinks({ place: jaipur, adults: 6, info: destinationInfo('Jaipur') })
    expect(find(groups, 'stay', 'booking').url).toContain('group_adults=6&no_rooms=3&')
    expect(find(groups, 'stay', 'makemytrip').url).toContain('roomStayQualifier=2e0e2e0e2e0e&')
  })
})

describe('redbus', () => {
  it('opens on the travel date, not today', () => {
    expect(redbus('Mumbai', 'Goa', '2026-12-18')).toBe('https://www.redbus.in/bus-tickets/mumbai-to-goa?onward=18-Dec-2026&doj=18-Dec-2026')
    expect(redbus('Mumbai', 'Goa', null)).toBe('https://www.redbus.in/bus-tickets/mumbai-to-goa')
  })
})

describe('travelLinks', () => {
  const base = { from: 'Bengaluru', to: 'Goa', date: '2026-12-26', back: '2026-12-30', adults: 3, country: 'India' }
  it('opens flights with the route, both dates and the travellers', () => {
    const [f] = travelLinks({ ...base, mode: 'flight' })
    expect(decodeURIComponent(f.url)).toBe('https://www.google.com/travel/flights?q=Flights to Goa from Bengaluru on 2026-12-26 through 2026-12-30 for 3 adults')
  })
  it('books trains and buses in India on IRCTC and redBus', () => {
    expect(travelLinks({ ...base, mode: 'train' }).map((l) => l.provider)).toEqual(['irctc', 'google-maps'])
    expect(travelLinks({ ...base, mode: 'overnight bus' })[0].url).toBe('https://www.redbus.in/bus-tickets/bengaluru-to-goa?onward=26-Dec-2026&doj=26-Dec-2026')
  })
  it('elsewhere, routes trains and buses on Google Maps, and cars by road', () => {
    const abroad = { ...base, country: 'Japan', from: 'Tokyo', to: 'Kyoto' }
    expect(travelLinks({ ...abroad, mode: 'train' })[0].url).toBe('https://www.google.com/maps/dir/?api=1&origin=Tokyo&destination=Kyoto&travelmode=transit')
    expect(travelLinks({ ...abroad, mode: 'car' })[0].url).toContain('travelmode=driving')
  })
  it('needs both ends', () => {
    expect(travelLinks({ ...base, from: ' ', mode: 'flight' })).toEqual([])
  })
})

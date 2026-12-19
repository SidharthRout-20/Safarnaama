import { describe, expect, it, vi } from 'vitest'
import { Footprints, IdCard, Package, Pill, PlugZap, Sun } from 'lucide-react'
import { afterBagShuts, BAG_SHUT_MS, bagContents, packChoices, packIcon, packIdeas, packingWithPicks } from './Journey'

describe('pack while you wait', () => {
  it('suggests what this kind of place needs, the passport first when it is abroad', () => {
    expect(packIdeas({ tags: ['beaches'], country: 'India' })).toContain('Sunscreen')
    expect(packIdeas({ tags: ['hills'], country: 'Nepal' })[0]).toBe('Passport and visa')
    expect(packIdeas({ tags: [] })).toHaveLength(5)
    expect(packIdeas({ tags: ['beaches', 'hills', 'spiritual', 'heritage', 'nature'], country: 'Thailand' })).toHaveLength(8)
  })

  it('adds the picks to the trip packing list without repeating what it already has', () => {
    let n = 0
    const id = () => `id${++n}`
    const server = [{ id: 'p', title: 'Packing list', kind: 'packing', items: [{ id: 'a', text: 'Sunscreen (SPF 50)', done: false }] }, { id: 'd', title: 'Documents', items: [] }]
    const out = packingWithPicks(server, ['Sunscreen', 'Power bank'], id)
    expect(out[0].items.map((x) => x.text)).toEqual(['Sunscreen (SPF 50)', 'Power bank'])
    expect(out[0].items[1]).toMatchObject({ done: false, why: 'You picked it while your trip was planned' })
    expect(out[1].title).toBe('Documents')
    expect(packingWithPicks([], ['Gloves'], id)[0]).toMatchObject({ title: 'Packing list', kind: 'packing' })
  })

  it('shows the forecast list with its reasons, and offers only the ideas it does not cover', () => {
    const needs = [
      { text: 'Phone charger and power adapter', why: 'always' },
      { text: 'Personal medication', why: 'always' },
      { text: 'Warm layer', why: 'lows of 10°C or less' },
      { text: 'Sunscreen and hat', why: 'highs of 28°C or more' },
      null,
      { why: 'no text' },
    ]
    const out = packChoices(needs, ['Phone charger', 'Power bank', 'Personal medication', 'Sunscreen', 'Gloves'])
    expect(out.needs).toEqual([
      { text: 'Phone charger and power adapter', why: null },
      { text: 'Personal medication', why: null },
      { text: 'Warm layer', why: 'lows of 10°C or less' },
      { text: 'Sunscreen and hat', why: 'highs of 28°C or more' },
    ])
    expect(out.extras).toEqual(['Power bank', 'Gloves'])
  })

  it('offers the ideas as before when the planner sends no packing list', () => {
    expect(packChoices(undefined, ['Power bank', 'Thermals'])).toEqual({ needs: [], extras: ['Power bank', 'Thermals'] })
  })

  it('fills the bag with the trip list, then the picks it does not already cover', () => {
    const needs = [{ text: 'Sunscreen and hat', why: 'highs of 28°C or more' }, { text: 'Personal medication', why: null }]
    expect(bagContents(needs, ['Sunscreen', 'Swimwear'])).toEqual([
      { text: 'Sunscreen and hat', why: 'highs of 28°C or more', mine: false },
      { text: 'Personal medication', why: null, mine: false },
      { text: 'Swimwear', mine: true },
    ])
    expect(bagContents(undefined, ['Gloves'])).toEqual([{ text: 'Gloves', mine: true }])
  })

  it('gives each packing item an icon, and a parcel to anything it does not know', () => {
    expect(packIcon('ID / passport and visas')).toBe(IdCard)
    expect(packIcon('Phone charger and power adapter')).toBe(PlugZap)
    expect(packIcon("Kids' medication")).toBe(Pill)
    expect(packIcon('Sunscreen and hat')).toBe(Sun)
    expect(packIcon('Comfortable walking shoes')).toBe(Footprints)
    expect(packIcon('A good book')).toBe(Package)
  })

  it('opens the trip only once the bag has shut, and after the picks are saved if that takes longer', async () => {
    vi.useFakeTimers()
    try {
      let opened = false
      void afterBagShuts(Promise.resolve('saved')).then(() => { opened = true })
      await vi.advanceTimersByTimeAsync(BAG_SHUT_MS - 1)
      expect(opened).toBe(false) // saved at once, but the stamp hasn't been seen yet
      await vi.advanceTimersByTimeAsync(1)
      expect(opened).toBe(true)

      let slow = false
      void afterBagShuts(new Promise((r) => setTimeout(() => r('saved'), BAG_SHUT_MS + 500))).then((v) => { slow = v })
      await vi.advanceTimersByTimeAsync(BAG_SHUT_MS + 499)
      expect(slow).toBe(false) // the bag has shut, but the picks are still saving
      await vi.advanceTimersByTimeAsync(1)
      expect(slow).toBe('saved')

      let failed = 'not yet'
      void afterBagShuts(Promise.reject(new Error('offline'))).then((v) => { failed = v })
      await vi.advanceTimersByTimeAsync(BAG_SHUT_MS)
      expect(failed).toBe(null) // a failed save still opens the trip
    } finally {
      vi.useRealTimers()
    }
  })
})

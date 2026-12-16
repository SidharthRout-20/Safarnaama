import { afterEach, describe, expect, it } from 'vitest'
import { setTracker, track } from './analytics'

describe('analytics', () => {
  afterEach(() => setTracker(null))

  it('does nothing until the standalone site registers a tracker (as when embedded in the portfolio)', () => {
    expect(() => track('plan_started', { mode: 'quick' })).not.toThrow()
  })

  it('sends events to the registered tracker', () => {
    const sent = []
    setTracker((name, props) => sent.push([name, props]))
    track('plan_finished', { mode: 'words', seconds: 41, retries: 0 })
    expect(sent).toEqual([['plan_finished', { mode: 'words', seconds: 41, retries: 0 }]])
  })

  it('never lets a failing tracker break the page', () => {
    setTracker(() => {
      throw new Error('blocked')
    })
    expect(() => track('feedback_given', { rating: 'up', comment: false })).not.toThrow()
  })
})

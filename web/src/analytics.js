/**
 * Product events for Vercel Web Analytics: plan_started, plan_finished, plan_failed and feedback_given.
 *
 * Only the standalone site registers Vercel's `track` (main.jsx). Embedded in the portfolio, nothing is registered
 * and these calls do nothing, so the portfolio build never needs the Vercel packages. Events carry counts and
 * choices made from buttons (how the plan was asked for, how long it took, a thumb), never what anyone typed,
 * a place, a trip id or anything that identifies a person.
 */
let sink = null

/** Called once by the standalone entry with `track` from @vercel/analytics. */
export function setTracker(fn) {
  sink = typeof fn === 'function' ? fn : null
}

/** Send one event. Never throws: analytics must not break the page. */
export function track(name, props) {
  try {
    sink?.(name, props)
  } catch {
    /* blocked by the browser or an extension: fine */
  }
}

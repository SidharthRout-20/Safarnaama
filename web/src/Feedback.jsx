import { useState } from 'react'
import { Check, ThumbsDown, ThumbsUp } from 'lucide-react'
import { errorText } from '@appcore/web/http'
import { Button, Card } from '@appcore/web/ui'
import { track } from './analytics'
import { ACCENT } from './QuickPlan'

const KEY = 'safarnama.feedback.'
const remembered = (id) => {
  try {
    return localStorage.getItem(KEY + id)
  } catch {
    return null
  }
}

/** "How was this plan?": one tap, then an optional line. Sent once per trip from this browser (sending again replaces it). */
export function Feedback({ trip, api }) {
  const [rating, setRating] = useState(null)
  const [comment, setComment] = useState('')
  const [sent, setSent] = useState(() => remembered(trip.id))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function send(r = rating, text = comment) {
    setBusy(true)
    setError('')
    try {
      await api.feedback({ rating: r, ...(text.trim() ? { comment: text.trim().slice(0, 500) } : {}) })
      track('feedback_given', { rating: r, comment: Boolean(text.trim()) }) // whether there was a comment, never its text
      try {
        localStorage.setItem(KEY + trip.id, r)
      } catch {
        /* private mode: it just asks again next time */
      }
      setSent(r)
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  if (sent) {
    return (
      <Card className="flex items-center gap-3 text-[13px] text-ink-300">
        <Check className="size-4 shrink-0 text-emerald-400" aria-hidden />
        <p role="status">Thanks: your feedback goes straight to the person building Safarnaama.</p>
      </Card>
    )
  }

  const thumb = (value, Icon, label) => (
    <button
      type="button"
      aria-pressed={rating === value}
      onClick={() => setRating(value)}
      className={`inline-flex items-center gap-2 rounded-xl border px-4 py-2 text-[13px] font-semibold transition ${
        rating === value ? 'border-orange-400 bg-orange-500/15 text-white' : 'border-white/10 bg-white/[0.03] text-ink-200 hover:border-white/20 hover:text-white'
      }`}
    >
      <Icon className="size-4" aria-hidden />
      {label}
    </button>
  )

  return (
    <Card className="space-y-3">
      <div>
        <h2 className="text-[15px] font-semibold text-white">How was this plan?</h2>
        <p className="text-[13px] text-ink-400">One tap helps make Safarnaama better. No name or email needed.</p>
      </div>
      <div className="flex flex-wrap gap-2" role="group" aria-label="Rate this plan">
        {thumb('up', ThumbsUp, 'Useful')}
        {thumb('down', ThumbsDown, 'Not quite')}
      </div>
      {rating && (
        <div className="space-y-2">
          <label htmlFor={`fb-${trip.id}`} className="block text-[13px] text-ink-300">
            {rating === 'up' ? 'What worked best? (optional)' : 'What was wrong or missing? (optional)'}
          </label>
          <textarea
            id={`fb-${trip.id}`}
            value={comment}
            maxLength={500}
            rows={3}
            onChange={(e) => setComment(e.target.value)}
            placeholder={rating === 'up' ? 'The sunrise timing, the food stops…' : 'A place was closed, the days felt rushed…'}
            className="w-full rounded-xl border border-white/10 bg-white/[0.03] px-3 py-2 text-[13px] text-white placeholder:text-ink-500 focus:border-orange-400 focus:outline-none"
          />
          <p className="text-[12px] text-ink-500">Please don't include personal details.</p>
          {error && <p role="alert" className="text-[13px] text-rose-400">{error}</p>}
          <Button accent={ACCENT} busy={busy} disabled={busy} onClick={() => void send()}>
            Send feedback
          </Button>
        </div>
      )}
    </Card>
  )
}

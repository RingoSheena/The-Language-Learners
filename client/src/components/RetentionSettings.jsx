import { useEffect, useMemo, useState } from 'react'
import { getSettings, updateSettings } from '../lib/flashcardsApi.js'
import { averageReviews, passIntervals } from '../retentionPreview.js'
import { DEFAULT_RETENTION } from '../../../shared/srs.js'
import { forgettingMultiplier } from '../../../shared/personalSchedule.js'
import './RetentionSettings.css'

// Target recall choices, within shared/srs.js's MIN_RETENTION..MAX_RETENTION
const RETENTION_OPTIONS = [0.7, 0.75, 0.8, 0.85, 0.9, 0.93, 0.95, 0.97]

const percent = (value) => `${Math.round(value * 100)}%`

// "4 days", "5 months", "2 years"
function formatInterval(days) {
  const plural = (count, unit) => `${count} ${unit}${count === 1 ? '' : 's'}`
  if (days < 31) return plural(days, 'day')
  if (days < 365) return plural(Math.round(days / 30), 'month')
  return plural(Math.round(days / 365), 'year')
}

// Shows what each target recall costs and buys: reviews per new card over
// its first year (bars), and how soon a remembered card comes back.
function RetentionPreview({ selected }) {
  // Simulates every option once; quick (~15ms each), but no need to repeat it
  const workloads = useMemo(
    () => RETENTION_OPTIONS.map((value) => ({ value, reviews: averageReviews(value) })),
    []
  )
  const busiest = Math.max(...workloads.map(({ reviews }) => reviews))
  const current = workloads.find(({ value }) => value === selected)

  return (
    <figure className="retention-preview">
      <figcaption>Reviews per new card in its first year</figcaption>
      <div className="retention-preview-bars">
        {workloads.map(({ value, reviews }) => (
          <div
            key={value}
            className={`retention-preview-bar${value === selected ? ' retention-preview-bar-selected' : ''}`}
            title={`${percent(value)}: about ${reviews.toFixed(1)} reviews`}
          >
            <span className="retention-preview-track">
              <span
                className="retention-preview-fill"
                style={{ height: `${(reviews / busiest) * 100}%` }}
              >
                <span className="retention-preview-value">{Math.round(reviews)}</span>
              </span>
            </span>
            <span className="retention-preview-label">{percent(value)}</span>
          </div>
        ))}
      </div>
      {current && (
        <p className="retention-help">
          At {percent(selected)}, a new card takes about{' '}
          <strong>{Math.round(current.reviews)} reviews</strong> in its first year,
          and you’d forget about{' '}
          <strong>{Math.round((1 - selected) * 100)} in 100</strong> cards when
          they come up. A card you keep remembering comes back after{' '}
          {passIntervals(selected, 4).map(formatInterval).join(', then ')}.
        </p>
      )}
    </figure>
  )
}

// Reviews of seen-before cards it takes before the estimate means much
const SETTLED_REVIEWS = 30

// What adaptive scheduling has learned so far, in words
function memorySummary({ memory }) {
  if (memory.reviews < SETTLED_REVIEWS) {
    return `Still learning: it has ${memory.reviews} of about ${SETTLED_REVIEWS} reviews it needs before your schedule changes much.`
  }
  const multiplier = forgettingMultiplier(memory)
  const times = multiplier >= 10 || multiplier < 0.1 ? multiplier.toPrecision(1) : multiplier.toFixed(1)
  if (Math.abs(Math.log(multiplier)) < 0.1) {
    return `From ${memory.reviews} reviews: you remember about as long as the average learner, so your intervals stay close to the standard ones.`
  }
  return multiplier > 1
    ? `From ${memory.reviews} reviews: you remember about ${times}× as long as the average learner, so your cards come back about ${times}× later.`
    : `From ${memory.reviews} reviews: you forget faster than the average learner, so your cards come back sooner, at about ${times}× the standard interval.`
}

// The review schedule panel on the flashcard settings page. onChange
// hears the saved settings, so the page's previews can use them.
export default function RetentionSettings({ onChange }) {
  const [settings, setSettings] = useState(null)
  const desiredRetention = settings?.desiredRetention ?? null
  const [status, setStatus] = useState('') // '' | 'saving' | 'saved' | error message

  useEffect(() => {
    let cancelled = false

    getSettings()
      .then((loaded) => {
        if (!cancelled) setSettings(loaded)
      })
      .catch((err) => {
        console.error('Failed to load settings:', err)
        if (!cancelled) setStatus('Your settings could not be loaded.')
      })

    return () => {
      cancelled = true
    }
  }, [])

  async function save(changes) {
    const previous = settings
    setSettings({ ...settings, ...changes })
    setStatus('saving')

    try {
      const saved = await updateSettings(changes)
      setSettings(saved)
      onChange?.(saved)
      setStatus('saved')
    } catch (err) {
      console.error('Failed to save settings:', err)
      setSettings(previous)
      setStatus(err.message)
    }
  }

  const changeRetention = (event) => save({ desiredRetention: Number(event.target.value) })
  const changePersonal = (event) => save({ personalSchedule: event.target.checked })

  return (
    <section className="flashcards-panel retention-settings" aria-labelledby="retention-settings-title">
      <div className="flashcards-panel-header">
        <h2 className="flashcards-panel-title" id="retention-settings-title">
          Review schedule
        </h2>
        {status && (
          <p className={`retention-status${status === 'saving' || status === 'saved' ? '' : ' retention-status-error'}`}>
            {status === 'saving' ? 'Saving…' : status === 'saved' ? 'Saved' : status}
          </p>
        )}
      </div>

      <div className="setting-options">
        <div className="setting-option">
          <h3>
            <label htmlFor="target-recall">Target recall</label>
          </h3>
          <p className="setting-option-help">
            How likely you should be to remember a card when it comes up for
            review. Lower means fewer reviews but more forgetting; higher means
            you remember more but review much more often. Changes apply to each
            card from its next review.
          </p>
          <select
            id="target-recall"
            className="setting-select"
            value={desiredRetention ?? ''}
            onChange={changeRetention}
            disabled={desiredRetention === null || status === 'saving'}
          >
            {desiredRetention === null && <option value="">Loading…</option>}
            {RETENTION_OPTIONS.map((value) => (
              <option key={value} value={value}>
                {percent(value)}
                {value === DEFAULT_RETENTION ? ' (recommended)' : ''}
              </option>
            ))}
          </select>
        </div>

        <div className="setting-option">
          {desiredRetention !== null ? (
            <RetentionPreview selected={desiredRetention} />
          ) : (
            <p className="setting-option-help">Loading…</p>
          )}
        </div>

        <div className="setting-option">
          <h3>
            <label className="setting-checkbox" htmlFor="personal-schedule">
              <input
                id="personal-schedule"
                type="checkbox"
                checked={settings?.personalSchedule ?? true}
                onChange={changePersonal}
                disabled={settings === null || status === 'saving'}
              />
              Adapt to how fast I forget
            </label>
          </h3>
          <p className="setting-option-help">
            Everyone forgets at a different rate. With this on, Yomu learns yours
            from your reviews and stretches or shortens your intervals so you
            really do remember about {desiredRetention !== null ? percent(desiredRetention) : 'your target'} of
            cards. It keeps learning while this is off.
          </p>
          {settings && <p className="setting-option-help">{memorySummary(settings)}</p>}
        </div>
      </div>
    </section>
  )
}

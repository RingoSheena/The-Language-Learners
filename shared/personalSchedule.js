// Personal schedule settings: how fast this learner forgets compared with
// FSRS's defaults, learned from their own reviews. Port of ml/yomu_ml/
// personal.py, which is where the method is evaluated (see ml/README.md).
//
// FSRS gives every card a stability S. A learner shifts it by
//   log S_personal = log S + u . z,   z = [1, frequency, length, kanji]
// u[0] is how fast they forget overall (positive: remembers longer); the
// others are how much rare, long or kanji-heavy words cost them. The card's
// own FSRS state never changes; only the interval does (see srs.js
// reviewCard's personalOffset).
//
// u is a Gaussian belief, a mean and a covariance, saved on the account as
// "memory". It starts at the prior below and each review moves it by one
// Bayesian update (an extended Kalman filter step). The overall setting's
// variance also grows with time (drift), at most a day's worth between two
// reviews, so it can follow a learner who changes. Per day, not per
// review: someone doing hundreds of reviews a day would otherwise only
// remember their last few dozen, and intervals would swing within a session.
//
// Pure functions, no React and no network, shared by the server (which
// saves the belief) and the client (interval previews).

import { DEFAULT_RETENTION, reviewCard } from './srs.js'

export const SETTINGS = ['forgetting', 'frequency', 'length', 'kanji']

// Prior spread of each setting, and drift per day, from ml/ (train.py's
// robust prior on Anki learners, tuned drift). The word settings have no
// public data to learn from, so they start narrow and only move with a
// learner's own reviews.
const PRIOR_SD = [1.7, 0.3, 0.3, 0.3]
const DRIFT = 0.03
// Rank given to a word the frequency list doesn't have: rare
const UNRANKED = 200000
// The update is only defined across days, like FSRS's; a card failed and
// seen again in the same session teaches nothing about forgetting speed.
const MIN_ELAPSED_DAYS = 1

const FSRS_DECAY = 0.1542
const DAY_MS = 24 * 60 * 60 * 1000
const KANJI = /[㐀-鿿]/g

export function defaultMemory() {
  return {
    mean: SETTINGS.map(() => 0),
    covariance: SETTINGS.map((_, i) => SETTINGS.map((_, j) => (i === j ? PRIOR_SD[i] ** 2 : 0))),
    reviews: 0,
    updatedAt: null, // when a review last changed it
  }
}

// A saved belief, or the prior when there's none or it's malformed
export function readMemory(saved) {
  const k = SETTINGS.length
  const ok =
    saved &&
    Array.isArray(saved.mean) && saved.mean.length === k && saved.mean.every(Number.isFinite) &&
    Array.isArray(saved.covariance) && saved.covariance.length === k &&
    saved.covariance.every((row) => Array.isArray(row) && row.length === k && row.every(Number.isFinite))
  if (!ok) return defaultMemory()
  return { mean: saved.mean, covariance: saved.covariance, reviews: saved.reviews ?? 0, updatedAt: saved.updatedAt ?? null }
}

// z for a card: its word features, centered and scaled to roughly unit
// size, the same way as ml/yomu_ml/data.py's word_features.
//   frequency -- JPDB rank, null when the word isn't ranked
export function wordInputs(japanese = '', frequency = null) {
  const rank = Number.isFinite(frequency) && frequency > 0 ? frequency : UNRANKED
  const length = Math.min([...japanese].length, 8)
  const kanji = Math.min((japanese.match(KANJI) ?? []).length, 5)
  return [1, Math.log10(rank) - 4, (length - 2.5) / 1.5, kanji - 1]
}

const dot = (a, b) => a.reduce((sum, x, i) => sum + x * b[i], 0)
const times = (matrix, vector) => matrix.map((row) => dot(row, vector))

// How much to shift this card's log stability: 0 for the average learner
export function personalOffset(memory, z) {
  return dot(readMemory(memory).mean, z)
}

// Days of drift since the belief last changed: at most 1
function driftDays(memory, now) {
  if (!memory.updatedAt) return 1
  const days = (new Date(now) - new Date(memory.updatedAt)) / DAY_MS
  return Number.isFinite(days) ? Math.min(Math.max(days, 0), 1) : 1
}

// The belief after one review, or the same belief when the review can't
// teach anything (the card's first review, or one on the same day).
//   stability    -- the card's FSRS stability before the review
//   elapsedDays  -- days since its previous review
//   recalled     -- whether it was passed
//   now          -- when the review happened
export function updateMemory(saved, z, stability, elapsedDays, recalled, now = new Date()) {
  const memory = readMemory(saved)
  if (!(stability > 0) || !(elapsedDays >= MIN_ELAPSED_DAYS)) return memory

  // Drift: the overall setting becomes a little less certain with time
  const drift = DRIFT * driftDays(memory, now)
  const covariance = memory.covariance.map((row, i) => row.map((v, j) => v + (i === 0 && j === 0 ? drift : 0)))

  const logS = Math.log(stability) + dot(memory.mean, z)
  const factor = Math.pow(0.9, -1 / FSRS_DECAY) - 1
  const a = factor * elapsedDays * Math.exp(-logS)
  const p = Math.min(Math.max(Math.pow(1 + a, -FSRS_DECAY), 1e-6), 1 - 1e-6)
  // How recall moves with log S, then this review's gradient and Fisher
  // information in log S
  const dpds = (p * FSRS_DECAY * a) / (1 + a)
  const gradient = (((recalled ? 1 : 0) - p) / (p * (1 - p))) * dpds
  const information = (dpds * dpds) / (p * (1 - p))

  // Rank-one update of the covariance (Sherman-Morrison form of adding
  // information * z z' to the precision), then the mean moves by it
  const pz = times(covariance, z)
  const denominator = 1 + information * dot(z, pz)
  const next = covariance.map((row, i) => row.map((v, j) => v - (information * pz[i] * pz[j]) / denominator))
  const step = times(next, z)
  return {
    mean: memory.mean.map((m, i) => m + step[i] * gradient),
    covariance: next,
    reviews: memory.reviews + 1,
    updatedAt: new Date(now).toISOString(),
  }
}

// How long this learner remembers compared with the average, overall: a
// multiplier on every interval, for display
export function forgettingMultiplier(memory) {
  return Math.exp(readMemory(memory).mean[0])
}

// The new schedule for a graded card, and the belief after this review,
// computed the same way on the server (which saves both) and the client
// (interval previews, and scheduling before the server answers). The
// review is learned from first, so it counts toward its own interval.
//   card     -- a flashcard, with its JPDB frequency rank (null if unranked)
//   settings -- { desiredRetention, personalSchedule, memory }: the belief
//               keeps learning when personalSchedule is off, but the
//               interval only uses it when it's on
//   learn    -- false for reviews that aren't saved (premade decks)
export function scheduleReview(card, grade, now, settings = {}, { learn = true } = {}) {
  const z = wordInputs(card.japanese, card.frequency)
  const elapsedDays = card.lastReviewedAt ? (new Date(now) - new Date(card.lastReviewedAt)) / DAY_MS : 0
  const memory = learn
    ? updateMemory(settings.memory, z, card.stability, elapsedDays, grade !== 'fail', now)
    : readMemory(settings.memory)
  const schedule = reviewCard(card, grade, now, {
    desiredRetention: settings.desiredRetention ?? DEFAULT_RETENTION,
    personalOffset: settings.personalSchedule === false ? 0 : personalOffset(memory, z),
  })
  return { schedule, memory }
}

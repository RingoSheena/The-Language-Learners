import test from 'node:test'
import assert from 'node:assert/strict'
import {
  defaultMemory,
  forgettingMultiplier,
  personalOffset,
  readMemory,
  scheduleReview,
  updateMemory,
  wordInputs,
} from './personalSchedule.js'
import { reviewCard } from './srs.js'

const NOW = new Date('2026-01-10T12:00:00Z')
const DAY = 24 * 60 * 60 * 1000
const AVERAGE_WORD = [1, 0, 0, 0]

// Reviews of cards due at their FSRS interval: recall then should be about
// 90% for an average learner.
// One review a day from NOW, unless minutes apart is given
function reviews(memory, outcomes, stability = 10, { minutesApart = 24 * 60 } = {}) {
  outcomes.forEach((recalled, i) => {
    const at = new Date(NOW.getTime() + i * minutesApart * 60 * 1000)
    memory = updateMemory(memory, AVERAGE_WORD, stability, stability, recalled, at)
  })
  return memory
}

test('a new learner starts as the average learner', () => {
  const memory = defaultMemory()
  assert.equal(personalOffset(memory, wordInputs('食べる', 500)), 0)
  assert.equal(forgettingMultiplier(memory), 1)
  assert.equal(memory.reviews, 0)
})

test('failing more than expected shortens intervals, passing everything lengthens them', () => {
  const struggling = reviews(defaultMemory(), Array.from({ length: 60 }, (_, i) => i % 2 === 0))
  const breezing = reviews(defaultMemory(), Array.from({ length: 60 }, () => true))
  assert.ok(forgettingMultiplier(struggling) < 0.6)
  assert.ok(forgettingMultiplier(breezing) > 1.2)
  assert.equal(struggling.reviews, 60)
})

test('a few bad reviews barely move a belief built on many', () => {
  const steady = reviews(defaultMemory(), Array.from({ length: 300 }, (_, i) => i % 10 !== 0))
  const afterBadDay = reviews(steady, [false, false, false])
  const freshBadDay = reviews(defaultMemory(), [false, false, false])
  const moved = steady.mean[0] - afterBadDay.mean[0]
  assert.ok(moved > 0)
  assert.ok(moved < -freshBadDay.mean[0] / 2)
})

test('a long session does not make intervals swing', () => {
  // A month of 100 reviews a day, then a 400-review session 10 seconds
  // apart, 90% of all of them passed at random
  let seed = 1
  const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647
  const session = (memory, day, n) => {
    const multipliers = []
    for (let i = 0; i < n; i++) {
      const at = new Date(NOW.getTime() + day * DAY + i * 10 * 1000)
      memory = updateMemory(memory, AVERAGE_WORD, 10, 10, random() < 0.9, at)
      multipliers.push(forgettingMultiplier(memory))
    }
    return { memory, multipliers }
  }
  let memory = defaultMemory()
  for (let day = 0; day < 30; day++) memory = session(memory, day, 100).memory
  const { multipliers } = session(memory, 30, 400)
  assert.ok(Math.max(...multipliers) / Math.min(...multipliers) < 1.5)
})

test('first reviews and same-day reviews leave the belief alone', () => {
  const memory = defaultMemory()
  assert.deepEqual(updateMemory(memory, AVERAGE_WORD, null, 0, false), memory)
  assert.deepEqual(updateMemory(memory, AVERAGE_WORD, 5, 0.2, false), memory)
})

test('word settings only move with word features', () => {
  const memory = reviews(defaultMemory(), Array.from({ length: 50 }, () => false))
  assert.deepEqual(memory.mean.slice(1), [0, 0, 0])
  const kanjiHeavy = wordInputs('漢字検定', 30000)
  let learning = defaultMemory()
  for (let i = 0; i < 80; i++) {
    learning = updateMemory(learning, kanjiHeavy, 10, 10, false)
    learning = updateMemory(learning, AVERAGE_WORD, 10, 10, true)
  }
  assert.ok(personalOffset(learning, kanjiHeavy) < personalOffset(learning, AVERAGE_WORD))
})

test('word inputs follow the model: rank, length and kanji, clipped', () => {
  assert.deepEqual(wordInputs('する', 10000), [1, 0, -1 / 3, -1])
  assert.deepEqual(wordInputs('猫', null), [1, Math.log10(200000) - 4, -1, 0])
  assert.equal(wordInputs('あいうえおかきくけこ', 1)[2], (8 - 2.5) / 1.5)
})

test('a malformed saved belief falls back to the prior', () => {
  assert.deepEqual(readMemory({ mean: [1, 2], covariance: [] }), defaultMemory())
  assert.deepEqual(readMemory(null), defaultMemory())
})

test('the personal offset stretches or shrinks the interval, not the saved stability', () => {
  const card = {
    dueAt: NOW.toISOString(), intervalDays: 10, stability: 10, difficulty: 5, lapses: 0,
    lastReviewedAt: new Date(NOW.getTime() - 10 * DAY).toISOString(),
  }
  const plain = reviewCard(card, 'medium', NOW)
  const longer = reviewCard(card, 'medium', NOW, { personalOffset: Math.log(2) })
  const shorter = reviewCard(card, 'medium', NOW, { personalOffset: -Math.log(2) })
  assert.equal(longer.stability, plain.stability)
  assert.ok(Math.abs(longer.intervalDays - 2 * plain.intervalDays) <= 1)
  assert.ok(Math.abs(shorter.intervalDays - plain.intervalDays / 2) <= 1)
  assert.equal(reviewCard(card, 'fail', NOW, { personalOffset: 1 }).intervalDays, 0)
})

test('scheduleReview learns from the review, then schedules with what it learned', () => {
  const card = {
    japanese: '猫', frequency: 2000, dueAt: NOW.toISOString(), intervalDays: 10, stability: 10, difficulty: 5,
    lapses: 0, lastReviewedAt: new Date(NOW.getTime() - 10 * DAY).toISOString(),
  }
  const breezing = reviews(defaultMemory(), Array.from({ length: 80 }, () => true))
  const settings = { desiredRetention: 0.9, personalSchedule: true, memory: breezing }

  const on = scheduleReview(card, 'medium', NOW, settings)
  const off = scheduleReview(card, 'medium', NOW, { ...settings, personalSchedule: false })
  const plain = reviewCard(card, 'medium', NOW)
  assert.ok(on.schedule.intervalDays > plain.intervalDays)
  assert.equal(off.schedule.intervalDays, plain.intervalDays)
  // It keeps learning while turned off
  assert.deepEqual(off.memory, on.memory)
  assert.equal(on.memory.reviews, 81)

  const deck = scheduleReview(card, 'medium', NOW, settings, { learn: false })
  assert.equal(deck.memory.reviews, 80)
})

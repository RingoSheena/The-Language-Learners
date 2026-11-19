import test from 'node:test'
import assert from 'node:assert/strict'
import { accuracy, findAnswer, parseExamples } from './senseEval.js'

const KAKERU = [
  'to hang up (e.g. a coat, a picture on the wall)',
  'to put on (e.g. a blanket), to put on top of',
  'to put on (glasses, etc.), to wear (a necklace, etc.)',
  'to make (a call)',
]

test('parseExamples reads one example per line, skipping blanks and comments', () => {
  const examples = parseExamples(
    '# seed set\n{"word":"手","sentence":"手を洗う。","answer":"hand"}\n\n{"word":"掛ける","sentence":"電話を掛けた。","answer":"call"}\n'
  )
  assert.deepEqual(
    examples.map((example) => example.word),
    ['手', '掛ける']
  )
})

test('parseExamples rejects an example missing a field', () => {
  assert.throws(() => parseExamples('{"word":"手","sentence":"手を洗う。"}'), /no answer/)
})

test('findAnswer prefers an exact match', () => {
  assert.equal(findAnswer(['hand', 'hand, arm'], 'hand'), 0)
})

test('findAnswer accepts a piece only one sense contains', () => {
  assert.equal(findAnswer(KAKERU, 'GLASSES'), 2)
  assert.equal(findAnswer(KAKERU, 'to put on'), -1)
  assert.equal(findAnswer(KAKERU, 'flattery'), -1)
})

test('accuracy counts examples whose top sense is the answer', () => {
  assert.deepEqual(accuracy([{ top: 0, answer: 0 }, { top: 2, answer: 1 }]), { correct: 1, total: 2, accuracy: 0.5 })
  assert.deepEqual(accuracy([]), { correct: 0, total: 0, accuracy: 0 })
})

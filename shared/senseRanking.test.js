import test from 'node:test'
import assert from 'node:assert/strict'
import { flattenSenses, MAX_SENTENCE_LENGTH, rankDefinitions, sentenceAround } from './senseRanking.js'

const JOUZU = [
  { r: 'じょうず', gloss: ['skillful, proficient', 'flattery'] },
  { r: 'うわて', gloss: ['upper part', 'upper stream', 'skillful, superior'] },
]

test('sentenceAround finds the sentence holding the character', () => {
  const text = '雨が降った。彼は英語が上手だ！それで終わり'
  assert.equal(sentenceAround(text, text.indexOf('上')), '彼は英語が上手だ！')
  assert.equal(sentenceAround(text, 0), '雨が降った。')
  assert.equal(sentenceAround(text, text.length - 1), 'それで終わり')
})

test('sentenceAround treats line breaks as sentence ends', () => {
  assert.equal(sentenceAround('第一章\n眼鏡を掛けた', 6), '眼鏡を掛けた')
})

test('sentenceAround cuts a long sentence down around the word', () => {
  const text = 'あ'.repeat(300) + '猫' + 'い'.repeat(300)
  const sentence = sentenceAround(text, 300)
  assert.equal(sentence.length, MAX_SENTENCE_LENGTH)
  assert.ok(sentence.includes('猫'))
})

test('flattenSenses lists every sense in popup order', () => {
  assert.deepEqual(flattenSenses(JOUZU), [
    'skillful, proficient',
    'flattery',
    'upper part',
    'upper stream',
    'skillful, superior',
  ])
  assert.deepEqual(flattenSenses([{ r: null }]), [])
})

test('rankDefinitions puts the best-fitting sense and its entry first', () => {
  const ranked = rankDefinitions(JOUZU, [0.1, 0.2, 0.5, 0.1, 0.3], 0)
  assert.deepEqual(
    ranked.map((def) => [def.r, def.gloss]),
    [
      ['うわて', ['upper part', 'skillful, superior', 'upper stream']],
      ['じょうず', ['flattery', 'skillful, proficient']],
    ]
  )
})

test('rankDefinitions keeps dictionary order for near-ties', () => {
  const ranked = rankDefinitions(JOUZU, [0.3, 0.31, 0.2, 0.2, 0.2], 0.02)
  assert.equal(ranked[0].r, 'じょうず')
  assert.deepEqual(ranked[0].gloss, ['skillful, proficient', 'flattery'])
})

test('rankDefinitions keeps the rest of each entry', () => {
  const [def] = rankDefinitions([{ r: 'て', gloss: ['hand', 'worker'], pos: ['n'], c: 0 }], [0.1, 0.4], 0)
  assert.deepEqual(def, { r: 'て', gloss: ['worker', 'hand'], pos: ['n'], c: 0 })
})

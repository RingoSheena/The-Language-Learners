// Measures how often the definition popup's first meaning is the one that
// fits the sentence, with the frequency order alone (what the popup showed
// before context ranking) and with context ranking, against hand-labeled
// examples (see src/senseEval.js for the format, and labelSenses.js for a
// quick way to make them).
//
//   npm run eval:senses                       -- eval/senses.jsonl
//   npm run eval:senses -- path/to/file.jsonl
//   npm run eval:senses -- --verbose          -- also list every example
//                                                the ranking changed
//
// Context ranking is scored at several priors (see SENSE_PRIOR in
// shared/senseRanking.js), to help pick one. Needs the dictionary (npm run
// dictionary); the model is downloaded on first use.
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { lookupTerms } from '../src/dictionary.js'
import { accuracy, findAnswer, parseExamples } from '../src/senseEval.js'
import { scoreSenses, SENSE_MODEL } from '../src/senseEmbeddings.js'
import { flattenSenses, rankDefinitions, SENSE_PRIOR } from '../../shared/senseRanking.js'

const PRIORS = [...new Set([0, 0.01, 0.02, 0.03, 0.05, 0.1, SENSE_PRIOR])].sort((a, b) => a - b)
const DEFAULT_FILE = fileURLToPath(new URL('../eval/senses.jsonl', import.meta.url))

const args = process.argv.slice(2)
const verbose = args.includes('--verbose')
const file = args.find((arg) => !arg.startsWith('--')) ?? DEFAULT_FILE

const examples = parseExamples(readFileSync(file, 'utf8'))
const lookup = lookupTerms([...new Set(examples.map((example) => example.word))])
if (!lookup) {
  console.error('The dictionary is not installed. Run npm run dictionary first.')
  process.exit(1)
}

const scored = []
let singleSense = 0
for (const example of examples) {
  const defs = lookup.entries[example.word] ?? []
  const senses = flattenSenses(defs)
  const answerIndex = findAnswer(senses, example.answer)
  if (answerIndex < 0) {
    console.error(`Skipping ${example.word}: "${example.answer}" doesn't name exactly one of its ${senses.length} senses`)
    continue
  }
  // With one sense there's nothing to rank
  if (senses.length < 2) {
    singleSense++
    continue
  }
  scored.push({ example, defs, senses, answer: senses[answerIndex], scores: await scoreSenses(example.sentence, senses) })
}

const percent = (x) => `${(x * 100).toFixed(1)}%`
const line = (label, { correct, total, accuracy: share }) =>
  console.log(`  ${label.padEnd(30)} ${String(correct).padStart(4)} / ${total}  ${percent(share)}`)

const topWith = (item, prior) => flattenSenses(rankDefinitions(item.defs, item.scores, prior))[0]
const baseline = scored.map((item) => ({ top: item.senses[0], answer: item.answer }))

console.log(`\n${scored.length} examples with more than one sense (${singleSense} with one skipped)`)
console.log(`Model: ${SENSE_MODEL}\n`)
line('Chance (random sense)', {
  correct: Math.round(scored.reduce((sum, item) => sum + 1 / item.senses.length, 0)),
  total: scored.length,
  accuracy: scored.length ? scored.reduce((sum, item) => sum + 1 / item.senses.length, 0) / scored.length : 0,
})
line('Frequency order only', accuracy(baseline))
for (const prior of PRIORS) {
  const label = `Context ranking, prior ${prior}${prior === SENSE_PRIOR ? ' *' : ''}`
  line(label, accuracy(scored.map((item) => ({ top: topWith(item, prior), answer: item.answer }))))
}
console.log('  (* the prior the popup uses)')

// Where the popup's prior helped and hurt compared with frequency order
let fixed = 0
let broke = 0
for (const item of scored) {
  const before = item.senses[0] === item.answer
  const top = topWith(item, SENSE_PRIOR)
  const after = top === item.answer
  if (before !== after) {
    if (after) fixed++
    else broke++
    if (verbose) {
      console.log(`\n${after ? 'FIXED' : 'BROKE'}  ${item.example.word}  ${item.example.sentence}`)
      console.log(`  answer: ${item.answer}`)
      console.log(`  shown:  ${top}`)
    }
  }
}
console.log(`\nAt prior ${SENSE_PRIOR}: ${fixed} fixed, ${broke} broken compared with frequency order`)

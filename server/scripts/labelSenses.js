// A quick way to hand-label examples for npm run eval:senses. Give it a
// text file with one word and the sentence it appears in per line,
// separated by a tab, like
//
//   掛ける	眼鏡を掛けて新聞を読んだ。
//
// (the word in its dictionary form, as the popup shows it). For each line
// it lists the word's senses and asks which one fits; the answers are added
// to eval/senses.jsonl, or the file given second. Lines that already have
// an answer are skipped, so it's safe to stop and run it again.
//
//   npm run label:senses -- sentences.tsv [eval/senses.jsonl]
import { appendFileSync, existsSync, mkdirSync, readFileSync } from 'node:fs'
import { dirname } from 'node:path'
import { createInterface } from 'node:readline/promises'
import { fileURLToPath } from 'node:url'
import { lookupTerms } from '../src/dictionary.js'
import { parseExamples } from '../src/senseEval.js'
import { flattenSenses } from '../../shared/senseRanking.js'

const [input, output = fileURLToPath(new URL('../eval/senses.jsonl', import.meta.url))] = process.argv.slice(2)
if (!input) {
  console.error('Usage: npm run label:senses -- sentences.tsv [eval/senses.jsonl]')
  process.exit(1)
}

const pairs = readFileSync(input, 'utf8')
  .split('\n')
  .map((line) => line.trim().split('\t'))
  .filter(([word, sentence]) => word && sentence)
const done = new Set(
  existsSync(output) ? parseExamples(readFileSync(output, 'utf8')).map((e) => `${e.word}\t${e.sentence}`) : []
)
const todo = pairs.filter(([word, sentence]) => !done.has(`${word}\t${sentence}`))

const lookup = lookupTerms([...new Set(todo.map(([word]) => word))])
if (!lookup) {
  console.error('The dictionary is not installed. Run npm run dictionary first.')
  process.exit(1)
}

mkdirSync(dirname(output), { recursive: true })
const rl = createInterface({ input: process.stdin, output: process.stdout })
console.log(`${todo.length} to label (${pairs.length - todo.length} already done). Enter a number, s to skip, q to quit.`)

for (const [n, [word, sentence]] of todo.entries()) {
  const senses = flattenSenses(lookup.entries[word] ?? [])
  if (senses.length < 2) {
    console.log(`\n${word}: ${senses.length ? 'only one sense' : 'not in the dictionary'}, skipped`)
    continue
  }

  console.log(`\n[${n + 1}/${todo.length}] ${word}    ${sentence}`)
  senses.forEach((sense, i) => console.log(`  ${String(i + 1).padStart(2)}. ${sense}`))

  let answer
  while (answer === undefined) {
    const reply = (await rl.question('> ')).trim().toLowerCase()
    if (reply === 'q') {
      rl.close()
      process.exit(0)
    }
    if (reply === 's') break
    const choice = Number(reply)
    if (Number.isInteger(choice) && choice >= 1 && choice <= senses.length) answer = senses[choice - 1]
  }
  if (answer !== undefined) appendFileSync(output, JSON.stringify({ word, sentence, answer }) + '\n')
}
rl.close()

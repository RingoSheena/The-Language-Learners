// Scoring the context ranking against hand-labeled sentences, for
// scripts/evalSenses.js and scripts/labelSenses.js. Pure functions, so
// they're easy to test; the scripts do the file, database and model work.
//
// A labeled example is one line of JSON:
//   { "word": "掛ける", "sentence": "眼鏡を掛けて新聞を読んだ。", "answer": "to put on (glasses, etc.)" }
// word is the dictionary form the popup looks up, and answer is the sense
// that fits: the whole sense as JMdict words it, or a piece of it that no
// other sense of the word shares.

// Labeled examples from a .jsonl file's text. Blank lines and lines
// starting with # are skipped.
export function parseExamples(text) {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith('#'))
    .map((line, i) => {
      const example = JSON.parse(line)
      for (const key of ['word', 'sentence', 'answer']) {
        if (typeof example[key] !== 'string' || !example[key]) {
          throw new Error(`Example ${i + 1} has no ${key}: ${line}`)
        }
      }
      return example
    })
}

// The index of the sense answer names: an exact match, or else the only
// sense containing it (ignoring case). -1 when none or several do.
export function findAnswer(senses, answer) {
  const exact = senses.indexOf(answer)
  if (exact >= 0) return exact
  const needle = answer.toLowerCase()
  const matches = senses.flatMap((sense, i) => (sense.toLowerCase().includes(needle) ? [i] : []))
  return matches.length === 1 ? matches[0] : -1
}

// Share of examples whose top sense is the answer, as { correct, total, accuracy }
export function accuracy(results) {
  const correct = results.filter((result) => result.top === result.answer).length
  return { correct, total: results.length, accuracy: results.length ? correct / results.length : 0 }
}

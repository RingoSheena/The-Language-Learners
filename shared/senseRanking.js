// Ordering a word's meanings by how well each fits the sentence it was
// read in, shared by the client (the reader's definition popup) and the
// server (scripts/evalSenses.js). The server scores each meaning against
// the sentence with a multilingual sentence-embedding model (see
// server/src/senseEmbeddings.js); these functions turn those scores into
// the order the popup shows.

// How far a meaning's similarity to the sentence has to beat each meaning
// listed before it to move ahead of it. The dictionary order (most
// frequent word first, then JMdict's own order of senses, most common
// first) is a good guess on its own, and similarity scores are noisy, so a
// meaning only jumps the queue when it fits clearly better. Tune it with
// npm run eval:senses in server/.
export const SENSE_PRIOR = 0.02

// The sentence is cut to this many characters around the word, since a
// long one dilutes the context that matters
export const MAX_SENTENCE_LENGTH = 120

const SENTENCE_END = /[。！？!?…\n]/

// The sentence in text that the character at index belongs to: from just
// after the previous sentence end up to and including the next one.
export function sentenceAround(text, index) {
  let start = index
  while (start > 0 && !SENTENCE_END.test(text[start - 1])) start--
  let end = index
  while (end < text.length && !SENTENCE_END.test(text[end])) end++
  if (end < text.length) end++

  if (end - start > MAX_SENTENCE_LENGTH) {
    start = Math.max(start, index - MAX_SENTENCE_LENGTH / 2)
    end = Math.min(end, start + MAX_SENTENCE_LENGTH)
  }
  return text.slice(start, end).trim()
}

// Every meaning of every entry, in the order the popup lists them: one
// string per JMdict sense, which is what the server scores
export function flattenSenses(defs) {
  return defs.flatMap((def) => def.gloss ?? [])
}

// defs reordered by scores (one per flattenSenses string, in that order):
// within each entry the senses go best first, and entries go in order of
// their best sense. Each meaning's score is its similarity minus prior for
// every meaning listed before it, so dictionary order breaks near-ties.
// The first sense of the first entry is the best fit overall.
export function rankDefinitions(defs, scores, prior = SENSE_PRIOR) {
  let position = 0
  const ranked = defs.map((def, i) => {
    const senses = (def.gloss ?? []).map((gloss) => {
      const score = scores[position] - prior * position
      position++
      return { gloss, score }
    })
    senses.sort((a, b) => b.score - a.score)
    return { def, i, senses, best: senses[0]?.score ?? -Infinity }
  })

  return ranked
    .sort((a, b) => b.best - a.best || a.i - b.i)
    .map(({ def, senses }) => ({ ...def, gloss: senses.map((sense) => sense.gloss) }))
}

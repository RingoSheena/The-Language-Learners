import { fileURLToPath } from 'node:url'

// Scores how well each English meaning of a word fits the Japanese
// sentence it was read in, with a multilingual sentence-embedding model
// run by transformers.js (ONNX, on the CPU). Both are embedded into the
// same space, so the cosine similarity between the sentence and a meaning
// says how close they are, across languages. shared/senseRanking.js turns
// the scores into the order the popup shows.
//
// The model (about 120 MB) is downloaded from Hugging Face the first time
// it's used and kept in server/models/. Set SENSE_MODEL to try another
// one, or SENSE_RANKING=off to turn context ranking off.
export const SENSE_MODEL = process.env.SENSE_MODEL || 'Xenova/paraphrase-multilingual-MiniLM-L12-v2'
export const SENSE_RANKING_ENABLED = process.env.SENSE_RANKING !== 'off'

const MODEL_DIR = fileURLToPath(new URL('../models/', import.meta.url))

// E5 models are trained with these prefixes and do worse without them
const PREFIXES = /e5/i.test(SENSE_MODEL) ? { sentence: 'query: ', sense: 'passage: ' } : { sentence: '', sense: '' }

// Meanings come up again and again (every lookup of 手 scores the same 13),
// so their embeddings are kept. Each is 384 floats.
const MAX_CACHED = 20000
const senseCache = new Map()

let extractor = null

// Loads the model once; later calls share the same promise. A failed load
// is forgotten, so the next call tries again.
export function loadSenseModel() {
  if (!extractor) {
    extractor = import('@huggingface/transformers')
      .then(({ env, pipeline }) => {
        env.cacheDir = MODEL_DIR
        return pipeline('feature-extraction', SENSE_MODEL, { dtype: 'q8' })
      })
      .catch((error) => {
        extractor = null
        throw error
      })
  }
  return extractor
}

// Normalized embeddings, one array of floats per text. Also used by
// scripts/embedWords.js for the recall model's word features (ml/).
export async function embed(texts) {
  const model = await loadSenseModel()
  const output = await model(texts, { pooling: 'mean', normalize: true })
  return output.tolist()
}

// Vectors are normalized, so their dot product is their cosine similarity
const dot = (a, b) => a.reduce((sum, x, i) => sum + x * b[i], 0)

// One similarity in [-1, 1] per sense, in the order given
export async function scoreSenses(sentence, senses) {
  const uncached = [...new Set(senses.filter((sense) => !senseCache.has(sense)))]
  const vectors = await embed([
    PREFIXES.sentence + sentence,
    ...uncached.map((sense) => PREFIXES.sense + sense),
  ])

  const fresh = new Map(uncached.map((sense, i) => [sense, vectors[i + 1]]))
  const scores = senses.map((sense) => dot(vectors[0], fresh.get(sense) ?? senseCache.get(sense)))

  if (senseCache.size + fresh.size > MAX_CACHED) senseCache.clear()
  for (const [sense, vector] of fresh) senseCache.set(sense, vector)
  return scores
}

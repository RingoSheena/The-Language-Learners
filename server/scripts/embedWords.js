// Embeds words with the same model and settings the server uses for sense
// ranking (src/senseEmbeddings.js), for the recall model in ml/, so the
// features it trains on are exactly what the app will compute.
//
//   node scripts/embedWords.js words.txt words.f32
//
// words.txt has one text per line. words.f32 is the embeddings in the same
// order, as raw little-endian float32, 384 per line.
import { readFileSync, writeFileSync } from 'node:fs'
import { embed } from '../src/senseEmbeddings.js'

const BATCH = 64

const [input, output] = process.argv.slice(2)
if (!input || !output) {
  console.error('Usage: node scripts/embedWords.js words.txt words.f32')
  process.exit(1)
}

const texts = readFileSync(input, 'utf8').split('\n').filter((line) => line !== '')
const chunks = []
for (let start = 0; start < texts.length; start += BATCH) {
  const vectors = await embed(texts.slice(start, start + BATCH))
  chunks.push(Float32Array.from(vectors.flat()))
  process.stderr.write(`\r${Math.min(start + BATCH, texts.length)} / ${texts.length}`)
}
process.stderr.write('\n')
writeFileSync(output, Buffer.concat(chunks.map((chunk) => Buffer.from(chunk.buffer))))

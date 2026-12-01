# Personalized recall model

Research code for replacing Yomu's fixed FSRS-6 schedule with a recall model that adapts to each learner. It trains a population model on public review data, adapts a few personal settings per learner with Bayesian updates, and compares the result with FSRS-6 on held-out learners. The app doesn't use any of this yet.

## The model

- **Population model** (`yomu_ml/model.py`). A GRU reads one card's reviews in order: the days since the last review, the grade, the answer time, and the word's frequency rank, length and kanji count. After each review it outputs the card's memory stability S, in days. Recall *t* days later uses FSRS's forgetting curve, `p = (1 + factor·t/S)^-decay`, so scheduling stays a closed-form solve for the day recall hits the target. The difference from FSRS is that how S changes is learned from data, not set by fixed formulas.
- **Personal settings** (`yomu_ml/personal.py`). Each learner shifts log S by `u · [1, frequency, length, kanji]`. The four settings are how fast this learner forgets overall, and how much rare, long or kanji-heavy words cost them beyond what the population model expects. The settings are a Gaussian belief. It starts at a prior learned from training learners by empirical Bayes. Each review then updates it with a Laplace (extended Kalman filter) step, so the settings move a fair amount early on and less as the evidence builds up.
- **Word difficulty** (`yomu_ml/words.py`). A brand-new card has no reviews, so this model guesses from the word itself how hard it will be. Its inputs are the word's embedding from the multilingual sentence model Yomu already runs, plus its JPDB rank, length and kanji count. It predicts two things: a shift in the word's memory stability, and how long a passing answer will take. Answer time is the second target because it's a denser signal of difficulty than pass/fail. In one learner's collection, passes in the slowest fifth of answer times were failed at the next review 3.7 times as often as passes in the fastest fifth. The model is trained on the words first studied earlier and tested on the newest ones, which is the brand-new-card setting.
- **Baselines** (`yomu_ml/fsrs.py`). FSRS-6 with default parameters is what the app does today. A test checks it against `shared/srs.js` to 1e-9. The second baseline is FSRS-6 refit by gradient descent to each learner's earlier reviews, pulled toward the defaults the way Anki's optimizer is.

## Evaluation

`python -m yomu_ml.evaluate` uses a checkpoint protocol. For each test learner and each N of 50, 200 and 1,000 reviews, every model may learn from the first N reviews. It is then scored on the next 500 with its settings frozen. The output is log loss (the main score), RMSE (bins) as the FSRS benchmark defines it, and AUC. It also shows the personalized model's log-loss difference against each other model, with a 95% bootstrap interval across learners and the share of learners it does better for. Learners, not reviews, are split into train, validation and test, so the population model never sees a test learner.

Two more kinds of row show what live updating adds. **personalized (live)** keeps updating after every review in the window, as the app would. **fsrs-default (live)** and **fsrs-refit (live)** put the same live update of an overall forgetting setting on top of FSRS, so the gain from live updating can be separated from the gain from the model.

The settings may drift: before each review, the forgetting setting's variance grows a little, so it can follow a learner who changes. Anki learners do change a lot. One test learner passed 36% of their first 1,000 reviews and 79% of the next 500. The amount of drift is chosen on the validation learners by how well each next review is predicted.

**Ablations.** Each ablation trains a variant with `train.py` and adds it to the comparison with `--ablation LABEL=PATH`:

- `--arch logistic` replaces the GRU with a weighted sum of review counts, the last grade, interval and answer time, and the word features (like half-life regression).
- `--no-answer-time` is the GRU without answer times.
- No personalization is always in the table, as `population`.

`words.py` reports its own ablations: the base model alone, an overall shift only, hand-picked features (rank, length and kanji count), and the embedding, each with and without the answer-time target.

The evaluation drops same-day repeat reviews of a card, as the FSRS benchmark's main table does. The models predict recall across days.

## Results so far

These come from 500 anki-revlogs-10k users: 350 to train, 50 for validation, and 100 held out for testing. The table shows log loss on each test learner's next 500 reviews after N reviews; lower is better.

| After N reviews | FSRS default | FSRS refit | GRU personalized (live) | FSRS default + live settings |
|---|---|---|---|---|
| 50 | 0.4297 | 0.4476 | 0.3750 | **0.3641** |
| 200 | 0.4166 | 0.4142 | 0.3603 | **0.3534** |
| 1,000 | 0.3911 | 0.3815 | 0.3542 | **0.3498** |

- Live Bayesian personal settings cut log loss by about 8% compared with refitting FSRS (Anki's optimizer) at 1,000 reviews, and by about 19% at 50 reviews, where refitting makes things worse than the defaults.
- With live settings on both, the GRU doesn't beat FSRS at this scale. The gain comes from the personalization, not the neural network.
- On validation log loss, the GRU beats the logistic ablation (0.2560 vs 0.2615) and its own no-answer-time version (0.2582).

## Explainer page

`explainer/index.html` walks through all of this for someone new to spaced repetition, with charts of the results above. It also covers `yomu_ml/workload.py`, which simulates learners to count how many reviews each scheduler saves or costs. To rebuild its data after new runs, run `.venv/Scripts/python -m yomu_ml.workload` and then `.venv/Scripts/python explainer/export_data.py`. To view it locally, serve the folder (`python -m http.server -d explainer`), since it loads `data.json`.

## Data

- `synthetic:N`: simulated learners, each with hidden settings (how fast they forget, how much kanji costs them), who review on the app's FSRS schedule. It checks that the machinery can find a pattern that is really there. It says nothing about real learners.
- `collection:FILE`: one learner's own Anki collection (`collection.anki2`, under `%APPDATA%\Anki2\<profile>\` on Windows). Copy it out of Anki's folder first; it is only ever opened read-only. Only Japanese cards are kept, and each card's word is taken from its note (`Word`, `front`, `Front` and so on), cleaned of HTML and furigana. Its frequency is its JPDB rank from Yomu's `server/dictionary.db`, the same rank the app shows. Word embeddings are computed by `server/scripts/embedWords.js` (so `server/` needs `npm install`) and cached next to the collection.
- `anki:DIR`: a local copy of [anki-revlogs-10k](https://huggingface.co/datasets/open-spaced-repetition/anki-revlogs-10k), about 10,000 Anki users and 727 million reviews. The dataset is gated: log in to Hugging Face, accept its conditions, then download it, for example with `huggingface-cli download open-spaced-repetition/anki-revlogs-10k --repo-type dataset --local-dir data/anki-revlogs-10k`. It's about 15 GB, so if the repo is in a synced folder such as OneDrive, put the dataset somewhere outside it and pass that path instead. Its license allows research use but not redistribution, so `data/` isn't in git. It has no word text, so on Anki data only the overall forgetting setting is learned. The word settings keep their default prior until a learner's Yomu reviews inform them.

## Running it

You need Python 3.11+ and the packages in `requirements.txt`. PyTorch uses the GPU if there is one.

```
cd ml
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt   # .venv/bin/python on macOS/Linux

.venv/Scripts/python -m pytest                             # tests, about 30 s
.venv/Scripts/python -m yomu_ml.train --data synthetic:100 --out runs/synthetic/model.pt
.venv/Scripts/python -m yomu_ml.evaluate --model runs/synthetic/model.pt

.venv/Scripts/python -m yomu_ml.train --data anki:data/anki-revlogs-10k --max-users 500 --out runs/anki/model.pt
.venv/Scripts/python -m yomu_ml.evaluate --model runs/anki/model.pt
```

Ablations, the word model, and your own collection:

```
.venv/Scripts/python -m yomu_ml.train --data anki:data/anki-revlogs-10k --max-users 500 --arch logistic --out runs/anki/logistic.pt
.venv/Scripts/python -m yomu_ml.train --data anki:data/anki-revlogs-10k --max-users 500 --no-answer-time --out runs/anki/no-time.pt
.venv/Scripts/python -m yomu_ml.evaluate --model runs/anki/model.pt --ablation "logistic=runs/anki/logistic.pt" --ablation "no answer time=runs/anki/no-time.pt"

.venv/Scripts/python -m yomu_ml.words --collection data/anki-personal/collection.anki2 --base runs/anki/model.pt
.venv/Scripts/python -m yomu_ml.evaluate --model runs/anki/model.pt --data collection:data/anki-personal/collection.anki2
```

`evaluate` reuses the data source, user limit and seed saved with the model, so it scores exactly the test learners that training held out. Given a different `--data`, such as your own collection, it scores every learner in it, since none of them were trained on. It writes the results to `evaluation.json` next to the model.

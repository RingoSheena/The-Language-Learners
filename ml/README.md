# Learner-adaptive scheduling

Research code behind Yomu's adaptive scheduling. FSRS-6, the scheduler Yomu and Anki use, applies the same 21 settings to every learner. This project adds a few personal settings per learner, mainly how fast they forget, and updates them with a Bayesian filter after every review. It also tests whether a word's text can predict how hard it will be. Everything is evaluated against FSRS-6 on learners held out from training.

The main contribution is the live personal settings on top of FSRS, which the app now uses (`shared/personalSchedule.js`, a port of `yomu_ml/personal.py`; a test keeps the two identical). A neural population model was also built and ablated. At this data scale it didn't beat FSRS once both had personal settings, and it's reported here as a comparison.

`explainer/index.html` explains all of it for someone new to spaced repetition.

## The methods

- **Personal settings** (`yomu_ml/personal.py`). Each learner shifts a card's log stability by `u · [1, frequency, length, kanji]`. The four settings are how fast this learner forgets overall, and how much rare, long or kanji-heavy words cost them. The settings are a Gaussian belief. It starts at a prior learned from the training learners by empirical Bayes, using the median and MAD, since learners differ with heavy tails. Each review then updates it with a Laplace (extended Kalman filter) step. Before each update the forgetting setting's variance grows by a tuned amount (process noise), so the settings can follow a learner who changes. The base model is FSRS-6 with its default settings, or the neural model below.
- **Neural population model** (`yomu_ml/model.py`). A GRU reads one card's reviews in order: the days since the last review, the grade, the answer time, and the word's features. After each review it outputs the card's stability S. Recall uses FSRS's forgetting curve, so scheduling stays a closed-form solve. Its ablations are a logistic model (like half-life regression) and a GRU without answer times.
- **Word difficulty** (`yomu_ml/words.py`). A brand-new card has no reviews, so this model guesses from the word itself how hard it will be. Its inputs are the word's embedding from the multilingual sentence model Yomu already runs, plus its JPDB rank, length and kanji count. It predicts two things: a shift in the word's memory stability, and how long a passing answer will take. Answer time is the second target because it's a denser signal of difficulty than pass/fail. In one learner's collection, passes in the slowest fifth of answer times were failed at the next review 3.7 times as often as passes in the fastest fifth. The model is trained on the words first studied earlier and tested on the newest ones, which is the brand-new-card setting.
- **Baselines** (`yomu_ml/fsrs.py`). FSRS-6 with default parameters is what the app did before adaptive scheduling, and is still its base. A test checks it against `shared/srs.js` to 1e-9. The second baseline is FSRS-6 refit by gradient descent to each learner's earlier reviews, pulled toward the defaults the way Anki's optimizer is.

## Evaluation

`python -m yomu_ml.evaluate` uses a checkpoint protocol. For each test learner and each N of 50, 200 and 1,000 reviews, every model may learn from the first N reviews. It is then scored on the next 500 with its settings frozen. The output is log loss (the main score), RMSE (bins) as the FSRS benchmark defines it, and AUC. It also shows the personalized model's log-loss difference against each other model, with a 95% bootstrap interval across learners and the share of learners it does better for. Learners, not reviews, are split into train, validation and test, so the population model never sees a test learner.

Two more kinds of row show what live updating adds. **personalized (live)** keeps updating after every review in the window, as the app would. **fsrs-default (live)** and **fsrs-refit (live)** put the same live update of an overall forgetting setting on top of FSRS, so the gain from live updating can be separated from the gain from the model. Live rows predict each review only from the learner's earlier days. An interval is set on one day and used on a later one, so that's all the settings can do for a schedule. Letting them see earlier reviews from the same day would also reward chasing how today is going.

The settings may drift: the forgetting setting's variance grows with time, at most one day's worth between two reviews, so it can follow a learner who changes. Anki learners do change a lot. One test learner passed 36% of their first 1,000 reviews and 79% of the next 500. The amount of drift is chosen on the validation learners by the same day-ahead prediction.

Drift is per day, not per review. An earlier version added it per review and tuned it on next-review prediction. It won on that measure, but only by tracking same-day streaks. On day-ahead prediction it was worse than no drift at all. For someone doing 300–500 reviews a day, it kept only the last few dozen reviews in mind, and intervals swung by about 20× within one session (replayed on the author's own 226k-review Anki history). Per day, the swing is about 1.3×.

**Ablations.** Each ablation trains a variant with `train.py` and adds it to the comparison with `--ablation LABEL=PATH`:

- `--arch logistic` replaces the GRU with a weighted sum of review counts, the last grade, interval and answer time, and the word features (like half-life regression).
- `--no-answer-time` is the GRU without answer times.
- No personalization is always in the table, as `population`.

`words.py` reports its own ablations: the base model alone, an overall shift only, hand-picked features (rank, length and kanji count), and the embedding, each with and without the answer-time target.

The evaluation drops same-day repeat reviews of a card, as the FSRS benchmark's main table does. The models predict recall across days.

## Results

Learners are from anki-revlogs-10k. Models were trained on 350, and the prior and drift were tuned on 50 more. They were tested on 100 held-out learners and then on 595–597 further learners (users 501–1100) that nothing was trained or tuned on. The table shows log loss on each learner's next 500 reviews after their first N; lower is better.

| After N reviews | FSRS default | FSRS refit | GRU + live settings | **FSRS + live settings** | FSRS refit + live settings |
|---|---|---|---|---|---|
| 50 | 0.3955 | 0.4231 | **0.3729** | 0.3753 | 0.4009 |
| 200 | 0.3825 | 0.3851 | **0.3603** | 0.3608 | 0.3724 |
| 1,000 | 0.3741 | 0.3503 | 0.3467 | 0.3476 | **0.3467** |

These are the 600 unseen learners (`runs/anki/evaluation-unseen.json`, from `evaluate.py --unseen 600 --reference "fsrs-default (live)"`). Live rows predict each review only from earlier days.

- Live personal settings on FSRS beat plain FSRS at every point, cutting log loss by 5.1%, 5.7% and 7.1%. They beat refitting FSRS (Anki's optimizer) by 11.3% after 50 reviews and 6.3% after 200. By 1,000 reviews the two are level (0.3476 vs 0.3503, a 95% interval of −0.0057 to +0.0006). Refitting needs a long history; a single personal setting with a prior works from the start. All other gaps in this paragraph have 95% bootstrap intervals across learners that exclude zero.
- Personal settings matter more than the neural network. With live settings on both, the GRU is level with FSRS at 200 and 1,000 reviews and slightly better at 50 (0.0024, interval 0.0003 to 0.0045). Among the GRU's own variants, it beats the logistic ablation (validation log loss 0.2560 vs 0.2615) and its no-answer-time version (0.2582).
- Refitting FSRS and adding live settings doesn't help further at 1,000 reviews (0.3467) and hurts earlier, when the refit has too little data.
- Per learner, default FSRS's average predicted recall misses the actual rate by 7.2 points, and by more than 10 points for 25 of 98 learners. With live settings the miss is 3.3 points, and 9 learners are off by more than 10 (100 test learners, after 1,000 reviews).
- An earlier version of these results (per-review drift, live rows allowed to use same-day reviews) reported 17%, 12% and 6% gains over refitting. Most of that came from tracking same-day streaks, which can't help a schedule; see the drift section above.
- Review counts come from simulated learners (`yomu_ml/workload.py`). Learners who remember longer than average do 27–40% fewer reviews. Learners who forget faster do more reviews (up to about 2.5 times as many) and remember more words.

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

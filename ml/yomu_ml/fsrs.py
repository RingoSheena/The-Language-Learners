"""FSRS-6, the scheduler the app uses today (shared/srs.js), as a baseline.

Two versions of the same formulas:
  review_card     -- one review of one card, plain Python. A line-for-line
                     port of reviewCard in shared/srs.js (tests check the two
                     agree), used by the simulator.
  predict_recall  -- batched over a learner's cards in PyTorch, so the 21
                     parameters can be refit to a learner by gradient descent,
                     like Anki's optimizer does (fit_fsrs).
"""

import math

import torch

DEFAULT_W = [
    0.212, 1.2931, 2.3065, 8.2956, 6.4133, 0.8334, 3.0194, 0.001, 1.8722, 0.1666,
    0.796, 1.4835, 0.0614, 0.2629, 1.6483, 0.6014, 1.8729, 0.5425, 0.0912,
    0.0658, 0.1542,
]

# Range each parameter is kept in while fitting, roughly the bounds the FSRS
# optimizer uses, so a short history can't push one somewhere absurd.
LOWER = [0.001, 0.001, 0.001, 0.001, 1, 0.001, 0.001, 0.001, 0, 0, 0.001,
         0.001, 0.001, 0.001, 0, 0, 1, 0, 0, 0, 0.1]
UPPER = [100, 100, 100, 100, 10, 4, 4, 0.75, 4.5, 0.8, 3.5,
         5, 0.25, 0.9, 4, 1, 6, 2, 2, 0.8, 0.8]

MIN_STABILITY = 0.001


def _clamp(value, low, high):
    return min(max(value, low), high)


def recall_probability(elapsed_days, stability, decay):
    """FSRS's power forgetting curve: 90% recall when elapsed == stability."""
    factor = 0.9 ** (-1 / decay) - 1
    return (1 + factor * elapsed_days / stability) ** -decay


def _initial_difficulty(w, r):
    return _clamp(w[4] - math.exp(w[5] * (r - 1)) + 1, 1, 10)


def review_card(stability, difficulty, elapsed_days, rating, w=DEFAULT_W):
    """New (stability, difficulty) after a review graded 1 (again) to 4 (easy).

    stability and difficulty are None for a card's first review.
    """
    if stability is None:
        return max(w[rating - 1], MIN_STABILITY), _initial_difficulty(w, rating)

    recall = recall_probability(elapsed_days, stability, w[20])
    delta = -w[6] * (rating - 3)
    damped = difficulty + delta * (10 - difficulty) / 9
    new_difficulty = _clamp(w[7] * _initial_difficulty(w, 4) + (1 - w[7]) * damped, 1, 10)

    if elapsed_days < 1:
        growth = math.exp(w[17] * (rating - 3 + w[18])) * stability ** -w[19]
        new_stability = stability * (max(growth, 1) if rating >= 3 else growth)
    elif rating == 1:
        forgotten = (w[11] * difficulty ** -w[12] * ((stability + 1) ** w[13] - 1)
                     * math.exp(w[14] * (1 - recall)))
        new_stability = min(forgotten, stability / math.exp(w[17] * w[18]))
    else:
        hard_penalty = w[15] if rating == 2 else 1
        easy_bonus = w[16] if rating == 4 else 1
        new_stability = stability * (
            1 + math.exp(w[8]) * (11 - difficulty) * stability ** -w[9]
            * (math.exp(w[10] * (1 - recall)) - 1) * hard_penalty * easy_bonus)
    return max(new_stability, MIN_STABILITY), new_difficulty


def interval_days(stability, desired_retention=0.9, w=DEFAULT_W):
    """Whole days until recall drops to the target, at least 1 (as in srs.js)."""
    decay = w[20]
    factor = 0.9 ** (-1 / decay) - 1
    days = stability / factor * (desired_retention ** (-1 / decay) - 1)
    return _clamp(round(days), 1, 36500)


def predict_recall(w, cards):
    """Predicted recall for every review of every card, before it happens.

    w     -- 21 parameters, a tensor (may require grad)
    cards -- a data.CardTensors
    Returns an [n_cards, length] tensor. A card's first review has nothing
    to predict from, so its entry is NaN.
    """
    return run(w, cards)[0]


def stability_before(w, cards):
    """FSRS's stability before every review, [n_cards, length], NaN at each
    card's first. Used as a base the word model can adjust."""
    return run(w, cards)[1]


def run(w, cards):
    """(predict_recall, stability_before)"""
    rating, elapsed, mask = cards.rating, cards.elapsed, cards.mask
    n_cards, length = rating.shape
    decay = w[20]
    factor = 0.9 ** (-1 / decay) - 1

    def initial_difficulty(r):
        return (w[4] - torch.exp(w[5] * (r - 1)) + 1).clamp(1, 10)

    r0 = rating[:, 0]
    stability = w[(r0 - 1).clamp(min=0)].clamp(min=MIN_STABILITY)
    difficulty = initial_difficulty(r0.float())
    columns = [torch.full((n_cards,), float('nan'), device=rating.device)]
    stabilities = [columns[0]]

    for j in range(1, length):
        active = mask[:, j]
        r = rating[:, j].float()
        t = elapsed[:, j]
        recall = (1 + factor * t / stability) ** -decay
        columns.append(torch.where(active, recall, float('nan')))
        stabilities.append(torch.where(active, stability, float('nan')))

        delta = -w[6] * (r - 3)
        damped = difficulty + delta * (10 - difficulty) / 9
        new_difficulty = (w[7] * initial_difficulty(torch.tensor(4.0)) + (1 - w[7]) * damped).clamp(1, 10)

        growth = torch.exp(w[17] * (r - 3 + w[18])) * stability ** -w[19]
        same_day = stability * torch.where(r >= 3, growth.clamp(min=1), growth)
        forgotten = torch.minimum(
            w[11] * difficulty ** -w[12] * ((stability + 1) ** w[13] - 1) * torch.exp(w[14] * (1 - recall)),
            stability / torch.exp(w[17] * w[18]))
        hard_penalty = torch.where(r == 2, w[15], 1.0)
        easy_bonus = torch.where(r == 4, w[16], 1.0)
        recalled = stability * (1 + torch.exp(w[8]) * (11 - difficulty) * stability ** -w[9]
                                * (torch.exp(w[10] * (1 - recall)) - 1) * hard_penalty * easy_bonus)
        new_stability = torch.where(t < 1, same_day, torch.where(r == 1, forgotten, recalled))

        stability = torch.where(active, new_stability.clamp(min=MIN_STABILITY), stability)
        difficulty = torch.where(active, new_difficulty, difficulty)

    return torch.stack(columns, dim=1), torch.stack(stabilities, dim=1)


def fit_fsrs(cards, steps=150, lr=0.04, prior_weight=1.0):
    """Refits FSRS-6 to one learner's reviews, starting from the defaults.

    Like Anki's optimizer, the fit is pulled toward the defaults, more
    strongly the fewer reviews there are, so 50 reviews can't swing the
    parameters wildly. Returns the 21 parameters as a list.
    """
    device = cards.rating.device
    start = torch.tensor(DEFAULT_W, device=device)
    lower = torch.tensor(LOWER, device=device)
    upper = torch.tensor(UPPER, device=device)
    scale = 0.2 * (upper - lower)
    labels = cards.recalled.float()
    scored = cards.scored

    n = int(scored.sum())
    if n == 0:
        return list(DEFAULT_W)

    w = start.clone().requires_grad_(True)
    optimizer = torch.optim.Adam([w], lr=lr)
    for _ in range(steps):
        optimizer.zero_grad()
        p = predict_recall(w, cards)[scored].clamp(1e-4, 1 - 1e-4)
        loss = torch.nn.functional.binary_cross_entropy(p, labels[scored])
        loss = loss + prior_weight / n * (((w - start) / scale) ** 2).sum()
        loss.backward()
        optimizer.step()
        with torch.no_grad():
            w.copy_(torch.maximum(torch.minimum(w, upper), lower))
    return w.detach().tolist()

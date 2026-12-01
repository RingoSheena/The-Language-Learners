"""The population recall model: what a typical learner remembers.

A GRU reads a card's reviews in order (how long since the last one, the
grade, how long the answer took, and the word's features) and after each
one outputs the card's memory stability S, in days. Recall t days later is
FSRS's forgetting curve,

    p = (1 + factor * t / S) ** -decay,   90% when t == S,

so, like FSRS, the next review can be scheduled by solving for the day
recall hits the target, and the learner's personal settings (personal.py)
can act on log S directly. Unlike FSRS, how S evolves is learned from data
instead of fixed formulas.
"""

import math

import torch
from torch import nn

# Per review: log days since the last review, is-first, grade (4, one-hot),
# log answer time; per card: word features (3) and whether they're known.
INPUT_SIZE = 2 + 4 + 1 + 3 + 1


def step_inputs(cards, answer_time=True):
    """[n_cards, length, INPUT_SIZE] inputs for the GRU. answer_time=False
    zeroes the answer times (an ablation)."""
    n_cards, length = cards.rating.shape
    first = torch.zeros(n_cards, length, device=cards.rating.device)
    first[:, 0] = 1
    grade = nn.functional.one_hot(cards.rating.clamp(1, 4) - 1, 4).float()
    seconds = torch.log1p(cards.duration) / math.log(61) * answer_time
    words = torch.cat([cards.words, cards.words_known.float()[:, None]], dim=1)
    return torch.cat([
        torch.log1p(cards.elapsed * (1 - first))[..., None],
        first[..., None],
        grade,
        seconds[..., None],
        words[:, None, :].expand(-1, length, -1),
    ], dim=-1) * cards.mask[..., None]


def forgetting_curve(elapsed, log_stability, decay):
    factor = 0.9 ** (-1 / decay) - 1
    return (1 + factor * elapsed * torch.exp(-log_stability)) ** -decay


class RecallModel(nn.Module):
    def __init__(self, hidden_size=32, answer_time=True):
        super().__init__()
        self.hidden_size = hidden_size
        self.answer_time = answer_time
        self.gru = nn.GRU(INPUT_SIZE, hidden_size, batch_first=True)
        self.head = nn.Sequential(nn.Linear(hidden_size, hidden_size), nn.SiLU(), nn.Linear(hidden_size, 1))
        # FSRS-6's default decay, learned from there
        self.log_decay = nn.Parameter(torch.tensor(math.log(0.1542)))

    @property
    def decay(self):
        return torch.exp(self.log_decay)

    def log_stability(self, cards):
        """log S before each review: [n_cards, length]. A card's first review
        has no memory to go on, so its entry is a meaningless 0 (not NaN,
        which would poison the gradients of the reviews around it)."""
        out, _ = self.gru(step_inputs(cards, self.answer_time))
        after = self.head(out).squeeze(-1)
        # S after review j is what review j+1 is predicted from
        return torch.cat([torch.zeros_like(after[:, :1]), after[:, :-1]], dim=1)

    def forward(self, cards, offset=None):
        """Predicted recall before each review, [n_cards, length]. offset is
        added to log S, per card (the learner's personal settings)."""
        log_s = self.log_stability(cards)
        if offset is not None:
            log_s = log_s + offset
        return forgetting_curve(cards.elapsed, log_s, self.decay)

    def config(self):
        return {'arch': 'gru', 'hidden_size': self.hidden_size, 'answer_time': self.answer_time}


class LogisticModel(RecallModel):
    """The ablation without a neural network: log S is a weighted sum of
    simple counts so far (reviews, passes, lapses), the last grade, interval
    and answer time, and the word features, like half-life regression
    (Settles & Meeder, 2016). Same curve and interface as RecallModel."""

    def __init__(self, answer_time=True, **_):
        nn.Module.__init__(self)
        self.answer_time = answer_time
        self.linear = nn.Linear(INPUT_SIZE + 3, 1)
        self.log_decay = nn.Parameter(torch.tensor(math.log(0.1542)))

    def log_stability(self, cards):
        inputs = step_inputs(cards, self.answer_time)
        mask = cards.mask.float()
        passed = (cards.rating > 1).float() * mask
        counts = torch.stack([
            torch.log1p(mask.cumsum(1)),
            torch.log1p(passed.cumsum(1)),
            torch.log1p((mask - passed).cumsum(1)),
        ], dim=-1)
        after = self.linear(torch.cat([inputs, counts], dim=-1)).squeeze(-1)
        return torch.cat([torch.zeros_like(after[:, :1]), after[:, :-1]], dim=1)

    def config(self):
        return {'arch': 'logistic', 'answer_time': self.answer_time}


ARCHITECTURES = {'gru': RecallModel, 'logistic': LogisticModel}


CHUNK_CARDS = 4096


@torch.no_grad()
def review_stream(model, cards, start=0, end=None):
    """The scored reviews in prepared-row range start..end-1, in the order
    they happened, with what personal.py needs: row, log S from the
    population model, the card's word features, elapsed days and outcome.
    Arrays, on the CPU."""
    device = next(model.parameters()).device
    # A chunk of cards at a time, so a long history fits on the GPU
    log_s = torch.cat([model.log_stability(chunk.to(device)).cpu()
                       for chunk in cards.chunks(CHUNK_CARDS)])
    where = cards.rows_between(start, end if end is not None else float('inf'))
    card_index = where.nonzero()[:, 0]
    rows = cards.row[where]
    order = torch.argsort(rows)
    pick = lambda t: t[order].cpu().numpy()
    return {
        'row': pick(rows),
        'log_s': pick(log_s[where]),
        'words': pick(cards.words[card_index]),
        'known': pick(cards.words_known[card_index]),
        'elapsed': pick(cards.elapsed[where]),
        'recalled': pick(cards.recalled[where]),
    }


def save(model, path, prior_mean, prior_sd, extra=None):
    torch.save({'config': model.config(), 'state': model.state_dict(),
                'prior_mean': list(map(float, prior_mean)), 'prior_sd': list(map(float, prior_sd)),
                **(extra or {})}, path)


def load(path, device='cpu'):
    saved = torch.load(path, map_location=device)
    config = dict(saved['config'])
    model = ARCHITECTURES[config.pop('arch', 'gru')](**config).to(device)
    model.load_state_dict(saved['state'])
    model.eval()
    return model, saved

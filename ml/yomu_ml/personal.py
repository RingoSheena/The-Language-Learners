"""A learner's personal settings, and how each review updates them.

The population model (model.py) gives every card a memory stability S. A
learner shifts it by personal settings u:

    log S_personal = log S + u . z,   z = [1, frequency, length, kanji]

u[0] is how fast this learner forgets overall (positive: remembers
longer than average). The others are how much rare, long or kanji-heavy
words cost this learner beyond what the population model already expects.
They only act on Yomu cards; Anki cards have no word features (z = [1, 0,
0, 0]), so those settings stay at their prior.

u is kept as a Gaussian belief, mean and precision (inverse covariance).
It starts at the prior, learned from many learners in train.py, and each
review moves it by a Bayesian update (a Laplace / extended Kalman filter
step for this one observation): the gradient of the review's log-likelihood
in u, scaled by how uncertain u still is. Early on that's a fair step;
as reviews pile up the precision grows and each one moves u less, so a few
bad days barely change a schedule built on hundreds of reviews.

Learners change, though (one who failed half their reviews in their first
months may pass 80% a year later), so the belief also allows for drift:
the forgetting setting's variance grows with time (process noise, as in a
Kalman filter), by drift per day, at most one day's worth between two
reviews. Old days then count for gradually less, and the settings can't
become so certain that they stop tracking the learner. How much drift to
allow is learned (train.py).

Drift is per day, not per review: per review, someone doing 400 reviews a
day would keep only their last few dozen reviews in mind, and their
intervals would swing several-fold within a session.
"""

from dataclasses import dataclass

import numpy as np

SETTINGS = ['forgetting', 'frequency', 'length', 'kanji']

# Prior spread for settings the training data can't inform (Anki has no
# word text): about +/- 35% on stability per unit of the feature.
DEFAULT_WORD_SD = 0.3


@dataclass
class Belief:
    mean: np.ndarray       # [k]
    precision: np.ndarray  # [k, k]
    day: float = None      # when it was last updated, in days

    @property
    def sd(self):
        return np.sqrt(np.diag(np.linalg.inv(self.precision)))

    def copy(self):
        return Belief(self.mean.copy(), self.precision.copy(), self.day)


def prior(mean=None, sd=None):
    k = len(SETTINGS)
    mean = np.zeros(k) if mean is None else np.asarray(mean, float)
    sd = np.array([0.5] + [DEFAULT_WORD_SD] * (k - 1)) if sd is None else np.asarray(sd, float)
    return Belief(mean, np.diag(1 / sd ** 2))


def setting_inputs(words, known):
    """z for each card: [n, k]. words and known as from data.word_features."""
    words = np.asarray(words, float) * np.asarray(known, float)[:, None]
    return np.concatenate([np.ones((len(words), 1)), words], axis=1)


def _curve(elapsed, log_s, decay):
    factor = 0.9 ** (-1 / decay) - 1
    a = factor * elapsed * np.exp(-log_s)
    return (1 + a) ** -decay, a


def predict(belief, z, elapsed, log_s, decay):
    """Recall probability with the learner's settings (at the belief mean)."""
    p, _ = _curve(elapsed, log_s + z @ belief.mean, decay)
    return p


def drift_noise(drift):
    """Per-day variance added to each setting: drift for the overall
    forgetting setting; the word settings are taken to stay put."""
    return np.array([drift] + [0.0] * (len(SETTINGS) - 1))


def drift_days(belief, day):
    """How many days' drift to add before a review on day: the time since
    the last update, at most 1. A review with no day counts as a new day."""
    if day is None or belief.day is None:
        return 1.0
    return float(min(max(day - belief.day, 0.0), 1.0))


def update(belief, z, elapsed, log_s, decay, recalled, drift=0.0, day=None):
    """The belief after one review. z [k]; elapsed, log_s scalars from the
    population model; recalled the review's outcome; drift the variance the
    forgetting setting gains per day; day when the review happened."""
    days = drift_days(belief, day) if drift else 0.0
    if days:
        covariance = np.linalg.inv(belief.precision) + np.diag(drift_noise(drift * days))
        belief = Belief(belief.mean, np.linalg.inv(covariance), belief.day)
    s = log_s + z @ belief.mean
    p, a = _curve(elapsed, s, decay)
    p = min(max(p, 1e-6), 1 - 1e-6)
    # How recall moves with log S, then the review's gradient and Fisher
    # information in log S.
    dp_ds = p * decay * a / (1 + a)
    gradient = (recalled - p) / (p * (1 - p)) * dp_ds
    information = dp_ds ** 2 / (p * (1 - p))

    precision = belief.precision + information * np.outer(z, z)
    mean = belief.mean + np.linalg.solve(precision, z * gradient)
    return Belief(mean, precision, day if day is not None else belief.day)


def _day(days, i):
    return None if days is None else float(days[i])


def adapt(belief, z, elapsed, log_s, decay, recalled, drift=0.0, days=None):
    """Runs update over a sequence of reviews, in order. days: when each
    happened (None: each on its own day)."""
    for i in range(len(recalled)):
        belief = update(belief, z[i], elapsed[i], log_s[i], decay, float(recalled[i]), drift, _day(days, i))
    return belief


def online_predictions(belief, z, elapsed, log_s, decay, recalled, drift=0.0, days=None, ahead=False):
    """Each review's prediction from the reviews before it, updating after
    each, as the app would: (predictions, the belief at the end).

    ahead: predict each review only from earlier days' reviews. An interval
    is set at one review and used on a later day, so this is what the
    settings can do for a schedule; same-day reviews would also reward
    chasing how today is going."""
    predictions = np.empty(len(recalled))
    known = belief  # what's known before the current day
    for i in range(len(recalled)):
        if ahead and (i == 0 or np.floor(days[i]) != np.floor(days[i - 1])):
            known = belief
        predictions[i] = predict(known if ahead else belief, z[i], elapsed[i], log_s[i], decay)
        belief = update(belief, z[i], elapsed[i], log_s[i], decay, float(recalled[i]), drift, _day(days, i))
    return predictions, belief


def online_log_loss(belief, z, elapsed, log_s, decay, recalled, drift=0.0, days=None, ahead=False):
    """Average log loss of online_predictions: how well the settings track
    a learner live."""
    p, _ = online_predictions(belief, z, elapsed, log_s, decay, recalled, drift, days, ahead)
    p = np.clip(p, 1e-6, 1 - 1e-6)
    y = np.asarray(recalled, float)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))) if len(y) else 0.0

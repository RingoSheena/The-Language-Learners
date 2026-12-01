"""How well predicted recall matches what happened.

  log_loss   -- the main score: average surprise at the outcomes (lower is
                better). Rewards calibrated, confident predictions.
  rmse_bins  -- calibration as the FSRS benchmark measures it: reviews are
                grouped by interval, review count and lapses, and the gap
                between predicted and actual recall rates in each group is
                averaged (weighted by group size). Lower is better.
  auc        -- how well predictions rank passes above fails (higher is
                better; 0.5 is chance).
"""

import numpy as np


def log_loss(p, y):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))


def auc(p, y):
    """Mann-Whitney AUC, ties counted half. NaN when only one outcome."""
    y = np.asarray(y, bool)
    n_pos, n_neg = y.sum(), (~y).sum()
    if n_pos == 0 or n_neg == 0:
        return float('nan')
    order = np.argsort(p, kind='stable')
    ranks = np.empty(len(p))
    sorted_p = np.asarray(p)[order]
    # average rank within ties
    _, start, counts = np.unique(sorted_p, return_index=True, return_counts=True)
    for s, c in zip(start, counts):
        ranks[order[s:s + c]] = s + (c + 1) / 2
    return float((ranks[y].sum() - n_pos * (n_pos + 1) / 2) / (n_pos * n_neg))


def rmse_bins(p, y, elapsed, n_before, lapses_before):
    """Bins follow the FSRS benchmark's description: interval on a log
    scale, review count on a log scale, and lapses."""
    keys = np.stack([
        np.round(np.log2(np.maximum(elapsed, 1)) * 2),
        np.floor(np.log2(np.maximum(n_before, 1))),
        np.minimum(lapses_before, 4),
    ], axis=1)
    _, bin_of = np.unique(keys, axis=0, return_inverse=True)
    bin_of = bin_of.ravel()
    counts = np.bincount(bin_of)
    gap = np.bincount(bin_of, weights=p) / counts - np.bincount(bin_of, weights=y) / counts
    return float(np.sqrt(np.sum(counts * gap ** 2) / counts.sum()))


def score(p, y, elapsed, n_before, lapses_before):
    y = np.asarray(y, float)
    return {
        'log_loss': log_loss(p, y),
        'rmse_bins': rmse_bins(p, y, elapsed, n_before, lapses_before),
        'auc': auc(p, y),
        'n': len(y),
    }

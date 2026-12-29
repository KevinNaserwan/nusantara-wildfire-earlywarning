"""Drainage canal proximity spatial decay model."""
import numpy as np


def canal_vulnerability_weight(dist_m: float) -> float:
    return float(np.exp(-dist_m / 250.0))

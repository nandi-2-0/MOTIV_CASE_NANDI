"""Metrics with explicit denominators and missing-data behavior."""

import math
import statistics
from decimal import Decimal


def classification(pairs, labels):
    labels = tuple(labels)
    if not labels or not pairs:
        return {"macro_f1": None, "exact": None, "compound_exact": None, "classes": {}, "n": len(pairs)}
    classes = {}
    compound = []
    exact = []
    for gold, pred in pairs:
        match = pred is not None and set(gold) == set(pred)
        exact.append(match)
        if len(gold) > 1:
            compound.append(match)
    for label in labels:
        support = sum(label in gold for gold, _ in pairs)
        predicted = sum(label in (pred or ()) for _, pred in pairs)
        tp = sum(label in gold and label in (pred or ()) for gold, pred in pairs)
        classes[label] = {"support": support, "predicted": predicted, "tp": tp,
                          "precision": tp / predicted if predicted else 0,
                          "recall": tp / support if support else 0,
                          "f1": 2 * tp / (support + predicted) if support + predicted else 0}
    return {"macro_f1": statistics.mean(row["f1"] for row in classes.values()),
            "exact": statistics.mean(exact), "compound_exact": statistics.mean(compound) if compound else None,
            "classes": classes, "n": len(pairs)}


def percentiles(values):
    ordered = sorted(value for value in values if value is not None)
    n = len(ordered)
    return {"n": n, "missing": len(values) - n,
            "p50": statistics.median(ordered) if n else None,
            "p95": ordered[math.ceil(0.95 * n) - 1] if n else None}


def cost(usage, price):
    """Return exact currency units. Cached and reasoning counts can be subsets."""
    if not isinstance(usage, dict):
        return None
    input_tokens = usage.get("prompt_tokens")
    output_tokens = usage.get("completion_tokens")
    cached = usage.get("prompt_cache_hit_tokens", usage.get("precached_prompt_tokens"))
    extra = usage.get("additional_billable_tokens", 0)
    # If the tariff charges one rate for input, a cache breakdown is unnecessary.
    if cached is None and price["input"] == price.get("cached", price["input"]):
        cached = 0
    if not all(type(count) is int and count >= 0 for count in (input_tokens, output_tokens, cached, extra)):
        return None
    if cached > input_tokens or extra and "additional" not in price:
        return None
    return (Decimal(str(price["input"])) * (input_tokens - cached)
            + Decimal(str(price.get("cached", price["input"]))) * cached
            + Decimal(str(price["output"])) * output_tokens
            + Decimal(str(price.get("additional", 0))) * extra) / price["unit_tokens"]

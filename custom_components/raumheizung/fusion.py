"""Pure helpers of the Raumheizung integration, free of Home Assistant imports."""

from __future__ import annotations

import statistics
from collections.abc import Iterable

METHOD_MEAN = "mean"
METHOD_MEDIAN = "median"
METHOD_MIN = "min"
METHOD_MAX = "max"

# Shown in the select entity, in this order.
METHOD_LABELS = {
    METHOD_MEAN: "Mittelwert",
    METHOD_MEDIAN: "Median",
    METHOD_MIN: "Minimum",
    METHOD_MAX: "Maximum",
}


def parse_temperature(value: object) -> float | None:
    """A sensor state as a temperature, or None if it is not a usable number."""
    try:
        number = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    # Rejects nan/inf and obviously broken readings.
    if not -50.0 <= number <= 100.0:
        return None
    return number


def fuse(values: Iterable[float], method: str) -> float | None:
    """Combine the readings of several room sensors into one temperature."""
    readings = list(values)
    if not readings:
        return None
    if method == METHOD_MEDIAN:
        result = statistics.median(readings)
    elif method == METHOD_MIN:
        result = min(readings)
    elif method == METHOD_MAX:
        result = max(readings)
    else:
        result = statistics.fmean(readings)
    return round(result, 2)

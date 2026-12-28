"""Deterministic synthetic readings for the 60-minute coating example."""

_OFFSETS_MPA = (0.2, 0.5, -0.1, 0.1, -0.3, 0.4)


def simulated_strength_mpa(temperature_c: float, index: int) -> float:
    """Return strength in MPa for a zero-based preparation across the batch."""
    if not 140 <= temperature_c <= 160:
        raise ValueError("Expected a temperature from 140 to 160 °C.")
    if not 0 <= index < len(_OFFSETS_MPA):
        raise ValueError("Expected a preparation index from 0 to 5.")
    return round(49 + 0.4 * (temperature_c - 140) + _OFFSETS_MPA[index], 3)

import pytest

from measure_methods.coating_simulation import simulated_strength_mpa


def test_temperature_effect_and_preparation_offsets():
    assert simulated_strength_mpa(140, 0) == 49.2
    assert simulated_strength_mpa(150.123, 0) == 53.249
    assert simulated_strength_mpa(160, 5) == 57.4


@pytest.mark.parametrize(
    "temperature, index", [(139, 0), (161, 0), (float("nan"), 0), (140, -1), (140, 6)]
)
def test_outside_synthetic_domain(temperature, index):
    with pytest.raises(ValueError):
        simulated_strength_mpa(temperature, index)

"""StepTimer: seconds per named step, summed across slices (DO update timings)."""
import time

from app.utils.step_timer import StepTimer


def test_laps_sum_per_step_and_name_the_slowest():
    t = StepTimer()
    for _ in range(2):
        time.sleep(0.01); t.lap("deduct")
        time.sleep(0.03); t.lap("bdc_history")
    d = t.as_dict()
    assert set(d) == {"deduct", "bdc_history"}
    assert d["bdc_history"] > d["deduct"] > 0
    assert t.slowest().startswith("bdc_history ")


def test_add_merges_a_called_functions_steps():
    t = StepTimer()
    t.add({"fifo": 1.5, "stage": 0.25}, prefix="deduct.")
    t.add({"fifo": 2.0}, prefix="deduct.")
    assert t.as_dict() == {"deduct.fifo": 3.5, "deduct.stage": 0.25}
    assert StepTimer().slowest() == ""

"""StepTimer — seconds spent per named step of a long job.

    t = StepTimer()
    ...stage rows...;  t.lap("stage")
    ...update...;      t.lap("update")
    t.as_dict()  ->  {"stage": 1.84, "update": 41.2}

lap(name) adds the time since the previous lap (or since creation) to `name`,
so a step that runs once per slice sums across slices. add() merges another
timer's dict (e.g. the steps reported by a called function).
"""
import time
from typing import Dict, Optional


class StepTimer:
    def __init__(self) -> None:
        self._t = time.perf_counter()
        self._steps: Dict[str, float] = {}

    def lap(self, name: str) -> float:
        now = time.perf_counter()
        took = now - self._t
        self._steps[name] = self._steps.get(name, 0.0) + took
        self._t = now
        return took

    def add(self, steps: Optional[Dict[str, float]], prefix: str = "") -> None:
        for k, v in (steps or {}).items():
            key = prefix + k
            self._steps[key] = self._steps.get(key, 0.0) + float(v or 0)

    def as_dict(self) -> Dict[str, float]:
        return {k: round(v, 2) for k, v in self._steps.items()}

    def slowest(self) -> str:
        """'fifo 41.2 s' — the step with the most time so far ('' if none)."""
        if not self._steps:
            return ""
        k = max(self._steps, key=self._steps.get)
        return f"{k} {self._steps[k]:.1f} s"

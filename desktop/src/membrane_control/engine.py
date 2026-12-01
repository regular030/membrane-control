"""Deterministic sequence runner used by the desktop simulator."""
from __future__ import annotations
import copy
from .models import Recipe, valve_states, number

SIMULATED_FLOW_PER_PERCENT = 1.5
SIMULATED_FLOW_SETTLE_S = 3.0


class SequenceEngine:
    def __init__(self):
        self.recipe = None
        self.state = "idle"
        self.fault = None
        self.started = 0.0
        self.step_index = -1
        self.cycle = 0
        self.remaining_s = 0.0
        self.valves = (False,) * 7
        self.pump_percent = 0.0
        self.flow_settling = False

    @staticmethod
    def _settling_time(step):
        return SIMULATED_FLOW_SETTLE_S if (step.flow_target_ml_min or 0) > 0 else 0.0

    @property
    def duration_s(self):
        return self.cycle_duration_s * self.recipe.repeat

    @property
    def cycle_duration_s(self):
        return sum(step.duration_s + self._settling_time(step) for step in self.recipe.steps)

    def load(self, recipe: Recipe):
        if self.state != "idle":
            raise ValueError("Stop and clear any fault before changing the sequence")
        recipe.validate()
        self.recipe = copy.deepcopy(recipe)

    def start(self, now: float):
        if self.state == "fault":
            raise ValueError("Clear the fault before starting")
        if self.state != "idle" or self.recipe is None:
            raise ValueError("Load a sequence and stop manual operation first")
        self.state = "running"
        self.started = now
        self.tick(now)

    def tick(self, now: float):
        if self.state != "running":
            return
        elapsed = max(0.0, now - self.started)
        period = self.cycle_duration_s
        if elapsed >= period * self.recipe.repeat:
            self.stop()
            return
        self.cycle = int(elapsed // period) + 1
        offset = elapsed % period
        for i, step in enumerate(self.recipe.steps):
            settling = self._settling_time(step)
            duration = step.duration_s + settling
            if offset < duration:
                self.step_index = i
                self.remaining_s = min(step.duration_s, duration - offset)
                self.valves = step.valves
                self.pump_percent = step.pump_percent
                self.flow_settling = offset < settling
                if step.flow_target_ml_min is not None and any(step.valves):
                    self.pump_percent = step.flow_target_ml_min / SIMULATED_FLOW_PER_PERCENT
                break
            offset -= duration

    def manual(self, valves, pump_percent):
        if self.state not in ("idle", "manual"):
            raise ValueError("Stop the sequence or clear the fault before manual control")
        checked_valves = valve_states(valves)
        checked_pump = number(pump_percent, "Pump setting", 0, 100)
        self.valves, self.pump_percent = checked_valves, checked_pump
        self.state = "manual"
        self.step_index, self.cycle, self.remaining_s = -1, 0, 0.0

    def stop(self):
        self.valves = (False,) * 7
        self.pump_percent = 0.0
        self.flow_settling = False
        self.step_index = -1
        self.cycle = 0
        self.remaining_s = 0.0
        if self.state != "fault":
            self.state = "idle"

    def fail(self, message):
        self.stop()
        self.state = "fault"
        self.fault = message

    def clear_fault(self):
        if self.state in ("running", "manual"):
            raise ValueError("Stop before clearing a fault")
        self.stop()
        self.fault = None
        self.state = "idle"

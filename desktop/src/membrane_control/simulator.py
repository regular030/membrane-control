"""Device doubles for source-level tests. Excluded from operator builds."""
import math
import time
from .engine import SIMULATED_FLOW_PER_PERCENT, SequenceEngine
from .models import Recipe
from . import __version__


class Simulator:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.started = clock()
        self.engine = SequenceEngine()
        self.events = []
        self.last_heartbeat = self.started
        self.last_poll = self.started
        self.mass = 0.0

    def _advance(self, now):
        # Model the controller's independent clock before a newly arrived host
        # command can refresh its heartbeat. A recipe that already ended before
        # the deadline was safely idle; equality faults because firmware checks
        # the watchdog before advancing a step at that instant.
        deadline = self.last_heartbeat + 3.0
        if self.engine.state in ("running", "manual") and now >= deadline:
            completed_before_timeout = (self.engine.state == "running"
                and self.engine.started + self.engine.duration_s < deadline)
            if not completed_before_timeout:
                self.engine.fail("Controller heartbeat timeout")
                return
        self.engine.tick(now)

    def send(self, packet):
        now = self.clock()
        self._advance(now)
        command = packet.get("cmd")
        reply = {"v": 1, "id": packet["id"], "type": "ack", "ok": True}
        try:
            if command == "hello":
                reply.update(type="hello", device="basu-membrane-control", firmware_version=__version__,
                             protocol_version=1, valve_count=7, hardware_verified=False, simulation=True,
                             flow_control=True)
            elif command == "heartbeat":
                self.last_heartbeat = now
            elif command == "load_recipe":
                self.engine.load(Recipe.from_dict(packet["recipe"]))
            elif command == "start":
                self.engine.start(now)
                self.last_heartbeat = now
            elif command == "manual":
                was_idle = self.engine.state == "idle"
                self.engine.manual(packet["valves"], packet["pump_percent"])
                if was_idle:
                    self.last_heartbeat = now
            elif command == "stop":
                self.engine.stop()
            elif command == "clear_fault":
                self.engine.clear_fault()
            else:
                raise ValueError("Unknown command")
        except (ValueError, KeyError) as error:
            reply.update(type="error", ok=False, error=str(error))
        self.events.append(reply)

    def poll(self, now=None):
        now = self.clock() if now is None else now
        self._advance(now)
        pump = self.engine.pump_percent
        flow = pump * SIMULATED_FLOW_PER_PERCENT if any(self.engine.valves) else 0.0
        flow *= 1 + 0.015 * math.sin(now)
        self.mass += flow / 60 * max(0, min(now - self.last_poll, 5.0))
        self.last_poll = now
        events, self.events = self.events, []
        events.append({"v": 1, "type": "telemetry", "uptime_ms": int((now-self.started)*1000) & 0xffffffff,
            "state": self.engine.state, "step_index": self.engine.step_index, "cycle": self.engine.cycle,
            "remaining_s": self.engine.remaining_s, "valves": list(self.engine.valves), "pump_percent": pump,
            "pressure_psi": pump * 0.12, "flow_ml_min": flow, "pump_feedback_v": pump / 10,
            "flow_settling": self.engine.flow_settling,
            "fault": self.engine.fault, "hardware_verified": False, "simulation": True})
        return events

    def close(self):
        self.engine.stop()

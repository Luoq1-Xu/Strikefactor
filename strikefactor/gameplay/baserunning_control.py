"""Explicit one-base commands and a generous live decision window, no RNG.

Manual running gets one ordinary base. Every later base has an explicit
Send destination. Sends queue: each press names one base past the last one
queued, and the runner takes them in order as he reaches each bag. Each
runner keeps his own queue: selecting another runner changes only whom the
Send and Retreat keys command. The clock closes only after possession and
routes settle.
"""

from dataclasses import dataclass, field

DECISION_WINDOW_S = 2.5


@dataclass
class BaserunningControl:
    mode: str = "auto"
    runner_id: str | None = None
    opened_s: float | None = None
    requested_s: float | None = None
    executed_s: float | None = None
    destination: int | None = None
    state: str = "waiting"
    reason: str | None = None
    # runner_id -> the furthest base queued for him. A runner keeps his queue
    # while the player selects and commands another.
    queued: dict = field(default_factory=dict)
    deadline_s: float | None = None
    closed: bool = False
    commands: list = field(default_factory=list)
    selected_by_player: bool = False

    def open(self, runner_id, time_s):
        if self.mode != "manual" or self.closed:
            return
        if self.runner_id != runner_id:
            self.runner_id = runner_id
            pending = self.queued.get(runner_id)
            self.state, self.destination = ("available", None) if pending is None else ("armed", pending)
            self.requested_s = None
        if self.opened_s is None:
            self.opened_s = time_s

    @property
    def pending_base(self):
        """The furthest base queued for the selected runner."""
        return self.queued.get(self.runner_id)

    @property
    def closes_s(self):
        return self.deadline_s

    def available(self, time_s):
        return (self.mode == "manual" and not self.closed and self.opened_s is not None
                and time_s >= self.opened_s
                and (self.deadline_s is None or time_s < self.deadline_s))

    def request(self, time_s, base):
        """Queue `base`, the next bag past the runner's target or the last queued one.

        A press while a send is already queued adds to it rather than being
        dropped: three quick presses from first are 2B, 3B and home.
        """
        if not self.available(time_s) or self.requested_s == time_s:
            return False
        self.requested_s, self.queued[self.runner_id] = time_s, base
        self.destination, self.state = base, "armed"
        self.deadline_s, self.reason = None, None
        self.commands.append(dict(action="send", runner_id=self.runner_id, base=base,
                                  time_s=time_s, executed_s=None, status="queued"))
        return True

    def can_override(self, runner_id):
        return runner_id in self.queued and not self.closed

    def commit(self, runner_id, base, time_s):
        """Execute this runner's earliest queued base; any later ones stay queued."""
        if not self.can_override(runner_id) or base > self.queued[runner_id]:
            return False
        self.executed_s = time_s
        self._queued_sends(runner_id)[0].update(executed_s=time_s, status="executed")
        if base == self.queued[runner_id]:
            del self.queued[runner_id]
            if runner_id == self.runner_id:
                self.destination, self.state = base, "committed"
        return True

    def _queued_sends(self, runner_id):
        return [c for c in self.commands if c["action"] == "send" and c["status"] == "queued"
                and c["runner_id"] == runner_id]

    def cancel_pending(self, reason, runner_id=None):
        """Drop one runner's queue: the selected runner's unless another is named."""
        rid = self.runner_id if runner_id is None else runner_id
        if self.queued.pop(rid, None) is None:
            return False
        for command in self._queued_sends(rid):
            command.update(status="cancelled", reason=reason)
        return True

    def retreat(self, base, time_s, *, hold=False):
        if not self.available(time_s):
            return False
        if (self.commands and self.commands[-1]["action"] in ("retreat", "hold")
                and self.commands[-1]["time_s"] == time_s):
            return False
        self.cancel_pending("retreat" if not hold else "hold")
        self.requested_s = self.executed_s = time_s
        self.destination, self.state = base, "available" if hold else "returning"
        self.deadline_s, self.reason = None, None
        self.commands.append(dict(action="hold" if hold else "retreat", runner_id=self.runner_id,
                                  base=base, time_s=time_s, executed_s=time_s, status="executed"))
        return True

    def expire(self, reason):
        for rid in list(self.queued):
            self.cancel_pending(reason, rid)
        self.closed, self.reason = True, reason
        if self.state != "completed":
            self.state = "expired"

    def tick(self, time_s, routes, *, inning_ended=False, settled_s=None):
        if inning_ended:
            self.expire("inning ended")
            return
        route = routes.get(self.runner_id)
        if route is not None and self.pending_base is None:
            if self.state in ("committed", "returning") and time_s >= route.arrival_s:
                self.state = "completed"
        if settled_s is None:
            self.deadline_s = None
        elif self.deadline_s is None:
            self.deadline_s = settled_s + DECISION_WINDOW_S
        if self.deadline_s is not None and time_s >= self.deadline_s:
            self.expire("window closed")

    def remaining(self, time_s):
        if self.deadline_s is None:
            return 1.0
        return max(0.0, min(1.0, (self.deadline_s-time_s) / DECISION_WINDOW_S))

"""Executable reference model of the order-preserving event adapter.

NOT deployable code. A deterministic, virtual-clock simulation whose only purpose is to
prove the design's claims under the brief's constraints (see verification/README.md).
Each class maps to a box in diagrams/component.svg:

    Broker          Managed Kafka topics, offsets, retention        (ADR-0001)
    PartitionWorker key-ordered consumer, stages 1-8                (ADR-0001/2/4)
    Ledger          delivery_ledger + outbox + audit (Cloud SQL)     (ADR-0003)
    KeyState        customer_state + parked_event (Cloud SQL)        (ADR-0002)
    TokenBucket     per-tenant GCRA limiter (Memorystore)            (ADR-0004)
    Breaker         per-tenant circuit breaker                       (ADR-0004)
    ProviderStub    the provider: 100 req/s, 429, 5xx, idempotency   (A3)
"""
from __future__ import annotations

import hashlib
import heapq
import json
import random
import zlib
from collections import defaultdict, deque
from dataclasses import dataclass, field

TERMINAL = frozenset({"ACCEPTED", "REJECTED", "SUPPRESSED", "EXPIRED", "SKIPPED", "FAILED"})


@dataclass(frozen=True)
class Config:
    partitions: int = 12            # 48 in production; semantics do not depend on the count
    tick_ms: int = 10
    provider_limit_rps: int = 100   # given
    client_rate_rps: int = 90       # ADR-0004: rate + burst <= limit in any 1 s window
    client_burst: int = 10
    buffer_cap: int = 2_000         # per worker, then pause() fetching
    tenant_cap: int = 400           # per worker and tenant, then redirect to the deferred lane
    park_cap: int = 1_000           # held events per parked customer
    park_total_cap: int = 50_000    # held events across all customers
    quarantine_customers: int = 20  # ADR-0002: distinct customers of one tenant rejected with one reason
    quarantine_window_ms: int = 60_000   # ...within this window quarantines the tenant
    tenant_hold_cap: int = 10_000   # held events of one quarantined tenant
    outbox_pause_rows: int = 250_000  # unrelayed outbox rows at which fetching pauses (ADR-0003)
    outbox_resume_rows: int = 50_000
    breaker_failures: int = 5
    breaker_open_ms: tuple[int, int] = (2_000, 60_000)
    probe_lease_ms: int = 5_000        # > the 3 s client timeout: a probe lost with its worker lapses
    backoff_ms: tuple[int, int] = (200, 30_000)
    max_attempts: int = 5           # while the breaker is CLOSED; outage time is free
    idempotency_window_ms: int = 24 * 3600_000   # A3: the provider remembers a key at least this long
    resend_cutoff_ms: int = 20 * 3600_000        # ADR-0003: never retry an unanswered call after this
    global_degraded: float = 0.5    # share of open breakers at which redirecting stops
    latency_ms: tuple[int, int] = (100, 400)


# --------------------------------------------------------------------- reference data

TEMPLATES = {
    ("tmpl_appt_reminder", 3): {"required": {"firstName", "appointmentTime", "clinicName"},
                                "channels": {"SMS", "WHATSAPP"}},
    ("tmpl_welcome", 1): {"required": {"firstName"}, "channels": {"SMS", "EMAIL", "WHATSAPP"}},
}


def event(eid, tenant, customer, seq, t_ms, *, template=("tmpl_welcome", 1), params=None,
          channel="SMS", purpose="TRANSACTIONAL", consent="GRANTED", ttl_ms=24 * 3600_000, revision=0):
    """A simplified ContactRequested v1 envelope (contracts/schemas): same fields that matter."""
    return {
        "id": eid, "tenantId": tenant, "customerId": customer, "sequence": seq, "time": t_ms,
        "templateId": template[0], "templateVersion": template[1],
        "parameters": {"firstName": "Asha"} if params is None else params,
        "channel": channel, "purpose": purpose, "consent": consent,
        "expiresAt": t_ms + ttl_ms, "revision": revision,
    }


def validate(env) -> str | None:
    """Deterministic semantic validation. Returns a reason code or None."""
    tmpl = TEMPLATES.get((env["templateId"], env["templateVersion"]))
    if tmpl is None:
        return "TEMPLATE_UNKNOWN"
    if env["channel"] not in tmpl["channels"]:
        return "CHANNEL_NOT_ALLOWED_FOR_TEMPLATE"
    if tmpl["required"] - set(env["parameters"]):
        return "TEMPLATE_PARAM_MISSING"
    return None


def key_of(env) -> tuple[str, int]:
    return env["id"], env["revision"]


def payload_hash(env) -> str:
    """SHA-256 of the canonical content. `time` is excluded: in this model it is the publish time."""
    content = {k: v for k, v in env.items() if k != "time"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def partition_for(env, partitions: int) -> int:
    # Record key tenantId:customerId (Kafka uses murmur2; any stable hash shows the same thing).
    return zlib.crc32(f"{env['tenantId']}:{env['customerId']}".encode()) % partitions


# -------------------------------------------------------------------------- broker

class Broker:
    def __init__(self, partitions: int):
        self.partitions = partitions
        self.topics: dict[str, list[list]] = {}
        self.committed: dict[tuple[str, int], int] = defaultdict(int)

    def create(self, topic):
        self.topics[topic] = [[] for _ in range(self.partitions)]

    def produce(self, topic, env, now):
        self.topics[topic][partition_for(env, self.partitions)].append((now, env))

    def lag(self, topic) -> int:
        return sum(len(log) - self.committed[(topic, p)] for p, log in enumerate(self.topics[topic]))

    def oldest_unconsumed_age_ms(self, topic, now) -> int:
        ages = [now - log[c][0] for p, log in enumerate(self.topics[topic])
                if (c := self.committed[(topic, p)]) < len(log)]
        return max(ages, default=0)


# ----------------------------------------------------------------- shared services

class TokenBucket:
    """Per-tenant limiter shared by every worker (one Redis key per tenant in production)."""

    def __init__(self, cfg: Config):
        self.rate, self.burst = cfg.client_rate_rps / 1000, cfg.client_burst
        self.tokens: dict[str, float] = defaultdict(lambda: float(cfg.client_burst))
        self.last: dict[str, int] = defaultdict(int)
        self.not_before: dict[str, int] = defaultdict(int)     # set from 429 Retry-After

    def take(self, tenant, now) -> bool:
        if now < self.not_before[tenant]:
            return False
        self.tokens[tenant] = min(self.burst, self.tokens[tenant] + (now - self.last[tenant]) * self.rate)
        self.last[tenant] = now
        if self.tokens[tenant] >= 1:
            self.tokens[tenant] -= 1
            return True
        return False


class Breaker:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.state: dict[str, str] = defaultdict(lambda: "CLOSED")
        self.fails: dict[str, int] = defaultdict(int)
        self.open_until: dict[str, int] = defaultdict(int)
        self.open_ms: dict[str, int] = defaultdict(lambda: cfg.breaker_open_ms[0])
        self.probe_until: dict[str, int] = defaultdict(int)     # a probe is a lease, not a flag
        self.opened = 0

    def allow(self, tenant, now) -> bool:
        if self.state[tenant] == "OPEN" and now >= self.open_until[tenant]:
            self.state[tenant] = "HALF_OPEN"
        if self.state[tenant] == "HALF_OPEN":
            if now < self.probe_until[tenant]:
                return False
            self.probe_until[tenant] = now + self.cfg.probe_lease_ms
            return True
        return self.state[tenant] == "CLOSED"

    def cancel_probe(self, tenant):
        self.probe_until[tenant] = 0

    def success(self, tenant):
        self.state[tenant], self.fails[tenant], self.probe_until[tenant] = "CLOSED", 0, 0
        self.open_ms[tenant] = self.cfg.breaker_open_ms[0]

    def failure(self, tenant, now):
        self.probe_until[tenant] = 0
        self.fails[tenant] += 1
        half_open = self.state[tenant] == "HALF_OPEN"
        if half_open or self.fails[tenant] >= self.cfg.breaker_failures:
            if half_open:
                self.open_ms[tenant] = min(self.open_ms[tenant] * 2, self.cfg.breaker_open_ms[1])
            if self.state[tenant] == "CLOSED":
                self.opened += 1
            self.state[tenant], self.open_until[tenant] = "OPEN", now + self.open_ms[tenant]


class Ledger:
    """delivery_ledger + outbox + audit_log. Every record() is one DB transaction."""

    def __init__(self):
        self.status: dict[tuple[str, int], str] = {}
        self.attempts: dict[tuple[str, int], int] = defaultdict(int)
        self.payload_hash: dict[tuple[str, int], str] = {}
        self.ambiguous_since: dict[tuple[str, int], int] = {}   # first unanswered attempt
        self.outbox: list[dict] = []
        self.audit: list[dict] = []

    def record(self, env, status, now, reason=None, blocked_by=None):
        self.status[key_of(env)] = status
        self.outbox.append({"eventId": env["id"], "revision": env["revision"], "tenantId": env["tenantId"],
                            "customerId": env["customerId"], "sequence": env["sequence"], "status": status,
                            "terminal": status in TERMINAL, "reason": reason, "blockedBy": blocked_by,
                            "attempts": self.attempts[key_of(env)], "time": now})


@dataclass
class Parked:
    blocking: dict
    reason: str
    since: int
    held: list = field(default_factory=list)


class KeyState:
    """customer_state + parked_event. Only non-ACTIVE customers have rows (tiny)."""

    def __init__(self):
        self.parked: dict[str, Parked] = {}
        self.deferred: dict[str, int] = defaultdict(int)        # events of the key on the deferred lane
        self.main_inflight: dict[str, int] = defaultdict(int)   # events of the key in main lanes
        self.last_terminal_seq: dict[str, int] = {}              # advanced only with a terminal outcome


class ProviderStub:
    """The provider as the brief describes it, plus Idempotency-Key semantics (A3)."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.window: dict[str, deque] = defaultdict(deque)
        self.outages: list[tuple[int, int]] = []
        self.idem: dict[str, tuple[int, dict]] = {}      # key -> (time first seen, response)
        self.timeouts: list[tuple[int, int]] = []       # processed, but the response is lost
        self.sent: dict[str, list[tuple[int, str, int]]] = defaultdict(list)   # customer -> (seq, id, rev)
        self.accepted = 0
        self.idempotent_replays = 0
        self.http_429 = 0
        self.max_rate: dict[str, int] = defaultdict(int)
        self.reject_ids: set[str] = set()

    def call(self, env, now):
        tenant = env["tenantId"]
        window = self.window[tenant]
        while window and window[0] <= now - 1000:
            window.popleft()
        if any(start <= now < end for start, end in self.outages):
            return {"status": 503}
        if len(window) >= self.cfg.provider_limit_rps:
            self.http_429 += 1
            return {"status": 429, "retry_after_ms": 1000}
        window.append(now)
        self.max_rate[tenant] = max(self.max_rate[tenant], len(window))
        idem_key = f"{tenant}:{env['id']}:{env['revision']}"
        if idem_key in self.idem and now - self.idem[idem_key][0] > self.cfg.idempotency_window_ms:
            del self.idem[idem_key]                     # the provider has forgotten the key
        if idem_key in self.idem:
            self.idempotent_replays += 1
            resp = {**self.idem[idem_key][1], "idempotent_replay": True}
        elif env["id"] in self.reject_ids:
            return {"status": 422}
        else:
            self.accepted += 1
            resp = {"status": 202, "message_id": f"pm_{self.accepted:07d}"}
            self.idem[idem_key] = (now, resp)
            self.sent[env["customerId"]].append((env["sequence"], env["id"], env["revision"]))
        if any(start <= now < end for start, end in self.timeouts):
            return {"status": None}                     # delivered, but the adapter never hears
        return resp


# --------------------------------------------------------------------------- worker

@dataclass
class Item:
    offset: int
    env: dict


class PartitionWorker:
    """One partition of one consumer group: stages 1-8 of the component diagram."""

    def __init__(self, sim: "Sim", topic: str, partition: int):
        self.sim, self.topic, self.partition = sim, topic, partition
        self.deferred_lane = topic == "contact.deferred"
        self.generation = 0
        self._reset()
        self.next_offset = 0
        self.max_buffered = 0

    def _reset(self):
        self.done: set[int] = set()
        self.lanes: dict[str, deque[Item]] = {}
        self.lane_ids: set[tuple[str, int]] = set()
        self.busy: set[str] = set()
        self.ready: dict[str, deque[str]] = {}
        self.in_ready: set[str] = set()
        self.waiting: list[tuple[int, str]] = []
        self.buffered = 0
        self.tenant_buffered: dict[str, int] = defaultdict(int)
        self.last_seen_seq: dict[str, int] = {}

    @property
    def log(self):
        return self.sim.broker.topics[self.topic][self.partition]

    # ---------------------------------------------------------------- offsets

    def commit(self):
        k = (self.topic, self.partition)
        c = self.sim.broker.committed[k]
        while c in self.done:
            self.done.discard(c)
            c += 1
        self.sim.broker.committed[k] = c

    # ------------------------------------------------- stages 1-3: fetch, dedup, route

    def fetch(self, now, max_records=500):
        if self.sim.relay_paused:
            return                                   # ADR-0003: a lagging relay pauses fetching
        degraded = self.sim.degraded()
        n = 0
        while self.next_offset < len(self.log) and n < max_records and self.buffered < self.sim.cfg.buffer_cap:
            _, env = self.log[self.next_offset]
            self._route(Item(self.next_offset, env), now, degraded)
            self.next_offset += 1
            n += 1
        self.max_buffered = max(self.max_buffered, self.buffered)

    def _route(self, it: Item, now, degraded):
        s, env, cust = self.sim, it.env, it.env["customerId"]
        status = s.ledger.status.get(key_of(env))
        # Stage 2: a reused id with different content is still a duplicate, but it is counted and
        # alerted rather than silently absorbed (ADR-0003).
        first = s.ledger.payload_hash.setdefault(key_of(env), payload_hash(env))
        if first != payload_hash(env):
            s.metrics["event_id_conflicts"] += 1
        # Stage 2a: dedup on (eventId, revision). DEFERRED copies belong to the deferred lane.
        if (status in TERMINAL or status == "HELD" or key_of(env) in self.lane_ids
                or (status == "DEFERRED" and not self.deferred_lane)):
            s.metrics["duplicates_dropped"] += 1
            if self.deferred_lane and status in TERMINAL | {"HELD"}:
                s.keys.deferred[cust] -= 1
            self.done.add(it.offset)
            return
        # Stage 2b: a correction of the event the customer is parked on releases it (ADR-0002).
        parked = s.keys.parked.get(cust)
        if (parked and status is None and not self.deferred_lane and env["id"] == parked.blocking["id"]
                and env["revision"] > parked.blocking["revision"]):
            s.upstream_correction(cust, env, now)
            self.done.add(it.offset)
            return
        # Stage 2c: sequence guard. The high-water mark moves only with terminal outcomes, so a
        # re-fetch after a crash is never mistaken for a stale event. Any event not seen before,
        # including a correction that arrives after the customer moved on, is stale below it.
        if status is None and env["sequence"] <= s.keys.last_terminal_seq.get(cust, -1):
            s.metrics["stale_sequence_dropped"] += 1
            s.ledger.record(env, "SKIPPED", now, reason="STALE_SEQUENCE")   # still one terminal result
            self.done.add(it.offset)
            return
        if not self.deferred_lane:
            seen = self.last_seen_seq.get(cust)
            if seen is not None and env["sequence"] > seen + 1:
                s.metrics["sequence_gaps"] += 1            # alert only: never block on upstream gaps
            self.last_seen_seq[cust] = max(seen or 0, env["sequence"])
        if cust in s.erased:                               # ADR-0005: never send after erasure
            self._finish(it, "SUPPRESSED", now, "CUSTOMER_ERASED")
            return
        # Stage 3: route by customer state, before any validation.
        if cust in s.keys.parked or env["tenantId"] in s.quarantined:
            if self.deferred_lane:
                s.keys.deferred[cust] -= 1
            self._hold(it, now)
            return
        if not self.deferred_lane:
            over_quota = self.tenant_buffered[env["tenantId"]] >= s.cfg.tenant_cap and not degraded
            if s.keys.deferred[cust] > 0 or over_quota:
                s.keys.deferred[cust] += 1
                s.ledger.status[key_of(env)] = "DEFERRED"
                s.broker.produce("contact.deferred", env, now)
                s.metrics["redirected_to_deferred"] += 1
                self.done.add(it.offset)
                return
            s.keys.main_inflight[cust] += 1
        self.lanes.setdefault(cust, deque()).append(it)
        self.lane_ids.add(key_of(env))
        self.buffered += 1
        self.tenant_buffered[env["tenantId"]] += 1
        self._mark_ready(cust)

    def _hold(self, it: Item, now):
        """Hold behind the parked customer or, failing that, behind its quarantined tenant."""
        s, cust = self.sim, it.env["customerId"]
        if cust in s.keys.parked:
            holder, cap, reason = s.keys.parked[cust], s.cfg.park_cap, "CUSTOMER_PARKED"
        else:
            holder, cap, reason = s.quarantined[it.env["tenantId"]], s.cfg.tenant_hold_cap, "TENANT_QUARANTINED"
        total = sum(len(p.held) for p in s.keys.parked.values()) + sum(len(q.held) for q in s.quarantined.values())
        if len(holder.held) >= cap or total >= s.cfg.park_total_cap:
            s.ledger.record(it.env, "REJECTED", now, reason="PARKED_OVERFLOW")
        else:
            holder.held.append(it.env)
            s.ledger.record(it.env, "HELD", now, reason=reason, blocked_by=holder.blocking["id"])
        self.done.add(it.offset)

    def _park(self, it: Item, status, reason, now):
        """Deterministic failure: DLQ the event; park the customer unless the tenant is INDEPENDENT."""
        s, cust = self.sim, it.env["customerId"]
        s.ledger.record(it.env, status, now, reason=reason)
        s.keys.last_terminal_seq[cust] = max(s.keys.last_terminal_seq.get(cust, -1), it.env["sequence"])
        s.dlq.append({"eventId": it.env["id"], "customerId": cust, "reason": reason, "time": now})
        if status == "REJECTED":
            s.note_rejection(it.env, reason, now)
        if status == "REJECTED" and s.ordering_policy.get(it.env["tenantId"], "STRICT") == "INDEPENDENT":
            return                                   # ADR-0002: E2 to the DLQ, E3 proceeds
        s.keys.parked[cust] = Parked(it.env, reason, now)
        s.metrics["customers_parked"] += 1

    # ------------------------------------------------------------- lane helpers

    def _mark_ready(self, cust):
        if cust not in self.in_ready and cust not in self.busy and self.lanes.get(cust):
            self.in_ready.add(cust)
            self.ready.setdefault(self.lanes[cust][0].env["tenantId"], deque()).append(cust)

    def _pop_head(self, cust) -> Item:
        it = self.lanes[cust].popleft()
        self.lane_ids.discard(key_of(it.env))
        self.buffered -= 1
        self.tenant_buffered[it.env["tenantId"]] -= 1
        if not self.deferred_lane:
            self.sim.keys.main_inflight[cust] -= 1
        if not self.lanes[cust]:
            del self.lanes[cust]
        return it

    def _finish(self, it: Item, status, now, reason=None):
        """Terminal, non-parking outcome: record it and let the customer continue."""
        s, cust = self.sim, it.env["customerId"]
        s.ledger.record(it.env, status, now, reason=reason)
        s.keys.last_terminal_seq[cust] = max(s.keys.last_terminal_seq.get(cust, -1), it.env["sequence"])
        if self.deferred_lane:
            s.keys.deferred[cust] -= 1
        self.done.add(it.offset)

    # ------------------------------------------------------ stages 4-7: dispatch

    def dispatch(self, now):
        s = self.sim
        while self.waiting and self.waiting[0][0] <= now:
            self._mark_ready(heapq.heappop(self.waiting)[1])
        for tenant in list(self.ready):
            queue = self.ready[tenant]
            while queue:
                cust = queue[0]
                lane = self.lanes.get(cust)
                if not lane or cust in self.busy:
                    queue.popleft(); self.in_ready.discard(cust)
                    continue
                it = lane[0]
                env = it.env
                if cust in s.keys.parked or tenant in s.quarantined:   # parked while queued -> hold
                    self._pop_head(cust)
                    if self.deferred_lane:
                        s.keys.deferred[cust] -= 1
                    self._hold(it, now)
                    continue
                if self.deferred_lane and s.keys.main_inflight[cust] > 0:
                    queue.popleft(); self.in_ready.discard(cust)    # older events still in a main lane
                    heapq.heappush(self.waiting, (now + 50, cust))
                    continue
                if cust in s.erased:                                # erased while buffered
                    self._pop_head(cust)
                    self._finish(it, "SUPPRESSED", now, "CUSTOMER_ERASED")
                    continue
                reason = validate(env)                              # stage 4
                if reason:
                    self._pop_head(cust)
                    s.metrics["validation_failed"] += 1
                    if self.deferred_lane:
                        s.keys.deferred[cust] -= 1
                    self._park(it, "REJECTED", reason, now)
                    self.done.add(it.offset)
                    continue
                if env["consent"] != "GRANTED" or s.consent_revoked.get((cust, env["channel"], env["purpose"])):
                    self._pop_head(cust)                            # stage 5: live consent wins
                    self._finish(it, "SUPPRESSED", now, "CONSENT_NOT_GRANTED")
                    continue
                if now > env["expiresAt"]:
                    self._pop_head(cust)
                    self._finish(it, "EXPIRED", now, "TTL_EXCEEDED")
                    continue
                unanswered = s.ledger.ambiguous_since.get(key_of(env))
                if unanswered is not None and now - unanswered > s.cfg.resend_cutoff_ms:
                    self._pop_head(cust)                            # the key may have expired (A3)
                    s.metrics["outcome_unknown"] += 1
                    if self.deferred_lane:
                        s.keys.deferred[cust] -= 1
                    self._park(it, "FAILED", "OUTCOME_UNKNOWN", now)
                    self.done.add(it.offset)
                    continue
                if not s.breaker.allow(tenant, now):                # stage 6
                    break
                if not s.buckets.take(tenant, now):
                    s.breaker.cancel_probe(tenant)
                    s.metrics["throttle_waits"] += 1
                    break
                queue.popleft(); self.in_ready.discard(cust)
                self.busy.add(cust)
                s.ledger.status[key_of(env)] = "SENDING"            # persisted before the call
                s.ledger.attempts[key_of(env)] += 1
                s.send(self, cust, it, now)                         # stage 7
            if not queue:
                del self.ready[tenant]

    # ------------------------------------------------------ stage 8: outcomes

    def on_response(self, generation, cust, it: Item, resp, now):
        if generation != self.generation:          # this worker crashed meanwhile; the event is re-fetched
            return
        s, env, tenant, code = self.sim, it.env, it.env["tenantId"], resp["status"]
        self.busy.discard(cust)
        if code == 202:
            s.breaker.success(tenant)
            self._pop_head(cust)
            self._finish(it, "ACCEPTED", now)
            s.metrics["accepted"] += 1
            s.latencies.append((tenant, now - env["time"]))
            self._mark_ready(cust)
        elif code == 429:
            s.metrics["http_429"] += 1
            s.buckets.not_before[tenant] = max(s.buckets.not_before[tenant], now + resp["retry_after_ms"])
            heapq.heappush(self.waiting, (now + resp["retry_after_ms"], cust))
        elif code is not None and 400 <= code < 500:
            self._pop_head(cust)
            if self.deferred_lane:
                s.keys.deferred[cust] -= 1
            self._park(it, "REJECTED", "PROVIDER_REJECTED", now)
            self.done.add(it.offset)
            self._mark_ready(cust)
        else:
            k = key_of(env)
            if code is None:                       # timeout: the provider may have processed it
                s.metrics["timeouts"] += 1
                s.ledger.ambiguous_since.setdefault(k, now)
            else:
                s.metrics["http_5xx"] += 1
            s.breaker.failure(tenant, now)
            if s.breaker.state[tenant] != "CLOSED":
                s.ledger.attempts[k] -= 1          # outage time (incl. the call that trips it) burns nothing
            if s.ledger.attempts[k] >= s.cfg.max_attempts:
                self._pop_head(cust)
                if self.deferred_lane:
                    s.keys.deferred[cust] -= 1
                self._park(it, "FAILED", "RETRIES_EXHAUSTED", now)
                self.done.add(it.offset)
                self._mark_ready(cust)
                return
            base, cap = s.cfg.backoff_ms
            delay = s.rng.uniform(0, min(cap, base * 2 ** max(0, s.ledger.attempts[k] - 1)))   # full jitter
            heapq.heappush(self.waiting, (now + int(delay), cust))

    def crash(self):
        """Process death: in-memory state is lost; restart from the committed offset."""
        if not self.deferred_lane:
            for cust, lane in self.lanes.items():
                self.sim.keys.main_inflight[cust] -= len(lane)
        self.generation += 1
        self._reset()
        self.next_offset = self.sim.broker.committed[(self.topic, self.partition)]
        self.sim.metrics["worker_crashes"] += 1


# ------------------------------------------------------------------------------- sim

class Sim:
    def __init__(self, cfg: Config = Config(), seed: int = 7):
        self.cfg, self.now, self.rng = cfg, 0, random.Random(seed)
        self.broker = Broker(cfg.partitions)
        self.broker.create("contact.requested")
        self.broker.create("contact.deferred")
        self.ledger, self.keys = Ledger(), KeyState()
        self.buckets, self.breaker = TokenBucket(cfg), Breaker(cfg)
        self.provider = ProviderStub(cfg)
        self.metrics: dict[str, int] = defaultdict(int)
        self.dlq: list[dict] = []
        self.latencies: list[tuple[str, int]] = []
        self.consent_revoked: dict[tuple[str, str, str], bool] = {}
        self.ordering_policy: dict[str, str] = {}               # tenant -> STRICT (default) | INDEPENDENT
        self.quarantined: dict[str, Parked] = {}                # tenant -> what tripped it, held events
        self.erased: set[str] = set()                           # erasure tombstones (ADR-0005)
        self._rejections: dict[tuple[str, str], deque] = defaultdict(deque)
        self.tenants: set[str] = set()
        self.relay_down: list[tuple[int, int]] = []         # windows when the CDC relay is stopped
        self.relayed = 0                                     # outbox rows already published
        self.relay_paused = False
        self.max_unrelayed = 0
        self.series: list[dict] = []
        self._pending: list = []
        self._seq = 0
        self._schedule: list[tuple[int, dict]] = []
        self._cursor = 0
        self.workers = [PartitionWorker(self, t, p)
                        for t in ("contact.requested", "contact.deferred") for p in range(cfg.partitions)]

    # ----------------------------------------------------------------- inputs

    def publish(self, events):
        for env in events:
            self.tenants.add(env["tenantId"])
            self._schedule.append((env["time"], env))
        self._schedule.sort(key=lambda x: x[0])

    def degraded(self) -> bool:
        bad = sum(1 for t in self.tenants if self.breaker.state[t] != "CLOSED")
        return bool(self.tenants) and bad / len(self.tenants) >= self.cfg.global_degraded

    def send(self, worker, cust, it, now):
        resp = self.provider.call(it.env, now)
        done_at = now + self.rng.randint(*self.cfg.latency_ms)
        self._seq += 1
        heapq.heappush(self._pending, (done_at, self._seq, worker, worker.generation, cust, it, resp))

    def note_rejection(self, env, reason, now):
        """ADR-0002: the same deterministic failure across many customers is a tenant fault."""
        tenant, window = env["tenantId"], self._rejections[(env["tenantId"], reason)]
        window.append((now, env["customerId"]))
        while window and window[0][0] < now - self.cfg.quarantine_window_ms:
            window.popleft()
        if tenant not in self.quarantined and len({c for _, c in window}) >= self.cfg.quarantine_customers:
            self.quarantined[tenant] = Parked(env, reason, now)
            self.metrics["tenants_quarantined"] += 1
            self.ledger.audit.append({"action": "QUARANTINE", "tenantId": tenant, "reason": reason,
                                      "actor": "adapter", "time": now})

    def erase_customer(self, customer):
        """An ERASED record on the consent stream: one transaction (ADR-0005)."""
        self.erased.add(customer)
        held = self.keys.parked.pop(customer).held if customer in self.keys.parked else []
        for q in self.quarantined.values():
            held += [e for e in q.held if e["customerId"] == customer]
            q.held = [e for e in q.held if e["customerId"] != customer]
        for env in held:
            self.ledger.record(env, "SUPPRESSED", self.now, reason="CUSTOMER_ERASED")
        if held:
            self.keys.last_terminal_seq[customer] = max(
                [self.keys.last_terminal_seq.get(customer, -1)] + [e["sequence"] for e in held])
        self.dlq = [d for d in self.dlq if d["customerId"] != customer]        # payload key shredded
        self.ledger.audit.append({"action": "ERASE", "customerId": customer, "actor": "consent-stream",
                                  "suppressedHeld": len(held), "time": self.now})

    # -------------------------------------------- operator plane (audited, ADR-0006)

    def operator_lift_quarantine(self, tenant, actor, justification):
        """After the tenant-level cause is fixed: release held events in order, via the deferred lane."""
        q = self.quarantined.pop(tenant)
        self.ledger.audit.append({"action": "LIFT_QUARANTINE", "tenantId": tenant, "actor": actor,
                                  "justification": justification, "time": self.now})
        self._rejections = defaultdict(deque, {k: v for k, v in self._rejections.items() if k[0] != tenant})
        for env in sorted(q.held, key=lambda e: (e["customerId"], e["sequence"], e["revision"])):
            self.ledger.status[key_of(env)] = "DEFERRED"
            self.keys.deferred[env["customerId"]] += 1
            self.broker.produce("contact.deferred", env, self.now)

    def operator_skip(self, customer, actor, justification, discard_held=False):
        # The blocking event keeps its REJECTED/FAILED result: it is already terminal (one per event).
        parked = self.keys.parked[customer]
        self.ledger.audit.append({"action": "SKIP", "customerId": customer, "eventId": parked.blocking["id"],
                                  "discardHeld": discard_held, "actor": actor,
                                  "justification": justification, "time": self.now})
        if discard_held:
            for env in parked.held:
                self.ledger.record(env, "SKIPPED", self.now, reason="OPERATOR_SKIPPED")
            self.keys.last_terminal_seq[customer] = max(
                [self.keys.last_terminal_seq.get(customer, -1)] + [e["sequence"] for e in parked.held])
        self._release(customer, [] if discard_held else parked.held)

    def upstream_correction(self, customer, corrected, now):
        """The CRM republished the blocking event as revision + 1: validated, audited, released."""
        parked = self.keys.parked[customer]
        reason = validate(corrected)
        self.ledger.audit.append({"action": "FIX", "customerId": customer, "eventId": corrected["id"],
                                  "revision": corrected["revision"], "actor": "crm-publisher",
                                  "valid": reason is None, "time": now})
        if reason:
            self.ledger.record(corrected, "REJECTED", now, reason=reason)   # new blocking revision
            parked.blocking = corrected
            return
        self._release(customer, [corrected] + parked.held)

    def operator_fix(self, customer, parameters_patch, actor, justification):
        parked = self.keys.parked[customer]
        fixed = {**parked.blocking, "parameters": {**parked.blocking["parameters"], **parameters_patch},
                 "revision": parked.blocking["revision"] + 1}
        if validate(fixed):
            raise ValueError("corrected event still invalid")   # API returns 422; nothing changes
        self.ledger.audit.append({"action": "FIX", "customerId": customer, "eventId": fixed["id"],
                                  "revision": fixed["revision"], "actor": actor,
                                  "justification": justification, "time": self.now})
        self._release(customer, [fixed] + parked.held)

    def operator_resolve_cohort(self, customers, parameters_patch, requested_by, approved_by, justification):
        """Cohort FIX (ADR-0006): four-eyes, membership pinned, each customer validated on its own."""
        if approved_by == requested_by:
            raise PermissionError("a cohort needs a second person to approve")
        released, failed = [], []
        for customer in customers:
            try:
                self.operator_fix(customer, parameters_patch, approved_by, justification)
                released.append(customer)
            except ValueError:
                failed.append(customer)                      # stays parked; the rest continue
        self.ledger.audit.append({"action": "COHORT_FIX", "customers": len(customers), "released": len(released),
                                  "failed": len(failed), "requestedBy": requested_by,
                                  "approvedBy": approved_by, "time": self.now})
        return released, failed

    def _release(self, customer, envs):
        # One transaction: PARKED -> DEFERRED(count) + outbox release rows; CDC publishes them
        # to the deferred lane in sequence order. Later events follow while count > 0.
        del self.keys.parked[customer]
        for env in sorted(envs, key=lambda e: (e["sequence"], e["revision"])):
            self.ledger.status[key_of(env)] = "DEFERRED"
            self.keys.deferred[customer] += 1
            self.broker.produce("contact.deferred", env, self.now)

    # ------------------------------------------------------------------ loop

    def run(self, until_ms, *, sample_every_ms=1000, stop_when_idle=True, on_tick=None):
        tick = self.cfg.tick_ms
        while self.now <= until_ms:
            while self._cursor < len(self._schedule) and self._schedule[self._cursor][0] <= self.now:
                self.broker.produce("contact.requested", self._schedule[self._cursor][1], self.now)
                self._cursor += 1
            while self._pending and self._pending[0][0] <= self.now:
                _, _, worker, gen, cust, it, resp = heapq.heappop(self._pending)
                worker.on_response(gen, cust, it, resp, self.now)
            self._relay()
            for w in self.workers:
                w.fetch(self.now)
                w.dispatch(self.now)
                w.commit()
            if on_tick:
                on_tick(self)
            if self.now % sample_every_ms == 0:
                self.series.append(self.sample())
            if stop_when_idle and self._cursor >= len(self._schedule) and self.idle():
                break
            self.now += tick
        return self

    def _relay(self):
        if not any(start <= self.now < end for start, end in self.relay_down):
            self.relayed = len(self.ledger.outbox)
        unrelayed = len(self.ledger.outbox) - self.relayed
        self.max_unrelayed = max(self.max_unrelayed, unrelayed)
        if unrelayed >= self.cfg.outbox_pause_rows:
            self.relay_paused = True
        elif unrelayed <= self.cfg.outbox_resume_rows:
            self.relay_paused = False

    def idle(self) -> bool:
        return (not self._pending and self.broker.lag("contact.requested") == 0
                and self.broker.lag("contact.deferred") == 0 and all(w.buffered == 0 for w in self.workers))

    def sample(self) -> dict:
        return {
            "t_s": self.now / 1000,
            "lag": self.broker.lag("contact.requested") + self.broker.lag("contact.deferred"),
            "oldest_age_s": self.broker.oldest_unconsumed_age_ms("contact.requested", self.now) / 1000,
            "in_memory": sum(w.buffered for w in self.workers),
            "breakers_open": sum(1 for t in self.tenants if self.breaker.state[t] != "CLOSED"),
            "parked": len(self.keys.parked),
            "oldest_park_age_s": max((self.now - p.since for p in self.keys.parked.values()), default=0) / 1000,
            "accepted": self.metrics["accepted"],
            "http_429": self.metrics["http_429"],
            "throttle_waits": self.metrics["throttle_waits"],
            "validation_failed": self.metrics["validation_failed"],
        }

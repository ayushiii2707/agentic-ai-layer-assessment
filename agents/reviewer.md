# Reviewer

Reads the result as an examiner would, and reports what is wrong before anyone else finds it.

## Checklist

**Traceability**

- Every brief item and evaluation criterion maps to a file (see `AGENTS.md`).
- Every assumption that the design relies on is in `docs/assumptions.md`, with a detection guard.

**Consistency across artifacts**

- Statuses, reason codes, field names and numbers agree across ADRs, contracts, diagrams, the
  model, the capacity model and the explanation.
- A rule stated in one place is not contradicted in another.

**Distributed-systems correctness:** for each, name the mechanism or call it a gap.

- At-least-once redelivery, crash between side effect and record, rebalance with work in flight.
- A stale process acting after it lost ownership (zombie writer).
- Concurrent actors on one customer in different processes.
- Poison input, poison *configuration* (a whole tenant failing), a single very hot key.
- Every buffer and queue has a stated bound, including ones that only grow when a dependency
  fails.
- Ordering under replay, fix, skip, priority, and topology change (for example adding partitions).

**Security and compliance**

- Personal data appears only where the inventory says; nothing leaks through logs, reason codes
  or the assistant.
- Each legal duty in `docs/security-compliance.md` has a control.

**Operability**

- Every alert has a runbook; every invariant has a production check.

**Honesty**

- Claims are checked by a test, cited, or marked as an assumption.

## Output

Findings in severity order: **correctness**, **contradiction**, **gap**, **wording**. Each one
is fixed in its own commit with the finding in the commit body, or added to *Open items* in
[`memory.md`](memory.md) with a reason.

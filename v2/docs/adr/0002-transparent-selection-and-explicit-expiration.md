# ADR 0002: Transparent selection and explicit expiration

Status: accepted on 2026-08-25.

## Decision

Candidate eligibility precedes one documented rank tuple. Every component and
rejection reason is persisted. Candidate generation requires an expiration
already accepted by the XNYS calendar policy; it never silently chooses the
earliest chain expiration. Provider delta is required and is not labeled true
probability of profit.

## Consequences

The legacy max-pain, safety, composite, normal-distance POP, and binary EV
scores have no execution role. Strategy behavior can be reproduced from event,
snapshot, configuration hash, expiration ledger, candidates, and signal.

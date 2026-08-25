# Paper risk policy: paper_risk_v1

The immutable canonical policy is `strategies/risk_policy_v1.json`.

- Maximum loss/trade: $250
- Maximum new risk/day: $1,000
- Maximum open positions: 4
- Maximum per symbol: 1
- Maximum per logical earnings event: 1
- Maximum quantity: 1 strategy unit

No pyramiding, averaging down, uncovered option, or replacement-before-terminal
order is permitted. Stale events/quotes, provider or broker uncertainty,
insufficient buying power, corporate-action uncertainty, reconciliation failure,
duplicate exposure, and active kill switches reject new risk.

Database and deployment kill switches are independent. A reconciliation switch
requires a successful documented reconciliation run before clearance.

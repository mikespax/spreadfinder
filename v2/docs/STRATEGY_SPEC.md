# Strategy specification: er_credit_hold_v1

**UNVALIDATED PAPER-RESEARCH STRATEGY**

Version `1.0.0` supports one-unit bull put or bear call credit verticals around
eligible confirmed earnings. It does not claim profitability, safety, or an
empirical probability of profit.

## Eligible events and timing

Only current `official` or `vendor_confirmed` BMO/AMC event revisions qualify.
Estimated, corroborated-without-policy, conflicting, unknown, superseded, stale,
or during-market revisions are rejected.

- AMC: enter in the same valid regular session before the release.
- BMO: enter in the previous valid regular session.
- Scan window: 30 minutes before actual calendar close.
- Order attempts: 20 through 5 minutes before close.
- Cancellation must be confirmed by 3 minutes before close.

Early closes and holidays come from the XNYS calendar. Persisted times are UTC.

## Expiration

Choose the earliest broker-supported expiration after the event with at least
180 regular market minutes following the event and no more than eight entry
calendar DTE. The reason for accepting or rejecting every expiration is stored.

## Candidate eligibility

Both legs must be same underlying, expiration, type, multiplier, and 1:1 ratio.
The short leg is OTM and the long leg further OTM. Provider delta must be fresh;
it is a descriptive proxy and is never labeled true POP.

The canonical configuration is `strategies/er_credit_hold_v1.json`. It includes
delta, credit, ROR, max-loss, OI, quote-width, quote-age, quantity, feed, and
repricing defaults. Constants are not scattered through execution code.

Displayed quote calculations are clearly separated from combination-order fills.
No value is called expected value without an empirical outcome model.

## Ranking

Eligibility precedes ranking. Candidates retain all rejection reasons and these
ordered rank components:

1. Greater short-strike distance as a multiple of implied move.
2. Delta closer to the target.
3. Tighter combined quote width.
4. Higher conservative return on risk.
5. Higher combined open interest.
6. Lower maximum dollar loss.
7. Side and OCC symbols as a stable tie-break.

Put and call candidates are generated separately and compared using the same
tuple. At most one signal exists per stable logical event and strategy version.

## Pricing

Entry begins near combined mid, never exceeds displayed best case, and never
falls below minimum credit or ROR. At most three attempts occur at 60-second
intervals. Entries and normal exits are combined multi-leg limit orders only.

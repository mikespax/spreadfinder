# Broker integration

## Operational boundary

`AlpacaPaperAdapter` has three configuration levels: `disabled`, `read_only`,
and `paper_order_enabled`. The default is `disabled`. The ordinary broker
mutation methods always refuse external transmission; separate permit-bearing
methods recheck the frozen mode, endpoint, boolean authorization, account ID,
account allowlist, deployment kill switch, permit expiry, event, quote, feed,
reconciliation, database kill-switch, connectivity, account status, and options
level gates.

This adapter is optional and is not the selected final broker. Domain types, order and
position ledgers, reconciliation, risk policy, P&L, jobs, and reports depend only on the
provider-neutral broker contract. ADR 0003 leaves external broker selection open and puts
Robinhood behind a separate official-capability audit.

Credentials do not change the operational level. Only the standard
`https://paper-api.alpaca.markets` Trading API is implemented for reads and
paper mutations. All other origins, including Alpaca's separately documented
Broker API sandbox, fail configuration validation because their paths and
authentication contracts differ.

## Official contract verification (2026-08-25)

The adapter was implemented against current official sources:

- [Options Level 3 Trading](https://docs.alpaca.markets/us/docs/options-level-3-trading)
  documents `order_class=mleg`, two-to-four legs, ratio quantities, position
  intents, and one combined order.
- [Create Order](https://docs.alpaca.markets/us/reference/postorder) states that
  an mleg positive limit is a debit and a negative limit is a credit. The
  internal positive credit is therefore negated only at the Alpaca boundary.
- [Options Trading Overview](https://docs.alpaca.markets/us/docs/options-trading-overview)
  documents mleg submit, cancel, replace, and their asynchronous failure modes.
- [Get Account](https://docs.alpaca.markets/us/reference/getaccount-1) and the
  options release notes document `options_buying_power`,
  `options_approved_level`, and `options_trading_level`; spreads require level 3.
- [Account activities](https://docs.alpaca.markets/us/docs/account-activities)
  documents fills, assignment, exercise, expiration, and fee activity types.
- [Activities SSE](https://docs.alpaca.markets/us/docs/activity-sse) states that
  multi-leg fills produce one trade event per leg with the same order ID.
- [Option snapshots](https://docs.alpaca.markets/us/v1.4.2/reference/optionsnapshots)
  distinguishes OPRA from the free modified/delayed indicative feed. Indicative
  data is not eligible for this strategy.
- The official `alpaca-py` repository supports mleg request objects, but direct
  typed REST is used here to retain exact signed-price semantics, raw sanitized
  payloads, explicit retry/idempotency control, and stable state mapping.

## Request rules

- Two legs, one buy and one sell, ratio one, same option type, expiration, root,
  and multiplier.
- OSI/OCC symbols are parsed and cross-checked against contract right, strike,
  and expiration before a request is built.
- Entry uses `sell_to_open` plus `buy_to_open`; ordinary closure uses
  `buy_to_close` plus `sell_to_close`.
- Limit and `day` only; `extended_hours=false`.
- Stable client order ID is mandatory.
- Replace and cancel first re-read the target order and verify its account,
  client order ID, and exact contract-side leg set against the permit-bound
  intent.
- A timeout after submission is resolved by client-order-ID lookup before any
  retry.

## Known paper limitations

Paper fills are not proof of realistic queue position, auction behavior,
assignment timing, or executable earnings liquidity. Broker-reported outcomes
are retained separately from conservative simulator adjustments. External
read-only checks were not run in this implementation because credentials and an
owner-approved account were not available. The initial adapter is polling-only;
streaming remains a documented follow-up. Alpaca position responses are
contract-level rather than strategy-level, so reconciliation groups them only
when ownership is unambiguous and otherwise activates a kill switch. Contract
multiplier metadata still requires a market-data or contract endpoint check;
the order boundary therefore validates the multiplier carried by the immutable
internal contract but cannot independently prove it from an order response.

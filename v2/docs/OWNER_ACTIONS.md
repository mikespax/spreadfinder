# Owner actions

No broker or data-provider owner action is needed to run the offline synthetic system or
private dashboard. Do not perform those external actions merely because the software
passes its tests. The already-created private database volume does require the one-time
local role split below before its next deployment.

## One-time action for the already-created private database volume

Before the next deployment, follow **Existing-volume role split** in
`docs/OPERATIONS_RUNBOOK.md`. This is required because the existing volume's bootstrap
role is named `spreadfinder`, while clean deployments now use `spreadfinder_admin` and a
separate runtime `spreadfinder_app` role. The procedure preserves the current database and
does not clear either kill switch. Do not hand-edit, print, or send the generated secrets.

## To enable read-only Alpaca diagnostics

1. Create or identify an owner-controlled Alpaca paper account and complete any terms,
   KYC, geographic eligibility, and options-permission steps directly with Alpaca.
2. Put the paper account ID and keys only in the protected deployment `.env`; never send
   them in chat, commit them, or put them in a URL.
3. Set `SPREADFINDER_BROKER_LEVEL=read_only`. Keep
   `SPREADFINDER_ALLOW_EXTERNAL_PAPER_ORDERS=false` and the deployment kill switch true.
4. Run `docker compose --env-file .env -p spreadfinder-paper-v2 run --rm api
   alpaca-diagnostic`. It prints status booleans/levels but no account ID or credentials.

## Before an external paper canary

All of the following remain owner-controlled blockers:

1. Obtain a confirmed automated earnings source with licensed exact BMO/AMC timing.
2. Confirm the option feed classification and that it satisfies the frozen strategy policy.
3. Confirm options spread level 3, paper buying power, and the exact paper account ID.
4. Add only that paper account to `SPREADFINDER_PAPER_ACCOUNT_ALLOWLIST_CSV`.
5. Complete a read-only reconciliation and a synthetic rehearsal of the exact payload.
6. Explicitly authorize one paper canary. Only then set execution mode `paper`, broker level
   `paper_order_enabled`, `ALLOW_EXTERNAL_PAPER_ORDERS=true`, and clear the deployment kill
   switch for the bounded window.
7. Immediately restore the disabled gates after the canary unless the owner explicitly
   authorizes continued paper operation.

No current step permits live money. Phase 7 remains unexecuted.

## Subsequent Robinhood capability audit

Before choosing an external broker, assign a read-only audit against current official
Robinhood documentation and owner-visible account capabilities. Verify whether an official
API supports paper trading, defined-risk multi-leg options, combination limits, idempotent
client IDs, complete order/fill/position/activity retrieval, assignment/expiration events,
market-data entitlement classification, and access for a Hungary-based owner. Do not use
unofficial endpoints, browser automation, credentials, or an order canary during that audit.

The preliminary public-doc check on 2026-08-25 found that Robinhood's official developer
portal documents a Crypto Trading API, while Robinhood support pages separately document
customer-facing vertical spreads and agent option tools. Those pages do not by themselves
establish a paper brokerage API, a supported multi-leg options API contract, Hungary access,
or automation terms. The exact next step is to obtain current official Robinhood brokerage
API documentation or written support confirmation for those five capabilities. If no
official paper multi-leg contract exists, Robinhood is ineligible for this experiment.

- Official developer portal: <https://docs.robinhood.com/>
- Official options strategy builder: <https://robinhood.com/us/en/support/articles/about-the-options-strategy-builder/>
- Official agent tool overview: <https://robinhood.com/us/en/support/articles/trading-with-your-agent/>

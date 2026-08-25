"""Source-only evidence of legacy behavior that v2 must not inherit.

These tests never import the legacy Flask graph and never make network calls.
"""

import math
import unittest
from pathlib import Path
from statistics import NormalDist

ROOT = Path(__file__).resolve().parents[3]


class LegacyCharacterizationTests(unittest.TestCase):
    def source(self, relative: str) -> str:
        return (ROOT / relative).read_text(encoding="utf-8")

    def test_earnings_record_has_no_confirmation_classification(self) -> None:
        source = self.source("services/earnings_data.py")
        table_block = source[source.index("CREATE TABLE IF NOT EXISTS earnings") :]
        table_block = table_block[: table_block.index("'''")]
        self.assertIn("report_time TEXT", table_block)
        self.assertNotIn("confirmation", table_block.lower())

    def test_scanner_uses_mixed_chain_twice_for_max_pain(self) -> None:
        source = self.source("routes/research.py")
        self.assertGreaterEqual(
            source.count("calculate_max_pain(options_chain, options_chain, stock_price)"),
            2,
        )

    def test_max_pain_payoff_directions_are_reversed(self) -> None:
        source = self.source("services/options_calculator.py")
        self.assertIn("max(strike - float(put_strike), 0)", source)
        self.assertIn("max(float(call_strike) - strike, 0)", source)

        puts = [(90.0, 1.0), (100.0, 1.0), (110.0, 1.0)]
        calls = [(90.0, 1.0), (100.0, 1.0), (110.0, 3.0)]
        strikes = [90.0, 100.0, 110.0]
        legacy_loss = {
            settlement: sum(max(settlement - strike, 0) * oi for strike, oi in puts)
            + sum(max(strike - settlement, 0) * oi for strike, oi in calls)
            for settlement in strikes
        }
        writer_loss = {
            settlement: sum(max(strike - settlement, 0) * oi for strike, oi in puts)
            + sum(max(settlement - strike, 0) * oi for strike, oi in calls)
            for settlement in strikes
        }
        self.assertEqual(min(legacy_loss, key=legacy_loss.get), 110.0)
        self.assertEqual(min(writer_loss, key=writer_loss.get), 100.0)

    def test_scanner_uses_normal_distance_pop_and_binary_ev(self) -> None:
        source = self.source("routes/research.py")
        self.assertIn("tte_days / 252", source)
        self.assertIn("norm.cdf((call_strike - stock_price)", source)
        self.assertIn("(call_pop * credit) - ((1 - call_pop) * max_loss)", source)

        spot = 100.0
        strike = 105.0
        iv = 0.40
        tte = 7 / 252
        pop = NormalDist().cdf((strike - spot) / (iv * spot * math.sqrt(tte)))
        maximum_loss = 5.0 - 0.50
        legacy_ev = pop * 0.50 - (1 - pop) * maximum_loss
        self.assertAlmostEqual(pop, 0.773372647623, places=12)
        self.assertAlmostEqual(legacy_ev, -0.633136761884, places=12)

    def test_recalculation_reuses_bid_max_loss_for_mid_ror(self) -> None:
        source = self.source("services/options_calculator.py")
        self.assertIn("max_loss = abs(short_strike - long_strike) - credit_bid", source)
        self.assertIn("ror_mid = (credit_mid / max_loss)", source)
        legacy_mid_ror = 0.80 / (5.0 - 0.50)
        reconciled_mid_ror = 0.80 / (5.0 - 0.80)
        self.assertAlmostEqual(legacy_mid_ror, 0.177777777778, places=12)
        self.assertAlmostEqual(reconciled_mid_ror, 0.190476190476, places=12)

    def test_backtest_counts_short_option_expiration_outcome_only(self) -> None:
        source = self.source("services/backtest_engine.py")
        self.assertIn("wins = sum(1 for trade in results if not trade['in_the_money'])", source)
        run_block = source[source.index("def run_backtest") :]
        self.assertNotIn("long_strike", run_block)
        self.assertNotIn("realized_pnl", run_block)

    def test_process_local_scheduler_is_torn_down_per_app_context(self) -> None:
        source = self.source("utils/scheduler.py")
        self.assertIn("app.teardown_appcontext(lambda exception: shutdown_scheduler())", source)
        self.assertGreaterEqual(source.count("hours=72"), 2)
        self.assertGreaterEqual(source.count("update_earnings_wrapper"), 3)

    def test_legacy_models_have_no_broker_lifecycle(self) -> None:
        source = self.source("models.py").lower()
        for forbidden in ("broker_order", "fill_id", "position_id", "assignment"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()

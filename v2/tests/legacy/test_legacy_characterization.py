"""Source-only evidence of legacy behavior that v2 must not inherit.

These tests never import the legacy Flask graph and never make network calls.
"""

from pathlib import Path
import unittest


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

    def test_scanner_uses_normal_distance_pop_and_binary_ev(self) -> None:
        source = self.source("routes/research.py")
        self.assertIn("tte_days / 252", source)
        self.assertIn("norm.cdf((call_strike - stock_price)", source)
        self.assertIn("(call_pop * credit) - ((1 - call_pop) * max_loss)", source)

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

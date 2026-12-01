import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from services.provento_sync_service import (
    BusinessQuantProventoProvider,
    SyncStats,
    _event_key,
    _match_existing,
    _normalize_brapi_event,
    _previous_business_day,
    _quantity_on_date,
)


class ProventoSyncUnitTests(unittest.TestCase):
    def test_stable_key_does_not_depend_on_rate(self):
        first = _event_key("BRAPI_ACAO", 7, "PETR4", "JCP", date(2025, 1, 10))
        second = _event_key("BRAPI_ACAO", 7, "PETR4", "JCP", date(2025, 1, 10))
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

    def test_previous_business_day_skips_weekend(self):
        self.assertEqual(_previous_business_day(date(2026, 11, 9)), date(2026, 11, 6))
        self.assertEqual(_previous_business_day(date(2026, 11, 10)), date(2026, 11, 9))

    def test_brapi_event_normalizes_jcp_and_eligibility(self):
        parsed = _normalize_brapi_event({
            "label": "JCP",
            "lastDatePrior": "2025-05-15 00:00:00+00",
            "exDate": "2025-05-16 00:00:00+00",
            "paymentDate": "2025-06-10 00:00:00+00",
            "rate": 0.35,
        }, "ACAO")
        self.assertEqual(parsed[0], "JCP")
        self.assertEqual(parsed[1], date(2025, 5, 15))
        self.assertEqual(parsed[4], date(2025, 5, 15))
        self.assertEqual(parsed[5], Decimal("0.35"))

    def test_event_matching_conciliates_manual_without_overwriting(self):
        manual = SimpleNamespace(
            id=5, tipo="DIVIDENDO", valor_por_unidade=Decimal("0.50"),
            data_com=date(2024, 4, 1), data_ex=date(2024, 4, 2),
            data_pagamento=date(2024, 4, 15),
        )
        class FakeDB:
            def scalars(self, _stmt):
                return SimpleNamespace(all=lambda: [manual])
        found = _match_existing(
            FakeDB(), 12, 3, "DIVIDENDO", date(2024, 4, 1),
            date(2024, 4, 2), date(2024, 4, 15), Decimal("0.5"), Decimal("100")
        )
        self.assertIs(found, manual)
        self.assertEqual(manual.id, 5)

    def test_position_is_reconstructed_at_eligibility_date(self):
        operations = [
            SimpleNamespace(tipo="COMPRA", quantidade=Decimal("100")),
            SimpleNamespace(tipo="COMPRA", quantidade=Decimal("40")),
            SimpleNamespace(tipo="VENDA", quantidade=Decimal("25")),
        ]
        class FakeDB:
            def scalars(self, _stmt):
                return SimpleNamespace(all=lambda: operations)
        self.assertEqual(_quantity_on_date(FakeDB(), 4, 8, date(2024, 5, 1)), Decimal("115"))

    @patch("services.provento_sync_service.requests.get")
    def test_businessquant_dps_parses_payment_dates_and_date_range(self, request):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"data": [
            {"dividend": 0.25, "ex_date": "2025-02-10", "payment_date": "2025-02-13"},
            {"dividend": 0.20, "ex_date": "2023-02-10", "payment_date": "2023-02-13"},
        ]}
        request.return_value = response
        provider = BusinessQuantProventoProvider("secret-key")
        events = provider.dividends("AAPL", date(2024, 1, 1), date(2025, 12, 31))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["rate"], Decimal("0.25"))
        self.assertEqual(events[0]["payment_date"], date(2025, 2, 13))
        self.assertEqual(request.call_args.args[0], "https://data.businessquant.com/dividends")
        self.assertEqual(request.call_args.kwargs["params"]["mode"], "dps")


    @patch("services.provento_sync_service.requests.get")
    def test_historical_ptax_selects_latest_observation_before_payment(self, request):
        from services.provento_sync_service import BrapiProventoProvider
        BrapiProventoProvider._usd_brl_year_observations.cache_clear()
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"results": [{"observations": [
            {"date": "2025-03-10", "value": 5.72},
            {"date": "2025-03-07", "value": 5.68},
        ]}]}
        request.return_value = response
        value = BrapiProventoProvider.historical_usd_brl(
            date(2025, 3, 10), "https://brapi.dev", "token", 10
        )
        self.assertEqual(value, Decimal("5.72"))
        self.assertEqual(request.call_args.kwargs["params"]["currency"], "USD-BRL")

    @patch("services.provento_sync_service.requests.get")
    def test_future_payment_has_no_guessed_exchange_rate(self, request):
        from services.provento_sync_service import BrapiProventoProvider
        future_date = date.today().replace(year=date.today().year + 1)
        value = BrapiProventoProvider.historical_usd_brl(
            future_date, "https://brapi.dev", "token", 10
        )
        self.assertIsNone(value)
        request.assert_not_called()

    @patch("services.provento_sync_service.requests.get")
    def test_businessquant_errors_do_not_leak_query_api_key(self, request):
        response = Mock()
        response.status_code = 403
        request.return_value = response
        provider = BusinessQuantProventoProvider("very-secret")
        with self.assertRaises(RuntimeError) as raised:
            provider.dividends("AAPL", date(2025, 1, 1), date(2025, 12, 31))
        self.assertNotIn("very-secret", str(raised.exception))

    def test_stats_include_reconciliation_counts(self):
        stats = SyncStats(manuais_conciliados=2, legados_conciliados=3)
        self.assertEqual(stats.manuais_conciliados + stats.legados_conciliados, 5)


if __name__ == "__main__":
    unittest.main()

import datetime as dt
import io
import json
import socket
import ssl
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

from flightseeker.combos import Combo
from flightseeker.config import Route, Settings
from flightseeker.fetch import EmptyResult, GoogleError, Quote, SerpApiError, google_fetcher, serpapi_price_insights


class SerpApiTests(unittest.TestCase):
    def setUp(self):
        context_patch = patch("flightseeker.fetch._serpapi_ssl_context", return_value=ssl.create_default_context())
        context_patch.start()
        self.addCleanup(context_patch.stop)
        self.combo = Combo("test", "TPE", "NRT", dt.date(2027, 2, 20), dt.date(2027, 2, 25))
        self.route = Route("test", ["TPE"], ["NRT"], self.combo.depart, self.combo.ret,
                           [6], max_stops=0, airlines=["CI", "BR"])

    @patch.dict("os.environ", {"SERPAPI_API_KEY": "test-secret"})
    @patch("flightseeker.fetch.urlopen")
    @patch("flightseeker.fetch.google_results", side_effect=GoogleError("Google unavailable"))
    @patch("flightseeker.fetch.google_query", return_value=SimpleNamespace(url=lambda: "https://example.test"))
    def test_google_error_uses_matching_serpapi_round_trip(self, query, results, request):
        self.route.return_arrival_hours = (12, 22)
        self.route.bag_estimate = 1000

        def segment(origin, destination, depart, arrive, code="CI"):
            return {"departure_airport": {"id": origin, "time": depart},
                    "arrival_airport": {"id": destination, "time": arrive},
                    "airline": "China Airlines", "flight_number": f"{code} 100"}

        outbound = segment("TPE", "NRT", "2027-02-20 11:00", "2027-02-20 15:00")
        too_early = segment("NRT", "TPE", "2027-02-25 08:00", "2027-02-25 11:00")
        wrong_airline = segment("NRT", "TPE", "2027-02-25 12:00", "2027-02-25 15:00", "XX")
        inbound = segment("NRT", "TPE", "2027-02-25 15:00", "2027-02-25 18:00")
        request.side_effect = [
            io.StringIO(json.dumps({"best_flights": [{"flights": [outbound], "price": 8000,
                                                        "departure_token": "out-token"}]})),
            io.StringIO(json.dumps({"other_flights": [{"flights": [too_early], "price": 7000},
                                                        {"flights": [wrong_airline], "price": 7500},
                                                        {"flights": [inbound], "price": 9000}]})),
        ]
        fake_flights = SimpleNamespace(FlightQuery=SimpleNamespace, get_flights=None)
        with patch.dict(sys.modules, {"fast_flights": fake_flights}):
            quote = google_fetcher(self.combo, self.route, Settings(adults=2, budget_airlines=["China Airlines"]))
        self.assertEqual((quote.source, quote.fare, quote.total), ("SerpApi", 9000, 11000))
        self.assertEqual(quote.return_reference, "15:00→18:00")
        self.assertEqual(quote.options, 1)
        params = parse_qs(urlsplit(request.call_args.args[0]).query)
        self.assertEqual(params["departure_token"], ["out-token"])
        self.assertEqual(params["stops"], ["1"])
        self.assertEqual(params["adults"], ["2"])

    @patch("flightseeker.fetch.time.sleep")
    @patch("flightseeker.fetch.serpapi_round_trip_quote")
    @patch("flightseeker.fetch.google_results")
    @patch("flightseeker.fetch.google_query", return_value=SimpleNamespace(url=lambda: "https://example.test"))
    def test_google_count_retries_before_using_serpapi(self, query, results, fallback, sleep):
        departure = SimpleNamespace(date=(2027, 2, 20), time=(9, 0))
        arrival = SimpleNamespace(date=(2027, 2, 20), time=(13, 0))
        flight = SimpleNamespace(price=9000, airlines=["China Airlines"], flights=[
            SimpleNamespace(departure=departure, arrival=arrival, duration=240),
        ])
        fake_flights = SimpleNamespace(FlightQuery=SimpleNamespace, get_flights=lambda _: [flight])
        with patch.dict(sys.modules, {"fast_flights": fake_flights}):
            results.side_effect = [[flight], [flight, flight]]
            quote = google_fetcher(self.combo, self.route, Settings(), min_options=2)
            self.assertEqual(quote.options, 2)
            fallback.assert_not_called()
            sleep.assert_called_once_with(2)

            results.reset_mock()
            results.side_effect = [[flight], EmptyResult("empty response"), []]
            fallback.return_value = Quote(8000, 0, ["China Airlines"], 0, "09:00→13:00", 240,
                                          "https://example.test", source="SerpApi")
            self.assertIs(google_fetcher(self.combo, self.route, Settings(), min_options=2), fallback.return_value)
            self.assertEqual(results.call_count, 3)
            fallback.assert_called_once()

            results.side_effect = [[flight], [], [flight]]
            fallback.side_effect = SerpApiError("HTTP 429")
            with self.assertRaisesRegex(GoogleError, "低於歷史最多 2 筆.*HTTP 429"):
                google_fetcher(self.combo, self.route, Settings(), min_options=2)

    @patch.dict("os.environ", {"SERPAPI_API_KEY": ""})
    @patch("flightseeker.fetch.urlopen")
    def test_missing_key_does_not_request(self, request):
        text, insights = serpapi_price_insights(self.combo, self.route, Settings())
        self.assertIn("未設定", text)
        self.assertEqual(insights, {})
        request.assert_not_called()

    @patch.dict("os.environ", {"SERPAPI_API_KEY": "test-secret"})
    @patch("flightseeker.fetch.urlopen")
    def test_history_and_matching_search_parameters(self, request):
        insights = {"price_level": "low", "typical_price_range": [12000, 18000],
                    "price_history": [[1700000000, 11000], [1700086400, 10000]]}
        request.return_value = io.StringIO(json.dumps({"price_insights": insights}))
        text, actual = serpapi_price_insights(self.combo, self.route, Settings(adults=2))
        self.assertEqual(actual, insights)
        self.assertIn("歷史最低 10,000 TWD（2 筆）", text)
        self.assertIn("常態區間 12,000–18,000", text)
        params = parse_qs(urlsplit(request.call_args.args[0]).query)
        self.assertEqual(request.call_args.kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(request.call_args.kwargs["context"].check_hostname)
        for key, value in {"departure_id": "TPE", "arrival_id": "NRT", "stops": "1",
                           "adults": "2", "include_airlines": "CI,BR",
                           "outbound_date": "2027-02-20", "return_date": "2027-02-25"}.items():
            self.assertEqual(params[key], [value])

    @patch.dict("os.environ", {"SERPAPI_API_KEY": "test-secret"})
    @patch("flightseeker.fetch.urlopen")
    def test_errors_do_not_expose_secret(self, request):
        request.side_effect = HTTPError("https://example.test/?api_key=test-secret", 429,
                                        "test-secret", None, None)
        text, insights = serpapi_price_insights(self.combo, self.route, Settings())
        self.assertEqual(text, "SerpApi HTTP 429")
        self.assertNotIn("test-secret", text)
        self.assertEqual(insights, {})

    @patch.dict("os.environ", {"SERPAPI_API_KEY": "test-secret"})
    @patch("flightseeker.fetch.urlopen")
    def test_missing_insights(self, request):
        request.return_value = io.StringIO('{"best_flights": []}')
        text, insights = serpapi_price_insights(self.combo, self.route, Settings())
        self.assertIn("未提供", text)
        self.assertEqual(insights, {})

    @patch.dict("os.environ", {"SERPAPI_API_KEY": "test-secret"})
    @patch("flightseeker.fetch.urlopen")
    def test_connection_errors_are_distinguishable_and_redacted(self, request):
        cases = [
            (URLError(ssl.SSLCertVerificationError(1, "test-secret")), "憑證驗證失敗"),
            (URLError(socket.gaierror(11001, "test-secret")), "DNS 解析失敗"),
            (URLError(TimeoutError("test-secret")), "逾時"),
            (ConnectionResetError(10054, "test-secret"), "連線被重設"),
        ]
        for error, expected in cases:
            with self.subTest(expected=expected):
                request.side_effect = error
                text, insights = serpapi_price_insights(self.combo, self.route, Settings())
                self.assertIn(expected, text)
                self.assertNotIn("test-secret", text)
                self.assertEqual(insights, {})

    @patch.dict("os.environ", {"SERPAPI_API_KEY": "test-secret"})
    @patch("flightseeker.fetch.urlopen")
    def test_invalid_json(self, request):
        request.return_value = io.StringIO('<html>test-secret</html>')
        text, insights = serpapi_price_insights(self.combo, self.route, Settings())
        self.assertIn("不是有效的 JSON", text)
        self.assertNotIn("test-secret", text)
        self.assertEqual(insights, {})


if __name__ == "__main__":
    unittest.main()

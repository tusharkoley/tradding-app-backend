from datetime import date
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.urls import reverse

from .models import MarketSnapshot, Price, TechnicalIndicators
from .snapshots import publish_snapshots
from .tests import MarketDataTestCase


class SnapshotTests(MarketDataTestCase):
    def setUp(self):
        super().setUp()
        for ticker, industry, country in [
            ("AAA", "Info Technology", "United States"), ("BBB", "Finance", "India"),
        ]:
            self._create_company(ticker, industry, country)
            self._create_price(ticker, date(2024, 1, 1), 100)
            self._create_price(ticker, date(2024, 4, 1), 120)
            TechnicalIndicators.objects.create(ticker=ticker, date=date(2024, 4, 1), rs_industry=95)
        self.home = reverse("snapshot-home")
        self.ranking = reverse("snapshot-ranking")

    def test_initial_publication_and_filter_parity(self):
        self.assertEqual(self.client.get(self.home).status_code, 404)
        call_command("publish_market_snapshots", skip_checks=True)
        self.assertEqual(MarketSnapshot.objects.count(), 16)
        with self.assertNumQueries(1):
            home = self.client.get(self.home).json()
        self.assertEqual(home["as_of_date"], "2024-04-01")
        self.assertEqual(home["stocks"][0]["latest_close"], 120)
        self.assertEqual(home["stocks"][0]["rs_industry"], 95)
        self.assertNotIn("description", home["stocks"][0])
        for months in [1, 3, 6, 9, 12]:
            for country in ["", "India", "United States"]:
                params = {"months": months, "country": country}
                live = self.client.get(reverse("industries-performance"), params).json()
                with self.assertNumQueries(1):
                    self.assertEqual(self.client.get(self.ranking, params).json(), live)
        self.assertEqual(self.client.get(self.ranking, {"months": 7}).status_code, 400)

    def test_conditional_requests_and_new_publication(self):
        publish_snapshots()
        for url in [self.home, self.ranking]:
            etag = self.client.get(url)["ETag"]
            result = self.client.get(url, HTTP_IF_NONE_MATCH=etag)
            self.assertEqual(result.status_code, 304)
            self.assertEqual(result.content, b"")
        Price.objects.filter(ticker="AAA", date=date(2024, 4, 1)).update(close=130)
        self.assertEqual(self.client.get(self.ranking, HTTP_IF_NONE_MATCH=etag).status_code, 304)
        publish_snapshots()
        result = self.client.get(self.ranking, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["top_industry"]["avg_return_pct"], 30)

    def test_transaction_rolls_back_after_writes(self):
        publish_snapshots()
        original = list(MarketSnapshot.objects.order_by("key").values())
        self._create_price("AAA", date(2024, 4, 2), 155)
        with patch("django.db.models.query.QuerySet.delete", side_effect=RuntimeError("failed")):
            with self.assertRaises(RuntimeError):
                publish_snapshots()
        self.assertEqual(list(MarketSnapshot.objects.order_by("key").values()), original)

    def test_empty_default_cannot_replace_previous_data(self):
        publish_snapshots()
        previous = self.client.get(self.home).content
        Price.objects.filter(date=date(2024, 1, 1)).update(close=0)
        with self.assertRaises(CommandError):
            publish_snapshots()
        self.assertEqual(self.client.get(self.home).content, previous)

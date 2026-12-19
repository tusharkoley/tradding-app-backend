"""Build public market responses offline and replace the whole set atomically."""
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256
import json

from django.core.management import CommandError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Max, OuterRef, Subquery
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.utils.cache import get_conditional_response
from django.views.decorators.http import require_safe

from .models import Company, MarketSnapshot, Price, TechnicalIndicators
from .rankings import ALLOWED_MONTHS, price_pairs, ranking_payload


def ranking_key(months, country):
    return f"ranking:{months}:{country}"


def build_home(companies):
    prices = Price.objects.filter(ticker=OuterRef("ticker")).order_by("-date")
    indicators = TechnicalIndicators.objects.filter(ticker=OuterRef("ticker")).order_by("-date")
    return list(companies.values(
        "id", "ticker", "company_name", "industry", "industry_subgroup", "country",
        latest_close=Subquery(prices.values("close")[:1]),
        latest_price_date=Subquery(prices.values("date")[:1]),
        rs_industry=Subquery(indicators.values("rs_industry")[:1]),
    ))


@transaction.atomic
def publish_snapshots():
    # Serialize publishers without locking readers of the last successful version.
    previous = MarketSnapshot.objects.select_for_update().filter(pk="home").first()
    latest = Price.objects.aggregate(latest=Max("date"))["latest"]
    if not latest or (previous and latest < previous.as_of_date):
        raise CommandError("Missing or older market prices. Keeping existing snapshots.")

    companies = Company.objects.order_by("id")
    rows = build_home(companies)
    if not any(row["latest_price_date"] == latest for row in rows):
        raise CommandError("No companies have current prices.")
    if not any(row["rs_industry"] is not None for row in rows):
        raise CommandError("No RS scores available. Run compute_technicals first.")

    countries = sorted({row["country"] for row in rows if row["country"]})
    snapshots = []

    def add(key, payload):
        body = json.dumps(payload, cls=DjangoJSONEncoder, separators=(",", ":"), allow_nan=False)
        snapshots.append(MarketSnapshot(
            key=key, as_of_date=latest, body=body,
            etag='"' + sha256(body.encode()).hexdigest() + '"',
        ))

    add("home", {"as_of_date": latest, "stocks": rows})
    eligible = companies.exclude(industry__isnull=True).exclude(industry="")
    for months in ALLOWED_MONTHS:
        lookback = latest - timedelta(days=30 * months)
        pairs = list(price_pairs(eligible, lookback))
        grouped = defaultdict(list)
        for pair in pairs:
            grouped[pair["country"]].append(pair)
        for country in ["", *countries]:
            payload = ranking_payload(
                grouped[country] if country else pairs, months, country, latest, lookback, countries,
            )
            if months == 3 and not country and not payload["rankings"]:
                raise CommandError("Default ranking is empty. Keeping existing snapshots.")
            add(ranking_key(months, country), payload)

    published_at = timezone.now()
    for snapshot in snapshots:
        snapshot.published_at = published_at
    MarketSnapshot.objects.bulk_create(
        snapshots, update_conflicts=True, unique_fields=["key"],
        update_fields=["body", "etag", "as_of_date", "published_at"],
    )
    MarketSnapshot.objects.exclude(key__in=[s.key for s in snapshots]).delete()
    return len(snapshots)


@require_safe
def home_snapshot(request):
    return serve_snapshot(request, "home")


@require_safe
def ranking_snapshot(request):
    months = request.GET.get("months", "3")
    if months not in {str(value) for value in ALLOWED_MONTHS}:
        return JsonResponse({"detail": "Invalid ranking period."}, status=400)
    country = request.GET.get("country", "").strip()
    return serve_snapshot(request, ranking_key(months, country))


def serve_snapshot(request, key):
    try:
        snapshot = MarketSnapshot.objects.get(pk=key)
    except MarketSnapshot.DoesNotExist:
        return JsonResponse({"detail": "Snapshot unavailable."}, status=404)
    response = HttpResponse(snapshot.body, content_type="application/json")
    response["ETag"] = snapshot.etag
    response["Cache-Control"] = "private, no-cache"
    response["X-Market-Published-At"] = snapshot.published_at.isoformat()
    return get_conditional_response(request, etag=snapshot.etag, response=response)

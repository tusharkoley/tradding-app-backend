from django.db.models import OuterRef, Subquery

from .models import Price

ALLOWED_MONTHS = (1, 3, 6, 9, 12)
INDUSTRY_NORMALIZATION_MAP = {
    'information technogoy': 'Information Technology',
    'information technology': 'Information Technology',
    'info technology': 'Information Technology',
}


def _normalize_industry(industry_name):
    if not industry_name:
        return industry_name

    clean = industry_name.strip()
    mapped = INDUSTRY_NORMALIZATION_MAP.get(clean.lower())
    return mapped if mapped else clean


def price_pairs(company_queryset, lookback_date):
    # Anchor the query on the small, already-filtered company table. The
    # (ticker, -date) price index makes both scalar subqueries index seeks,
    # avoiding two DISTINCT ON scans and the large ticker IN clauses that
    # used to dominate the cold response time on PostgreSQL.
    latest_close_subquery = Price.objects.filter(
        ticker=OuterRef('ticker'),
    ).order_by('-date').values('close')[:1]
    past_close_subquery = Price.objects.filter(
        ticker=OuterRef('ticker'),
        date__lte=lookback_date,
    ).order_by('-date').values('close')[:1]

    return company_queryset.annotate(
        latest_close=Subquery(latest_close_subquery),
        past_close=Subquery(past_close_subquery),
    ).values('country', 'industry', 'latest_close', 'past_close')


def ranking_payload(latest_with_past_prices, months, country, latest_date, lookback_date, available_countries):
    performance_by_industry = {}
    for item in latest_with_past_prices:
        industry = _normalize_industry(item.get('industry'))
        latest_close = item.get('latest_close')
        past_close = item.get('past_close')

        if not industry or latest_close is None or past_close in (None, 0):
            continue

        return_pct = ((latest_close - past_close) / past_close) * 100

        if industry not in performance_by_industry:
            performance_by_industry[industry] = {
                'industry': industry,
                'avg_return_pct': 0.0,
                'company_count': 0,
                '_sum_return_pct': 0.0,
            }

        performance_by_industry[industry]['company_count'] += 1
        performance_by_industry[industry]['_sum_return_pct'] += return_pct

    rankings = []
    for row in performance_by_industry.values():
        count = row['company_count']
        if count == 0:
            continue
        avg_return = row['_sum_return_pct'] / count
        rankings.append(
            {
                'industry': row['industry'],
                'avg_return_pct': round(avg_return, 2),
                'company_count': count,
            }
        )

    rankings.sort(key=lambda x: x['avg_return_pct'], reverse=True)

    for index, row in enumerate(rankings, start=1):
        row['rank'] = index

    top_industry = rankings[0] if rankings else None

    return {
        'months': months,
        'country': country or 'All',
        'as_of_date': latest_date,
        'lookback_date': lookback_date,
        'top_industry': top_industry,
        'rankings': rankings,
        'available_countries': available_countries,
    }

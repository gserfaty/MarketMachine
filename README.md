# MarketMachine

[![tests](https://github.com/gserfaty/MarketMachine/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/gserfaty/MarketMachine/actions/workflows/tests.yml)

A Streamlit web app that analyzes the US housing market with historical and current public
data and uses machine learning to forecast market direction, find appreciating areas, and rank
the most valuable markets.

**Forecasts are statistical estimates, not financial advice.**

## Data sources

All free, public, and require no API key:

- [Zillow Home Value Index (ZHVI)](https://www.zillow.com/research/data/) — metro and state, smoothed/seasonally adjusted, all-homes tier.
- Zillow for-sale inventory (metro, from 2018) — count of listings; used as year-over-year change.
- Zillow share of listings with a price cut (metro, from 2018).
- Zillow affordability files (metro, 20% down): total monthly payment, income needed, and share of median income; used as context on the Affordability page.
- Zillow Home Value Forecast (metro, 3 and 12 months) — shown next to ours for comparison only; not a model feature.
- [FRED `MORTGAGE30US`](https://fred.stlouisfed.org/series/MORTGAGE30US) — weekly 30-year fixed mortgage rate.
- [FRED `MSACSR`](https://fred.stlouisfed.org/series/MSACSR) — monthly months' supply of new houses; a forecast feature, lagged 1 month.
- [FRED `MORTGAGE15US`](https://fred.stlouisfed.org/series/MORTGAGE15US) — weekly 15-year fixed mortgage rate.
- [FRED `SOFR30DAYAVG`](https://fred.stlouisfed.org/series/SOFR30DAYAVG) — 30-day average SOFR (ARM index). ARM terms:
  [ARRC white paper](https://www.newyorkfed.org/medialibrary/Microsites/arrc/files/2019/ARRC-SOFR-indexed-ARM-Whitepaper.pdf),
  [Freddie Mac SOFR ARMs fact sheet](https://sf.freddiemac.com/docs/pdf/fact-sheet/sofr_arms_fact_sheet.pdf), Fannie Mae Selling Guide B2-1.4-02.
- Hardcoded reference tables (sources and as-of dates in `housing/finance.py` and the page): FHFA conforming limit,
  Tax Foundation property tax rates, NAIC/III 2022 insurance premiums, approximate Fannie Mae LLPA, HUD FHA MIP, VA funding fee.
- [FRED `CSUSHPINSA`](https://fred.stlouisfed.org/series/CSUSHPINSA) — Case-Shiller US National Home Price Index.

Sources evaluated and rejected are listed in `docs/RESEARCH.md`.

Data is downloaded at runtime and cached (`st.cache_data`, 24h TTL). If a source is unavailable,
the app shows a clear error/warning instead of crashing.

## Data quality

Every download is parsed and then validated against a Pandera contract in `housing/schemas.py`: required columns, value ranges (for example prices > 0, mortgage rates 0-25%), month-end unique dates, plus (live data only) a minimum region count and a freshness limit of 2-5 months. If any check fails the loader raises `DataValidationError` listing all problems, and the app shows the "Heads up" warning (or its degraded mode) instead of training on bad data. Check live data with:

```
env -u MARKETMACHINE_DATA_DIR .venv/bin/python -c "from housing import data; [data._parsed(k) for k in data.URLS]; print('ALL OK')"
```

## Experiment tracking

Optional, not needed by the app. Install `pip install -r requirements-dev.txt` (adds MLflow), then:

```
.venv/bin/python -m housing.track --promote   # train 3/12/24m on live data, log, register, move aliases
.venv/bin/python -m housing.track --report    # comparison table of all runs
```

The store is `mlruns.db` + `mlartifacts/` in the repo root; set `MLFLOW_TRACKING_URI` to override. For the full UI run
`pip install mlflow` and `mlflow ui --backend-store-uri sqlite:///mlruns.db`.

## REST API

A FastAPI service over the same code (a local or separate-host service; it is not deployed to Streamlit Cloud).

```
pip install -r requirements-api.txt
MARKETMACHINE_WARM=1 uvicorn api.main:app --port 8000   # WARM trains the 12m forecast at startup
```

Optional Redis (shared forecast cache across workers, per-IP rate limit). Without it the API behaves as before:

```
brew services start redis
REDIS_URL=redis://localhost:6379/0 RATE_LIMIT_PER_MIN=60 uvicorn api.main:app --workers 2
```

`REDIS_URL` unset or unreachable = in-process cache only, no rate limit (a warning is logged once). Forecasts are cached in Redis as JSON for 6 h; over `RATE_LIMIT_PER_MIN` (default 60, per client IP, fixed 1-minute window) returns 429 with `Retry-After`. `/v1/health` and `/v1/ready` are exempt.

Forecasts are precomputed monthly (GitHub Actions `precompute`, `python -m housing.precompute OUT_DIR`) and published to the `forecasts` branch; the app and API use them when they match the current data month and model code, and otherwise train on demand.

Interactive docs at `http://localhost:8000/docs`. The first forecast request takes 60-120 s on live data (computed on demand, then cached 24 h).
Metro paths take a Zillow RegionID or the URL-encoded name. Forecasts are statistical estimates, not financial advice.

```
curl localhost:8000/v1/health
curl 'localhost:8000/v1/metros?q=austin'
curl 'localhost:8000/v1/metros/Austin%2C%20TX/forecast?horizon=12'
curl 'localhost:8000/v1/affordability?income=120000&down_pct=20&limit=5'
curl -X POST localhost:8000/v1/financing/estimate -H 'content-type: application/json' \
  -d '{"price":450000,"down_pct":20,"state":"TX"}'
```

### Forecast ledger and drift monitoring (optional)

Set `DATABASE_URL` and the API records every metro's prediction each time it computes a forecast, then reports drift. Unset, the ledger is off and the API is unchanged; ledger write errors are logged and never fail a request.

```
brew services start postgresql@17 && createdb marketmachine
export DATABASE_URL=postgresql+psycopg://localhost/marketmachine
alembic upgrade head                      # creates the `forecasts` table
curl 'localhost:8000/v1/monitoring/drift?horizon=12'
```

The drift endpoint returns (1) realized error of matured ledger forecasts (as_of + horizon already in the ZHVI data): n, MAE and bias in pp next to the backtest MAE, and (2) the shift between the latest and previous recorded batch: PSI over 10 quantile bins and the mean shift in pp. It is 404 when the ledger is disabled; with no data the two sections are `null`. Recording needs a forecast to be computed first (an endpoint call or `MARKETMACHINE_WARM=1`).

### Observability

The API writes one JSON access-log line per request (`request_id`, `method`, `route` template, `status`, `duration_ms`; set `LOG_FORMAT=text` for plain logs) and honors/echoes `X-Request-ID`. Prometheus metrics are at `/metrics`: request counter and latency histogram, forecast compute time, cache hits/misses, data as-of date.

```
brew services start prometheus   # point it at ops/prometheus.yml, or run: prometheus --config.file=ops/prometheus.yml
brew services start grafana      # http://localhost:3000
```
In Grafana add a Prometheus data source at `http://localhost:9090`, then import `ops/grafana/marketmachine-dashboard.json`.

## Pages

Navigation is grouped Market / Metro / Money, and the chosen metro carries across pages (also in the `?metro=` URL parameter).

1. **Market overview** — one-sentence US headline with forecast, KPIs (typical value, 12-month change, mortgage rate, Case-Shiller), trend charts, and top markets (predicted gainers and laggards, best past performers, most valuable metros), plus a US map of the median 12-month forecast by state.
2. **Regional explorer** — filter/sort metros or states, bar chart of top movers, state map, per-region history.
3. **Market profile** — single-metro profile, comparison, and similar markets.
4. **ML forecast** — a metro's 12-month forecast with its 80% range, "Why this forecast" (the 3-4 factors pushing it up or down, e.g. mortgage rates or price momentum), how reliable the model has been, and all-metro predictions.
5. **Financing estimator** — monthly payment, 30/20/15/10-year fixed and 5/6, 10/6 SOFR ARM comparison, and equity projection.
6. **Affordability** — ranks metros by the monthly payment against your income (30% rule), with Zillow context and the 12-month forecast.
7. **Rent vs buy** — year-by-year net worth of buying vs renting with a break-even year; rent defaults to 0.5% of price (rule of thumb), editable.
8. **Market movers** (Market section) — recent US and Canada housing headlines from publisher and Google News RSS feeds (thumbnails, best sources preferred, duplicates merged), refreshed every 15 minutes, each with a short rule-based "possible market impact" note (automated, not financial advice).

## Project structure

```
app.py              entry point: navigation and sidebar
housing/
  data.py analysis.py model.py finance.py   data loading, features, ML, mortgage math
  ui.py             theme, shared widgets
api/                FastAPI service (uvicorn api.main:app)
  housing/shared.py cached loaders and cross-page helpers
  housing/pages/    one Streamlit page script per page (overview, findings (redirect to overview), explorer, profile, forecast, financing, affordability, rent_vs_buy, market_movers)
tests/              offline pytest suite
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for details.

## Local development

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
streamlit run app.py
```

Run tests (fully offline, uses fixtures in `tests/fixtures/`):

```bash
pytest
```

## Model & evaluation

A `HistGradientBoostingRegressor` predicts each metro's 12-month log return from point-in-time
price-momentum, volatility, and macro (mortgage rate, national months' supply of new houses) features.
Training rows are weighted by recency (weight halves every 3 years
of origin age), so the model adapts faster after regime changes.
Supply features (metro for-sale inventory YoY, share of listings with a price cut and its 12-month change)
start in 2018 and are left NaN where missing; they enter the backtest from 2020/2021 and do not change earlier
years. Zillow revises these values, so history is the current vintage (same caveat as ZHVI).

**Backtest protocol.** Rolling-origin, expanding window, one refit per test year (2010 onward,
metros only). Test = all monthly origins in that year. Train = only rows whose 12-month outcome
window ended no later than the first test origin (the no-leakage rule). Backtest fits use
quarterly origins (Jan/Apr/Jul/Oct) only, about 3.5x faster since consecutive 12-month targets
overlap ~92%. The served forecast is fit on all rows. Final-year (2025) is partial.

**Metrics** (simple returns; averages are equal-weight over years):
- MAE (pp): mean absolute miss. Lower is better.
- bias (pp): mean(pred - actual). Negative = too pessimistic; near 0 is best.
- direction accuracy: share of calls with the right sign. Higher is better; 50% is a coin flip.
- rank IC: per origin date, Spearman correlation across metros of prediction vs outcome, averaged.
  0 = random ordering, 1 = perfect; above ~0.3 is useful.
- top-decile lift (pp): mean outcome of the top 10% predicted metros minus the all-metro mean.
  Higher is better; 0 = no skill.
- coverage80 / width80 (blend only): share of actual outcomes inside the 80% range, and its mean width (pp).

**Forecast horizons.** The ML forecast page offers 3, 12 and 24 months (default 12). Longer horizons are cumulative
(24 months is the total change over two years, not a yearly rate). The leakage rule is that the training target window
ends before the first test origin; interval residuals use years <= Y - gap with gap = 1 + ceil(h/12). The 24-month 80% range
under-covers because outcomes span market-wide shocks. Backtest (mortgage on, FRED available):

| Horizon | Blend MAE (pp) | Bias (pp) | Rank IC | Coverage80 | Interval gap |
|---|---|---|---|---|---|
| 3 months | 0.87 | +0.01 | 0.67 | 0.82 | 2 yrs |
| 12 months | 3.29 | -0.38 | 0.49 | 0.83 | 2 yrs |
| 24 months | 8.39 | -1.41 | 0.42 | 0.79 | 3 yrs |

**Prediction intervals.** A forecast like "+3% (-1% to +6%)" means an 80% range: about 8 of 10 past forecasts
landed inside it. Since 2026-11-22 the range adds two parts from past blend backtest residuals: a market-wide
part (the median residual across metros at the same origin) and a metro part (the rest, scaled by the metro's 12-month
volatility, so volatile metros get wider ranges), combined in quadrature. For each year only earlier, already-resolved
years are used; there is no extra width multiplier. Backtest coverage is 0.82 / 0.83 / 0.79 at 3 / 12 / 24 months
(2020-2025 holdout 0.81 / 0.83 / 0.69, so 24 months still under-covers), with narrower ranges than before. It drops
sharply in market-wide shocks (2020, 2022). The range is not a guarantee. Details in `CHANGELOG.md`.

**Served forecast.** The page and Market overview serve `blend` = w × model + (1 - w) × naive momentum + c (simple returns).
The weight w is learned (currently 0.95 at 3m, 0.8 at 12m, 0.65 at 24m; `ForecastResult.blend_weight`), see "Learned blend weight" below.
c is a bias correction at 3m and 12m only (`ForecastResult.blend_intercept`): the median past miss, capped at 1 pp × h/12, fit out-of-sample per backtest year like w (currently +0.13 pp at 3m, +0.88 pp at 12m, 0 at 24m).
It cut the 12m bias from -1.10 to -0.38 pp (holdout -1.21 to -0.29) and 12m MAE from 3.33 to 3.29; at 24m it raised MAE, so it is off there. The 3m/12m-only choice was made with the 2020-2025 holdout in view, so the next year of outcomes is the real test (see "Capped bias correction" in `CHANGELOG.md`).
Backtest average MAE is about 3.29 pp for the blend at 12m; the page shows live model and momentum numbers. Remaining misses are largest at turning points (2012, 2020, 2023). `blend` is scored in the same backtest.

**Baselines and predictors.** `blend`, `model`, `naive_momentum` (predict the trailing 12-month return) and `zero` (no change;
rank IC and lift are n/a because it ranks nothing).

**Features tried and not kept.** Zillow sales count, payment-to-income share, implied income and the FHFA HPI-vs-ZHVI gap were backtested as extra features (2026-10-21). None beat the current features by a meaningful margin (best 12m blend MAE change: 0.003 pp), so the model was unchanged then. On 2026-10-22 national FRED candidates were added: months' supply (MSACSR) was kept (12m MAE 3.60 to 3.37); yield curve, unemployment, housing starts, permits, real mortgage rate and delinquency were not. Details in `CHANGELOG.md` and `docs/RESEARCH.md`.

**Tuning tried and not kept.** Absolute-error loss, target clipping, and 17 hyperparameter settings (learning rate, iterations, early stopping, leaves, leaf size, L2, feature subsampling, recency half-life) were tuned on 2010-2019 and checked on a 2020-2025 holdout (2026-11-02). None improved holdout 12m MAE by the 0.03 pp bar without worse bias or ranking, so the current settings stay. Runs are in MLflow experiment `marketmachine-tuning-2026-10-30`.

**Learned blend weight.** Since 2026-11-22 the served blend uses a learned weight w on the model instead of a fixed 0.5: the MAE-minimizing w on a 0 to 1 grid (step 0.05). In the backtest it is an expanding window: each test year's w is fit only on backtest rows whose outcomes were known before that year's first origin, with w = 0.5 when fewer than 2 years are resolved, so the reported metrics and intervals stay out-of-sample. The served w is fit on all backtest rows: 0.95 at 3m, 0.8 at 12m, 0.65 at 24m (per-year backtest weights at 24m ranged 0.2-0.85). 12m MAE fell from 3.42 to 3.33 (holdout 2020-2025: 4.20 to 3.92) and rank IC rose, but the bias got more pessimistic: 12m -0.79 to -1.10 pp (holdout -0.41 to -1.21). That broke the pre-set bar of |bias| no more than 0.3 pp worse (+0.31 full, +0.80 holdout); the owner chose to ship it for the lower MAE. A variant with an added intercept (median residual) fixed the 12m bias but raised 24m MAE (8.40 to 8.98) and 24m bias (-1.17 to +1.59), likely because the intercept learned in the 2010s overshoots later years, so it was not used. Full table in `CHANGELOG.md`.

**Versus Zillow.** The forecast page compares our 3- and 12-month forecasts with Zillow's own. On 2026-10-22 at 12 months, 771 of 894 metros had the same direction as Zillow's, and the median difference was -0.1 points (ours minus Zillow). This compares forecasts only, not accuracy.

**Accuracy versus Zillow.** `python -m housing.benchmark DIR` scores our backtest against Zillow's published metro forecasts, using monthly snapshots on the `snapshots` branch (23 recovered from the Wayback Machine, BaseDate 2022-07 to 2026-03). On 2026-11-22 (served learned blend), over ~890 metros:

| Horizon | Snapshots | Zillow MAE | Our MAE | Our rank IC (Zillow) | Snapshots we won |
|---|---|---|---|---|---|
| 3m | 23 | 1.00 | 0.90 | 0.67 (0.56) | 18/23 |
| 12m | 19 | 3.51 | 2.77 | 0.52 (0.18) | 15/19 |

Zillow's forecasts ran low (12m bias -1.5 pp vs our -0.3). Caveats: our side is the rolling backtest on today's revised ZHVI, while Zillow forecast from the data it had at the time, so this favors us somewhat; it is a backtest, not a live track record. Each year's model is trained once at the year's first origin, so later snapshots that year use a slightly stale model (conservative). The newest snapshot (2026-09) has no outcomes yet.

**Snapshots.** `.github/workflows/zillow-snapshot.yml` saves Zillow's forecast CSV monthly (cron `0 14 20 * *`) to the `snapshots` branch, at `https://raw.githubusercontent.com/gserfaty/MarketMachine/snapshots/zillow_forecast/<BaseDate>.csv`. To rerun the benchmark: `git fetch origin snapshots && git worktree add /tmp/snap origin/snapshots && python -m housing.benchmark /tmp/snap/zillow_forecast`.

Past backtest performance does not guarantee future results.

## Financing estimator

Base rates are the latest monthly Freddie Mac PMMS averages (30y and 15y); 20y is interpolated linearly in term and 10y
extrapolated. For conventional loans over 15 years, an approximate Fannie Mae LLPA (credit band x LTV) moves the rate by 0.25%
per point relative to the PMMS reference borrower (740-759, 80% LTV). FHA/VA use a rule-of-thumb discount. Mortgage insurance:
illustrative PMI that drops at 78% of price, FHA upfront and annual MIP per HUD ML 2023-05, VA funding fee (financed, no MI).
APR is the rate at which the present value of P&I plus MI equals the loan less lender fees.
ARMs (conventional only): 5/6 and 10/6 indexed to 30-day Average SOFR, 6-month resets, caps 2/1/5 (5/6) and 5/1/5 (10/6) per the
ARRC model terms, rate floored at the margin (default 2.75) and rounded to 0.125 (unverified). The initial rate is an approximation
(adjusted 30y fixed minus 0.50 / 0.25). Scenarios hold the index constant (flat, +2 pp, -1 pp, caps worst case).
Equity projection: year 1 is the ML blend's 80% range for the metro (historical trend if unavailable); years 2+ compound the
region's average log growth (mu) with an 80% range of Z80 x sd5 x sqrt(h/5), where sd5 is the spread of its historical 5-year
returns. Needs 120 months of history, else United States is used. Selling costs default to ~6%; values are nominal. Highly
uncertain, not advice.
Limits: an estimate, not a loan quote; insurance data is from 2022 and likely below current premiums; LLPA and PMI tables are
approximate; no county loan limits, points, HOA or flood insurance.

## Contributing

Pull requests welcome. `main` is protected: every change needs a PR approved by @gserfaty. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Deploy to Streamlit Community Cloud

1. Push this repo to `gserfaty/MarketMachine` on GitHub (`app.py` at the repo root).
2. Go to [share.streamlit.io](https://share.streamlit.io) → **New app**.
3. Select the `gserfaty/MarketMachine` repo, branch `main`, main file `app.py`, Python 3.11.
4. Deploy. No secrets or API keys are required.

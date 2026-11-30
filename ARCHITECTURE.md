# Architecture

## Module map
- `app.py` - entry point: page config, `st.navigation`, sidebar, metro selection.
- `housing/schemas.py` - Pandera contracts per source and `DataValidationError`.
- `housing/data.py` - downloads Zillow Research CSVs and FRED `fredgraph.csv` (mortgage, months' supply) plus Zillow's own forecast (`load_zillow_forecast`, comparison only); `MARKETMACHINE_DATA_DIR` points it at local files (offline).
- `api/` - FastAPI service: `main.py` (routes, TTL cache, error handlers), `models.py` (Pydantic). Imports neither streamlit nor mlflow (unless a registry exists).
- `housing/analysis.py` - growth, rankings and market-profile calculations.
- `housing/benchmark.py` - CLI (`python -m housing.benchmark DIR`) scoring the rolling backtest against Zillow forecast snapshots per BaseDate via `model.score_backtest`. Never imported by the app.
- `housing/track.py` - CLI (`python -m housing.track`) logging each horizon's run to a local MLflow sqlite store, registering `marketmachine-{h}m` with `champion`/`challenger` aliases; `load_champion(h)`/`champion_version(h)` serve the API; `load_inputs` aliases `data.load_forecast_inputs`. Never imported by the app.
- `housing/model.py` - feature builder (national macro features merged by date, lagged per release) and `HistGradientBoostingRegressor` forecast with backtest; 80% ranges from a market-wide + vol12-scaled metro residual split (`z_quantiles`, `interval_bounds`, `add_intervals`); learned blend weight (`fit_blend_weight`, per backtest year via `apply_blend_weights`, exposed as `ForecastResult.blend_weight`) and capped bias correction at 3m/12m (`fit_blend_intercept`, `ForecastResult.blend_intercept`).
  "Why this forecast": `forecast_drivers` (run once in `train_and_evaluate`) fills `ForecastResult.drivers` (region, factor, contribution, value, typical) and `drivers_baseline`. Features are grouped into plain factors (`DRIVER_GROUPS`); each group is swapped with a typical row (cross-metro median today; long-run median for national features like mortgage rates) and re-predicted, averaging the swap in both directions, one predict call per group over all metros. Contributions are in served-forecast units: w x model change, plus (1 - w) x the naive-trend change on momentum; the intercept sits in the baseline. One-at-a-time, so interactions are not split and baseline + sum only approximates `pred_12m` (SHAP is the upgrade path). Serialized with the rest of the result, so precomputed forecasts carry it.
- `housing/finance.py` - mortgage, ARM and equity-projection math (no Streamlit).
- `housing/news.py` - free RSS feeds (direct publisher housing feeds plus Google News US and Canada searches), housing-only relevance filter (US and Canada), source tier map (1-3), similarity dedupe that keeps the best tier then newest, thumbnails from media/enclosure/img in the feed or og:image from the article page (hotlinked, direct links only), and rule-based theme + direction impact notes (no Streamlit). `shared.cached_news` caches it for 15 minutes; the Market movers page re-runs its fragment every 15 minutes and shows each story as a bordered card.
- `housing/ui.py` - theme, CSS, sidebar, shared widgets, disclaimer text.
- `housing/shared.py` - cached loaders and helpers used by several pages.
- `housing/pages/` - one script per page: overview, findings (hidden redirect to overview), explorer, profile, forecast, financing, affordability, market_movers (Market section), rent_vs_buy (Money section; math in `finance.rent_vs_buy`). The state choropleth (`shared._state_map`) is shared by the explorer (history) and overview (forecast by state).
  Streamlit runs these files; they are not imported. Each ends with a call to its render function.

## Data flow
download (`data.py`: Zillow CSVs, FRED) -> parse -> validate (`schemas.validate` via `data._parsed`) -> features / analysis (`analysis.py`, `model.py` feature builder)
-> model (`cached_forecast` trains once per data as-of date) -> pages render tables and charts.
Candidate feature sources are evaluated offline with `model.rolling_backtest` before a loader is added (see `docs/RESEARCH.md` results).

Validation also runs live-only freshness and minimum-count checks (off when `MARKETMACHINE_DATA_DIR` is set). A failure raises `DataValidationError`, which `shared.py` turns into `None`, so the UI shows the "Heads up" warning or its degraded mode.

## Caching
All in `housing/shared.py`, so every page shares the same caches:
- `st.cache_data` (ttl 24h) for Zillow, FRED, supply and affordability (`cached_affordability`, `cached_zillow_forecast`) loaders, keyed by the data directory.
- `st.cache_resource` for the trained model, keyed by `as_of_key` (latest data date, supply flags and a hash of `housing/model.py`, so a deploy that changes model code retrains instead of serving a stale result) plus `horizon`. The API and Redis caches use the same key. 12m is shared by all pages; 3m/24m are trained only when picked on the forecast page.

- Precomputed forecasts: `housing/precompute.py` (`python -m housing.precompute OUT_DIR`, run monthly by `.github/workflows/precompute.yml`) publishes `<h>m.json` to the `forecasts` branch. `cached_forecast` and `api.main.forecast` fetch it (app: `st.cache_data` ttl 6h) and use it only if its `as_of_key` matches; else they train on demand. Serialization: `model.result_to_json` / `result_from_json`, also used by the Redis cache.

- On each run `app.py` first drops `housing.*` from `sys.modules` if any `housing/**/*.py` is newer than `housing.LOADED_NS` or the file count differs from `housing.N_FILES` (Streamlit Cloud hot-pulls code but keeps imported modules), so a redeploy never needs a reboot.

## Navigation
`app.py` registers `st.Page("housing/pages/<name>.py", ...)` entries and runs `st.navigation`. `findings` is registered with `visibility="hidden"` as an alias for old /findings links (6 visible items).
The selected metro lives in session state and the `?metro=` query parameter. `st.session_state["_nav"]`
holds the `st.Page` objects for `ui.nav_button`.

## Tracking and registry
Store: `mlruns.db` (sqlite) and `mlartifacts/` in the repo root (gitignored), or `MLFLOW_TRACKING_URI`. Each run logs params,
metrics, the backtest table and the fitted HGB model (registered as `marketmachine-{h}m`). With `--promote`, the new version
becomes `champion` if blend coverage80 is in 0.70-0.90 and blend MAE <= the horizon's champion MAE + 0.02 pp (or no champion
yet); otherwise it is `challenger`. mlflow lives in `requirements-api.txt`; the Streamlit app never imports it.

## API layer
```
clients (curl, future frontends) -> FastAPI api.main (/v1, TTL cache, errors) -> housing.{data,analysis,model,finance,track}
                                                                                  <- Streamlit app (shared.py st.cache)
```
Routes are thin wrappers over `housing.*`. Forecasts are computed on demand and cached in-process (24 h, per-key lock), so the
first forecast request takes 60-120 s on real data; `MARKETMACHINE_WARM=1` trains the 12m model in a background thread at
startup. If a registry (`MLFLOW_TRACKING_URI` or `mlruns.db`) has a `champion` whose features match, `train_and_evaluate`
reuses that model for the point forecast (the backtest still runs for the interval); otherwise it trains on demand.

Optional Redis (`api/cache.py`, `REDIS_URL`): forecast results are stored as JSON (6 h TTL, same key as the in-process cache, which
stays the first layer) so several uvicorn workers share them, and a middleware applies a fixed-window per-IP limit
(`RATE_LIMIT_PER_MIN`, INCR + EXPIRE; 429 in the uniform error schema with `Retry-After`; health/ready exempt). Any Redis error
fails open. Only the API imports redis.

Observability lives in `api/obs.py` (API only; Streamlit never imports it): an HTTP middleware emits JSON access logs and
Prometheus request metrics labelled by route template, `cached()` counts hits/misses per key kind, and `forecast()` times
training and sets the data as-of gauge. `/metrics` is scraped by `ops/prometheus.yml`; dashboard in `ops/grafana/`.

## Forecast ledger
`api/ledger.py` (SQLAlchemy 2; Postgres via `DATABASE_URL`, off when unset). `api.main.forecast()` calls `ledger.record` after computing a forecast; it writes all metros' predictions once per (as_of, horizon, model_version), swallowing and logging errors. `GET /v1/monitoring/drift` compares matured ledger predictions with realized ZHVI change and computes PSI between the last two batches. Schema is managed by Alembic (`migrations/`); the Streamlit app never imports sqlalchemy.

## Tests
`pytest` in `tests/`, fully offline: `tests/conftest.py` points `MARKETMACHINE_DATA_DIR` at
`tests/fixtures/` (built by `tests/make_fixtures.py`) and blocks sockets. `tests/test_app.py` uses
`AppTest` and `switch_page` to render each page file. `tests/test_track.py` runs one fixture training against a tmp sqlite MLflow store.
CI: `.github/workflows/tests.yml` runs `python -m pytest -q` on Python 3.13 for PRs to and pushes on `main`; its `pytest` job is a required status check.
`.github/workflows/zillow-snapshot.yml` is the monthly snapshot job and `precompute.yml` the monthly forecast job (neither is a test).

## Snapshots and future track record
- The `snapshots` branch holds `zillow_forecast/<BaseDate>.csv`, one file per month.
- 23 earlier snapshots (2022-07 to 2026-03) were recovered from the Wayback Machine and added to the branch.
- `housing/benchmark.py` joins each snapshot to the rolling backtest on (region, BaseDate) and scores Zillow, blend, model and naive momentum against realized ZHVI(b+h)/ZHVI(b) - 1. Caveat: our side uses revised ZHVI.
- Not yet in the app; a page can reuse `benchmark.head_to_head`.

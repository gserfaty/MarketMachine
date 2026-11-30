"""ML forecasting: feature engineering, rolling-origin backtest, model fit.

The served forecast (`pred_12m`, `national_pred`) is w * model + (1 - w) * naive momentum + c,
with w learned from the backtest (`fit_blend_weight`) and c a capped bias correction (`fit_blend_intercept`, 0 at 24m);
it holds the cumulative change over the trained `horizon` months (3, 12 or 24), despite the column name.
The model fit uses exponential recency weights with a 3-year half-life.

Supply features (inventory YoY, price-cut share) start in 2018 and may be NaN; HGB handles NaN natively.

Each served forecast carries an 80% interval from past blend backtest residuals, split into a market-wide part
(cross-metro median per origin) and a vol12-scaled metro part, combined in quadrature. No width multiplier (interval_k = 1).

No Streamlit import here.
"""
from __future__ import annotations

from dataclasses import dataclass

import dataclasses
import hashlib
import io
import json
import math

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

from housing.data import to_wide

FEATURE_COLS = [
    "r1", "r3", "r6", "r12", "r24", "r36",
    "vol12", "accel", "drawdown36", "rel_us", "us_r12",
    "log_size_rank", "mort", "mort_chg12",
    "inv_yoy", "pc", "pc_chg12",
    "msacsr", "msacsr_chg12",
]
MACRO_LAG_MONTHS = 1  # MSACSR is published ~4 weeks after month end
SUPPLY_COLS = ["inv_yoy", "pc", "pc_chg12"]

_US_REGION = "United States"


def _melt(df: pd.DataFrame, name: str) -> pd.DataFrame:
    m = df.reset_index().melt(id_vars="date", var_name="region", value_name=name)
    return m


def build_features(long_df: pd.DataFrame, mortgage: pd.Series | None = None, supply: pd.DataFrame | None = None,
                   months_supply: pd.Series | None = None) -> pd.DataFrame:
    """Panel of point-in-time features keyed (region, date).

    Every feature at date t is computed only from data available at or before t
    (no lookahead). Rows with NaN core return (r12) are dropped.
    National months' supply (FRED MSACSR, lagged 1 month) is NaN when the series is down.
    """
    wide = to_wide(long_df)
    logp = np.log(wide)

    returns = {k: logp - logp.shift(k) for k in (1, 3, 6, 12, 24, 36)}
    vol12 = returns[1].rolling(12).std()
    accel = returns[3] - returns[3].shift(3)
    drawdown36 = logp - logp.rolling(36, min_periods=1).max()

    if _US_REGION not in logp.columns:
        raise ValueError(f"Expected a '{_US_REGION}' region column in the panel.")
    rel_us = logp.sub(logp[_US_REGION], axis=0)
    us_r12 = returns[12][_US_REGION]

    parts = [_melt(returns[k], f"r{k}") for k in (1, 3, 6, 12, 24, 36)]
    parts.append(_melt(vol12, "vol12"))
    parts.append(_melt(accel, "accel"))
    parts.append(_melt(drawdown36, "drawdown36"))
    parts.append(_melt(rel_us, "rel_us"))

    feat = parts[0]
    for p in parts[1:]:
        feat = feat.merge(p, on=["date", "region"], how="outer")

    us_r12_df = us_r12.rename("us_r12").reset_index()
    feat = feat.merge(us_r12_df, on="date", how="left")

    size_rank = long_df[["region", "date", "size_rank"]].drop_duplicates(["region", "date"])
    feat = feat.merge(size_rank, on=["region", "date"], how="left")
    feat["log_size_rank"] = np.log1p(feat["size_rank"])
    feat = feat.drop(columns=["size_rank"])

    if supply is not None:
        inv = supply.pivot_table(index="date", columns="region", values="inventory")
        pc = supply.pivot_table(index="date", columns="region", values="price_cut")
        inv_yoy = np.log(inv / inv.shift(12)).replace([np.inf, -np.inf], np.nan)
        for df_, name in ((inv_yoy, "inv_yoy"), (pc, "pc"), (pc - pc.shift(12), "pc_chg12")):
            feat = feat.merge(_melt(df_, name), on=["region", "date"], how="left")
    else:
        for c in SUPPLY_COLS:
            feat[c] = np.nan

    if mortgage is not None:
        mort_df = mortgage.rename("mort").reset_index()
        mort_df = mort_df.rename(columns={mort_df.columns[0]: "date"})
        feat = feat.merge(mort_df, on="date", how="left")
        feat = feat.sort_values(["region", "date"])
        feat["mort_chg12"] = feat.groupby("region")["mort"].transform(lambda s: s - s.shift(12))
    else:
        feat["mort"] = np.nan
        feat["mort_chg12"] = np.nan

    if months_supply is not None:
        idx = pd.date_range(months_supply.index.min(), feat["date"].max(), freq="ME")
        ms = months_supply.reindex(idx).ffill().shift(MACRO_LAG_MONTHS)  # point-in-time; ffill covers a late release
        ms_df = pd.DataFrame({"date": idx, "msacsr": ms.to_numpy(), "msacsr_chg12": (ms - ms.shift(12)).to_numpy()})
        feat = feat.merge(ms_df, on="date", how="left")
    else:
        feat["msacsr"] = np.nan
        feat["msacsr_chg12"] = np.nan

    feat = feat.dropna(subset=["r12"])
    feat = feat.set_index(["region", "date"]).sort_index()
    return feat


def build_target(long_df: pd.DataFrame, horizon: int = 12) -> pd.Series:
    """y = log(P[t+horizon] / P[t]), keyed (region, date=t)."""
    wide = to_wide(long_df)
    logp = np.log(wide)
    y = logp.shift(-horizon) - logp
    m = y.reset_index().melt(id_vars="date", var_name="region", value_name="y")
    m = m.dropna(subset=["y"])
    return m.set_index(["region", "date"])["y"]


def split_for_year(
    df: pd.DataFrame, year: int, horizon: int = 12
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Expanding-window split: test = origins in `year`; train = rows whose target
    window ends no later than the first test origin (no leakage)."""
    test = df[df["date"].dt.year == year].copy()
    if test.empty:
        return df.iloc[0:0].copy(), test
    train = df[df["date"] + pd.DateOffset(months=horizon) <= test["date"].min()].copy()
    return train, test


@dataclass
class ForecastResult:
    metrics: pd.DataFrame
    backtest: pd.DataFrame
    predictions: pd.DataFrame  # pred_12m is the served blend (cumulative change over `horizon` months)
    national_pred: float
    as_of: pd.Timestamp
    feature_importance: pd.Series | None = None
    national_interval: tuple[float, float] = (float("nan"), float("nan"))
    interval_k: float = 1.0
    blend_weight: float = 0.5  # w on the model in the served blend
    blend_intercept: float = 0.0  # learned shift added to the served blend (0 at 24m)
    model: HistGradientBoostingRegressor | None = None
    drivers: pd.DataFrame | None = None  # region, factor, contribution, value, typical (see forecast_drivers)
    drivers_baseline: float = float("nan")  # served forecast for the typical row; + sum(contribution) ~ pred_12m


def _active_feature_cols(df: pd.DataFrame, cols: list[str] = FEATURE_COLS) -> list[str]:
    """`cols` (default FEATURE_COLS) present and not entirely NaN (e.g. macro features when mortgage=None)."""
    return [c for c in cols if c in df.columns and df[c].notna().any()]


HALF_LIFE_YEARS = 3.0


def recency_weights(dates: pd.Series, ref_date: pd.Timestamp, half_life: float = HALF_LIFE_YEARS) -> np.ndarray:
    return np.asarray(0.5 ** (((ref_date - dates).dt.days / 365.25) / half_life))


def _fit_model(train: pd.DataFrame, feature_cols: list[str], ref_date: pd.Timestamp) -> HistGradientBoostingRegressor:
    model = HistGradientBoostingRegressor(
        max_iter=300,
        learning_rate=0.05,
        max_leaf_nodes=31,
        min_samples_leaf=50,
        l2_regularization=1.0,
        random_state=0,
    )
    model.fit(train[feature_cols], train["y"], sample_weight=recency_weights(train["date"], ref_date))
    return model


# factor -> (features, feature shown in the label). Momentum also carries the naive-trend part of the blend.
DRIVER_GROUPS = {
    "Recent price momentum": (["r1", "r3", "r6", "r12", "accel"], "r12"),
    "Longer-run trend": (["r24", "r36", "drawdown36"], "r36"),
    "Price swings": (["vol12"], "vol12"),
    "Prices vs the US": (["rel_us"], "rel_us"),
    "Market size": (["log_size_rank"], "log_size_rank"),
    "US price trend": (["us_r12"], "us_r12"),
    "Mortgage rates": (["mort", "mort_chg12"], "mort_chg12"),
    "Homes for sale": (["inv_yoy"], "inv_yoy"),
    "Price cuts": (["pc", "pc_chg12"], "pc"),
    "New-home supply": (["msacsr", "msacsr_chg12"], "msacsr"),
}
NATIONAL_COLS = {"us_r12", "mort", "mort_chg12", "msacsr", "msacsr_chg12"}  # same for every metro on a date


def forecast_drivers(model_, latest: pd.DataFrame, history: pd.DataFrame, feature_cols: list[str],
                     w: float, c0: float, horizon: int) -> tuple[pd.DataFrame, float]:
    """Per-metro contribution of each DRIVER_GROUPS factor to the served forecast, plus the typical-row baseline.

    Typical row: cross-metro median of `latest` for metro features; for NATIONAL_COLS (equal across metros on a date)
    the median over `history`, i.e. normal rate/supply conditions. Contribution of a group = w * the mean of
    [model(actual) - model(actual, group set to typical)] and [model(typical, group set to actual) - model(typical)],
    in simple-return units; momentum adds (1 - w) * (naive - naive_typical). Baseline = served blend of the typical row (incl. c0).
    """
    # ponytail: one-at-a-time perturbation (averaged both ways), so interactions are not split and baseline + sum only
    # approximates the served number; upgrade path is SHAP (TreeExplainer) if exact additivity matters.
    X = latest[feature_cols]
    typ = X[[c for c in feature_cols if c not in NATIONAL_COLS]].median()
    typ = pd.concat([typ, history[[c for c in feature_cols if c in NATIONAL_COLS]].median()])[feature_cols]
    simple = lambda Z: np.exp(model_.predict(Z)) - 1.0
    naive = lambda r12: np.exp(np.asarray(r12, float) * horizon / 12) - 1.0
    actual = simple(X)
    typ_rows = pd.DataFrame([typ.to_numpy()] * len(X), index=X.index, columns=feature_cols)
    base_model = simple(typ_rows.iloc[:1])[0]
    baseline = float(blend(base_model, naive(typ["r12"]), w) + c0)
    out = []
    for factor, (cols, show_col) in DRIVER_GROUPS.items():
        cols = [c for c in cols if c in feature_cols]
        if not cols:
            continue
        Z, T = X.copy(), typ_rows.copy()
        Z[cols], T[cols] = typ_rows[cols], X[cols]
        contrib = w * ((actual - simple(Z)) + (simple(T) - base_model)) / 2
        if factor == "Recent price momentum":
            contrib = contrib + (1 - w) * (naive(X["r12"]) - naive(typ["r12"]))
        out.append(pd.DataFrame({"region": X.index, "factor": factor, "contribution": contrib,
                                 "value": X[show_col].to_numpy() if show_col in X else np.nan,
                                 "typical": typ.get(show_col, np.nan)}))
    return pd.concat(out, ignore_index=True), baseline


PREDICTORS = ["model", "blend", "naive_momentum", "zero"]
SERVED = "blend"
BLEND_GRID = np.round(np.arange(0, 1.0001, 0.05), 2)


def blend(model_simple, naive_simple, w=0.5):
    """Weighted average of two simple-return forecasts: w * model + (1 - w) * naive."""
    return w * model_simple + (1 - w) * naive_simple


def fit_blend_weight(rows: pd.DataFrame) -> float:
    """MAE-minimizing w in BLEND_GRID over backtest rows (model, naive_momentum, actual); 0.5 if < 2 years."""
    if rows["year"].nunique() < 2:
        return 0.5
    mae = [(blend(rows["model"], rows["naive_momentum"], w) - rows["actual"]).abs().mean() for w in BLEND_GRID]
    return float(BLEND_GRID[int(np.argmin(mae))])


INTERCEPT_CAP = 0.01  # |c| <= 1 pp per 12 months of horizon


def fit_blend_intercept(rows: pd.DataFrame, horizon: int) -> float:
    """Median residual (actual - blend), capped at INTERCEPT_CAP * h/12; 0 if h >= 24 (it overshot there) or < 2 years."""
    if horizon >= 24 or rows["year"].nunique() < 2:
        return 0.0
    cap = INTERCEPT_CAP * horizon / 12
    return float(np.clip((rows["actual"] - rows["blend"]).median(), -cap, cap))


METRICS = ["MAE", "bias", "direction_acc", "rank_ic", "top_decile_lift", "coverage80", "width80"]
INTERVAL_Q = (0.1, 0.9)
VOL_FLOOR = 0.001


def interval_scale(vol12) -> np.ndarray:
    return np.maximum(np.asarray(vol12, float), VOL_FLOOR)


def z_quantiles(preds: pd.DataFrame) -> tuple[float, float, float, float]:
    """INTERVAL_Q quantiles of vol12-scaled metro residuals (minus the cross-metro median at the same origin) and of that market-wide median."""
    r = preds["actual"] - preds[SERVED]
    e = r.groupby(preds["date"] if "date" in preds else preds["year"]).transform("median")
    zi = (r - e) / interval_scale(preds["vol12"])
    ok = zi.notna()
    ilo, ihi = zi[ok].quantile(list(INTERVAL_Q))
    clo, chi = e[ok].quantile(list(INTERVAL_Q))
    return float(ilo), float(ihi), float(clo), float(chi)


def interval_bounds(center, vol12, q) -> tuple[np.ndarray, np.ndarray]:
    """lo/hi: metro and market-wide parts combined in quadrature, q from z_quantiles."""
    ilo, ihi, clo, chi = q
    s = interval_scale(vol12)
    return center - np.hypot(ilo * s, clo), center + np.hypot(ihi * s, chi)


def add_intervals(preds: pd.DataFrame, horizon: int = 12) -> pd.DataFrame:
    """Add lo/hi; year Y uses only residuals from years <= Y-gap, gap = 1 + ceil(horizon/12) (later outcomes are not yet known)."""
    gap = 1 + math.ceil(horizon / 12)
    out = preds.copy()
    out["lo"] = np.nan
    out["hi"] = np.nan
    for year in out["year"].unique():
        hist = preds[preds["year"] <= year - gap]
        if hist.empty:
            continue
        m = out["year"] == year
        out.loc[m, "lo"], out.loc[m, "hi"] = interval_bounds(out.loc[m, SERVED], out.loc[m, "vol12"], z_quantiles(hist))
    return out


def rolling_backtest(
    combined: pd.DataFrame, feature_cols: list[str], horizon: int = 12, first_year: int = 2010
) -> pd.DataFrame:
    """Yearly expanding-window backtest on metros. Long frame of simple-return predictions."""
    df = combined[combined["region"] != _US_REGION]
    out = []
    for year in range(first_year, int(df["date"].dt.year.max()) + 1):
        train, test = split_for_year(df, year, horizon)
        if test.empty or train.empty:
            continue
        # ponytail: fit on quarterly origins only (1/3 of rows, ~3.5x faster); drop if CPU allows
        train = train[train["date"].dt.month.isin([1, 4, 7, 10])]
        cols = [c for c in feature_cols if train[c].notna().any()]
        m = _fit_model(train, cols, test["date"].min())
        model_col = np.exp(m.predict(test[cols])) - 1.0
        naive_col = np.exp(test["r12"].to_numpy() * horizon / 12) - 1.0
        out.append(pd.DataFrame({
            "region": test["region"].to_numpy(),
            "date": test["date"].to_numpy(),
            "year": year,
            "vol12": test["vol12"].to_numpy(),
            "actual": np.exp(test["y"].to_numpy()) - 1.0,
            "model": model_col,
            "blend": np.nan,
            "naive_momentum": naive_col,
            "zero": 0.0,
        }))
    if not out:
        raise ValueError("No test years with data for the backtest.")
    return apply_blend_weights(pd.concat(out, ignore_index=True), horizon)


def apply_blend_weights(bt: pd.DataFrame, horizon: int) -> pd.DataFrame:
    """Set `blend` (+ intercept); year Y's weight and intercept use only rows resolved before Y's first origin."""
    bt = bt.copy()
    resolved = bt["date"] + pd.DateOffset(months=horizon)
    past = {y: resolved <= bt.loc[bt["year"] == y, "date"].min() for y in bt["year"].unique()}
    for year, p in past.items():
        m = bt["year"] == year
        w = fit_blend_weight(bt[p])
        bt.loc[m, "blend"] = blend(bt.loc[m, "model"], bt.loc[m, "naive_momentum"], w)
    c = {year: fit_blend_intercept(bt[p], horizon) for year, p in past.items()}  # on the pre-intercept blend
    bt["blend"] += bt["year"].map(c)
    return bt


def _rank_ic(g: pd.DataFrame, col: str) -> float:
    if g[col].nunique() < 2:
        return float("nan")
    return float(g[col].rank().corr(g["actual"].rank()))


def _top_decile_lift(g: pd.DataFrame, col: str) -> float:
    if g[col].nunique() < 2:
        return float("nan")
    k = max(1, int(np.ceil(0.1 * len(g))))
    top = g[g[col].rank(method="first", ascending=False) <= k]
    return float(top["actual"].mean() - g["actual"].mean()) * 100.0


def score_backtest(preds: pd.DataFrame, predictors: list[str]) -> pd.DataFrame:
    """One row per (year, predictor): MAE, bias, direction_acc, rank_ic, top_decile_lift, n."""
    rows = []
    for year, y in preds.groupby("year"):
        for name in predictors:
            err = y[name] - y["actual"]
            cov = wid = float("nan")
            if name == SERVED and {"lo", "hi"} <= set(y.columns) and y["lo"].notna().any():
                v = y[y["lo"].notna()]
                cov = float(((v["lo"] <= v["actual"]) & (v["actual"] <= v["hi"])).mean())
                wid = float((v["hi"] - v["lo"]).mean()) * 100.0
            by_date = [g for _, g in y.groupby("date")]
            rows.append({
                "year": year,
                "predictor": name,
                "MAE": float(err.abs().mean()) * 100.0,
                "bias": float(err.mean()) * 100.0,
                "direction_acc": float((np.sign(y[name]) == np.sign(y["actual"])).mean()),
                "rank_ic": pd.Series([_rank_ic(g, name) for g in by_date]).mean(),
                "top_decile_lift": pd.Series([_top_decile_lift(g, name) for g in by_date]).mean(),
                "coverage80": cov,
                "width80": wid,
                "n": len(y),
            })
    return pd.DataFrame(rows)


def summarize_backtest(scores: pd.DataFrame) -> pd.DataFrame:
    """Equal-weight mean over years (NaN skipped) per predictor, plus year count."""
    g = scores.groupby("predictor")
    out = g[METRICS].mean()
    out["years"] = g["year"].nunique()
    return out.reindex([p for p in PREDICTORS if p in out.index])


# Cached forecasts (Streamlit, Redis) outlive a code deploy; keying on this file's hash drops results built by older model code.
CODE_VERSION = hashlib.sha256(open(__file__, "rb").read()).hexdigest()[:12]


def as_of_key(long_df: pd.DataFrame, supply, months_supply) -> str:
    return f"{long_df['date'].max()}|supply={supply is not None}|ms={months_supply is not None}|code={CODE_VERSION}"


def train_and_evaluate(
    long_df: pd.DataFrame, mortgage: pd.Series | None, supply: pd.DataFrame | None = None, horizon: int = 12,
    months_supply: pd.Series | None = None, feature_cols: list[str] | None = None, final_model=None,
) -> ForecastResult:
    feat = build_features(long_df, mortgage, supply, months_supply)
    target = build_target(long_df, horizon=horizon)
    combined = feat.join(target.rename("y"), how="inner").reset_index()

    feature_cols = _active_feature_cols(combined, feature_cols or FEATURE_COLS)
    raw = rolling_backtest(combined, feature_cols, horizon)
    w = fit_blend_weight(raw)
    c0 = fit_blend_intercept(raw.assign(blend=blend(raw["model"], raw["naive_momentum"], w)), horizon)
    raw = add_intervals(raw, horizon)
    backtest = score_backtest(raw, PREDICTORS)
    q = z_quantiles(raw)
    metrics = summarize_backtest(backtest)

    # Final fit on every row with a known target, then predict at the latest date.
    as_of = feat.index.get_level_values("date").max()
    reuse = final_model is not None and list(final_model.feature_names_in_) == feature_cols
    full_model = final_model if reuse else _fit_model(combined, feature_cols, as_of)

    latest_feat = feat.xs(as_of, level="date").dropna(
        subset=[c for c in feature_cols if c not in SUPPLY_COLS], how="any"
    )
    latest_pred_log = full_model.predict(latest_feat[feature_cols])
    latest_pred_simple = np.exp(latest_pred_log) - 1.0
    naive_latest = np.exp(latest_feat["r12"].to_numpy() * horizon / 12) - 1.0
    served = blend(latest_pred_simple, naive_latest, w) + c0

    lo, hi = interval_bounds(served, latest_feat["vol12"].to_numpy(), q)
    drivers, drivers_baseline = forecast_drivers(full_model, latest_feat, feat, feature_cols, w, c0, horizon)
    latest_snapshot = long_df[long_df["date"] == as_of][["region", "state", "value"]].drop_duplicates(
        "region"
    )
    predictions = pd.DataFrame(
        {"region": latest_feat.index, "pred_12m": served, "lo_12m": lo, "hi_12m": hi}
    ).merge(latest_snapshot, on="region", how="left")
    predictions = predictions[["region", "state", "value", "pred_12m", "lo_12m", "hi_12m"]].sort_values(
        "pred_12m", ascending=False
    ).reset_index(drop=True)

    us_row = predictions[predictions["region"] == _US_REGION]
    national_pred = float(us_row["pred_12m"].iloc[0]) if not us_row.empty else float("nan")

    national_interval = (
        (float(us_row["lo_12m"].iloc[0]), float(us_row["hi_12m"].iloc[0])) if not us_row.empty else (float("nan"),) * 2
    )

    return ForecastResult(
        metrics=metrics,
        backtest=backtest,
        predictions=predictions,
        national_pred=national_pred,
        as_of=as_of,
        feature_importance=None,
        national_interval=national_interval,
        blend_weight=w,
        blend_intercept=c0,
        model=full_model,
        drivers=drivers,
        drivers_baseline=drivers_baseline,
    )


def result_to_json(res: ForecastResult) -> str:
    """Every ForecastResult field except the fitted model, generic over dataclass fields."""
    enc = {"DataFrame": lambda v: v.to_json(orient="split"), "Series": lambda v: v.to_json(orient="split"),
           "Timestamp": lambda v: v.isoformat(), "tuple": list}
    out = {}
    for f in dataclasses.fields(res):
        v = getattr(res, f.name)
        if f.name != "model" and v is not None:
            out[f.name] = {"t": type(v).__name__, "v": enc.get(type(v).__name__, lambda x: x)(v)}
    return json.dumps(out)


def result_from_json(s: str) -> ForecastResult:
    dec = {"DataFrame": lambda v: pd.read_json(io.StringIO(v), orient="split", convert_dates=False),
           "Series": lambda v: pd.read_json(io.StringIO(v), orient="split", typ="series", convert_dates=False),
           "Timestamp": pd.Timestamp, "tuple": tuple}
    d = {k: dec.get(e["t"], lambda x: x)(e["v"]) for k, e in json.loads(s).items()}
    return ForecastResult(**d)

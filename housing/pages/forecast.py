"""ML forecast page."""
from __future__ import annotations

import math

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from housing import analysis, data, model, ui
from housing.ui import DOWN, GREY, INK, TEAL, UP, fmt_pct, show, signed
from housing.shared import _data_dir_key, cached_fred, cached_supply, cached_zillow_forecast, _safe_load_metro, metro_regions, _footer_disclaimer, _need, _mon, _try_forecast, _short, _table, _range_table, _forecast_failed


def signed_pp(v: float) -> str:
    return f"{v:+.1f}".replace("-", "−")


def render_forecast() -> None:
    st.header("ML forecast")
    st.caption("Where prices may be headed, and how far to trust it.")
    label = st.radio("Forecast horizon", ["3 months", "12 months", "24 months"], index=1, horizontal=True, key="forecast_horizon")
    h = int(label.split()[0])
    metro_df = _need(_safe_load_metro(), "forecast", ui.ZILLOW_DOWN + " The national forecast needs the same data.")
    supply = cached_supply(_data_dir_key())
    result = _try_forecast(metro_df, h)
    if result is None:
        _forecast_failed()
        _footer_disclaimer()
        st.stop()

    m = result.metrics
    mo, bl, nv, zr = m.loc["model"], m.loc["blend"], m.loc["naive_momentum"], m.loc["zero"]
    metro = st.session_state.get("metro")
    row = result.predictions[result.predictions["region"] == metro] if metro else result.predictions.iloc[0:0]
    if len(row):
        r = row.iloc[0]
        pred, lo, hi, region = r["pred_12m"], r["lo_12m"], r["hi_12m"], metro
        text = f"{_short(metro)} home values: forecast {fmt_pct(pred)} over the next {label} (80% range {signed(lo)} to {signed(hi)})."
    else:
        pred, (lo, hi), region = result.national_pred, result.national_interval, "United States"
        text = (f"US home values: forecast {fmt_pct(pred)} over the next {label} (80% range {signed(lo)} to {signed(hi)})."
                + ("" if metro else " Choose a metro for its forecast."))
    ui.headline(text, f"80% range: in past tests, the actual change landed inside it {bl['coverage80']:.0%} of the time.")
    if h == 24:
        st.caption("24-month forecasts are the total change over two years, not a yearly rate.")
    ui.disclaimer()
    zf = cached_zillow_forecast(_data_dir_key())
    cmp = analysis.compare_to_zillow(result.predictions, zf, h) if zf is not None else None
    if h == 24:
        st.caption("Zillow has no 24-month forecast to compare.")
    elif cmp is None:
        st.caption("Zillow's own forecast is unavailable right now, so there's no comparison.")
    else:
        zr_ = zf[zf["region"] == region]
        z = zr_[f"zf_{h}m"].iloc[0] if len(zr_) else float("nan")
        st.markdown(
            f"Zillow's forecast for {_short(region)}: {signed(z)} over the next {label}. "
            f"We vs Zillow: {cmp['same_dir']} of {cmp['n']} metros in the same direction; "
            f"median difference {signed_pp(cmp['median_diff_pp'])} points (ours minus Zillow's)."
        )
        st.caption(f"Zillow's forecast from {_mon(zf['base_date'].iloc[0])} data. This compares forecasts, not accuracy.")
    if len(row) and st.session_state.get("metro_src") == "overview":
        st.caption(f"Using {metro} (from Market overview).")
    if metro and not len(row):
        st.info(f"No forecast for {metro}: not enough price history. Showing the US forecast.")
    ui.metro_picker(metro_regions(), "forecast", placeholder="Choose a metro to see its forecast")
    if supply is None:
        st.warning("Heads up: Zillow listings data is unavailable, so the forecast skips inventory.")
    if cached_fred("MORTGAGE30US", _data_dir_key()) is None:
        st.warning("Heads up: mortgage rates are unavailable, so the forecast skips them and may be less accurate.")
    if bl["MAE"] > mo["MAE"]:
        st.warning("Heads up: in these tests the combined forecast was slightly less accurate than the model alone.")

    k1, k2, k3 = st.columns(3)
    ui.kpi(k1, "Typical miss (points)", f"{bl['MAE']:.1f}",
              help="Average miss of the combined forecast.")
    dacc = bl["direction_acc"] if pd.notna(bl["direction_acc"]) else mo["direction_acc"]
    ui.kpi(k2, "Direction calls right", f"{round(dacc * 10)} of 10",
              help="How often the forecast got up versus down right.")
    ui.kpi(k3, "Versus a no-change guess (points)", f"{bl['MAE']:.1f} vs {zr['MAE']:.1f}",
              help="Our typical miss versus assuming prices stay flat.")
    st.caption("Across all metros, past tests.")

    hist = metro_df[metro_df["region"] == region].sort_values("date").set_index("date")["value"]
    st.subheader(f"{_short(region)} price history and forecast" if region != "United States" else "US price history and forecast")
    ui.show(ui.history_band(hist, pred, lo, hi, name=_short(region), months=h))
    st.caption(f"Zillow, through {_mon(hist.index.max())}. Dashed line and shaded area: forecast and 80% range.")
    if metro and len(row) and result.drivers is not None:
        _why(result, metro)

    st.subheader("What goes into this forecast")
    mort = cached_fred("MORTGAGE30US", _data_dir_key())
    inv = float("nan")
    if supply is not None:
        s = supply[supply["region"] == region].sort_values("date").set_index("date")["inventory"].dropna()
        inv = s.iloc[-1] / s.iloc[-13] - 1 if len(s) > 12 else float("nan")
    w1, w2, w3 = st.columns(3)
    w1.metric("12-month price change", fmt_pct(hist.iloc[-1] / hist.iloc[-13] - 1 if len(hist) > 12 else float("nan")))
    w2.metric("Mortgage rate", f"{mort.dropna().iloc[-1]:.2f}%" if mort is not None and not mort.dropna().empty else "n/a")
    w3.metric("Homes for sale trend", fmt_pct(inv))

    if metro and len(row):
        c1, c2, _ = st.columns([1, 1, 1])
        with c1:
            ui.go_to("financing", f"Estimate financing in {_short(metro)}", primary=True)
        with c2:
            ui.go_to("profile", f"See {_short(metro)} profile")

    st.subheader("All metro forecasts")
    fig = go.Figure(go.Histogram(x=result.predictions["pred_12m"] * 100, nbinsx=30, marker_color=GREY))
    fig.add_vline(x=0, line_width=1, line_color=INK, annotation_text="0% (no change)", annotation_font=dict(size=12, color="#696160"))
    px_ = result.predictions["pred_12m"] * 100
    ui.signed_axis(fig, float(px_.min()), float(px_.max()), axis="x", title=f"Predicted {h}-month change")
    fig.update_yaxes(title="Metros")
    show(fig, 280)
    search = st.text_input("Search metros")
    preds = result.predictions.copy()
    if search:
        preds = preds[preds["region"].str.contains(search, case=False, na=False)]
    tbl, tcols = _range_table(preds), ["region", "state", "value", "pred"]
    if cmp is not None:
        tbl["zillow"] = tbl["region"].map(zf.set_index("region")[f"zf_{h}m"]).map(signed)
        tcols.append("zillow")
    _table(tbl, tcols, height=320)

    with st.expander("How we tested this"):
        _backtest_detail(result, h)

    with st.expander("How the forecast works"):
        st.write(
            f"A gradient-boosted tree model learns from past price momentum, volatility and economic data to predict each "
            f"metro's {h}-month change. We test it year by year since 2010: each year is predicted by a model that only saw "
            f"outcomes already known at the start of that year, then compared with a recent-trend guess and a no-change guess. "
            "The forecast you see averages the model with the trailing 12-month trend scaled to the horizon, and is scored the same way."
        )

    _footer_disclaimer()


def _up(v: float, more: str = "up", less: str = "down") -> str:
    return more if v >= 0 else less


# Factor -> plain sentence from the metro's raw feature value v (log returns, as in model.build_features) and typical t.
WHY = {
    "Recent price momentum": lambda v, t: f"Prices {_up(v)} {abs(math.expm1(v)):.0%} last year",
    "Longer-run trend": lambda v, t: f"Prices {_up(v)} {abs(math.expm1(v)):.0%} over 3 years",
    "Price swings": lambda v, t: f"Prices swing {_up(v - t, 'more', 'less')} than in a typical metro",
    "Prices vs the US": lambda v, t: f"Homes {abs(math.expm1(v)):.0%} {_up(v, 'pricier', 'cheaper')} than the US typical",
    "Market size": lambda v, t: f"Market size (#{math.expm1(v):.0f} in the US)",
    "US price trend": lambda v, t: f"US prices {_up(v)} {abs(math.expm1(v)):.0%} last year",
    "Mortgage rates": lambda v, t: f"Mortgage rates {_up(v)} {abs(v):.1f} pts over the year",
    "Homes for sale": lambda v, t: f"Homes for sale {_up(v)} {abs(math.expm1(v)):.0%} from a year ago",
    "Price cuts": lambda v, t: f"{v:.0%} of listings had a price cut (typical {t:.0%})",
    "New-home supply": lambda v, t: f"{v:.1f} months of new-home supply (typical {t:.1f})",
}


HIDDEN = {"Market size", "Prices vs the US"}  # real model inputs, but hard to read as a reason; they go into "Other factors"


def _why(result: model.ForecastResult, metro: str) -> None:
    a = result.drivers[result.drivers["region"] == metro].dropna(subset=["contribution"])
    ok = ~a["factor"].isin(HIDDEN) & (a["contribution"].abs() >= 0.0005)  # skip unintuitive and ~0.0-pt factors
    d = a[ok].loc[lambda x: x["contribution"].abs().sort_values(ascending=False).index].head(4)
    if d.empty:
        return
    st.subheader("Why this forecast")
    st.caption(f"A typical metro in normal conditions: {signed(result.drivers_baseline)}. What moves {_short(metro)} from there:")
    other = float(a["contribution"].sum() - d["contribution"].sum())
    r = pd.concat([pd.DataFrame({"factor": ["Other factors"], "contribution": [other]}), d.iloc[::-1]])  # first bar is drawn at the bottom
    pts = r["contribution"] * 100
    colors = [GREY] + [UP if v >= 0 else DOWN for v in pts.iloc[1:]]
    fig = go.Figure(go.Bar(x=pts, y=r["factor"], orientation="h", marker_color=colors,
                           text=[f"{signed_pp(v)} pts" for v in pts], textposition="outside", hoverinfo="skip"))
    fig.add_vline(x=0, line_width=1, line_color=GREY)
    lim = float(pts.abs().max()) * 1.5 or 1.0
    fig.update_xaxes(range=[-lim, lim], showticklabels=False, showline=False)
    fig.update_yaxes(showgrid=False)
    fig.update_layout(margin=dict(l=8, r=8, t=8, b=8))
    show(fig, 60 + 40 * len(r))
    st.markdown("\n".join(
        f"- {WHY[f](v, t) if f in WHY and pd.notna(v) else f}: {signed_pp(c * 100)} pts"
        for f, v, t, c in d[["factor", "value", "typical", "contribution"]].itertuples(index=False)))
    st.caption("Approximate: factors also interact, so these don't add up exactly. Not financial advice.")


def _backtest_detail(result: model.ForecastResult, h: int) -> None:
    m = result.metrics
    names = {"model": "ML model", "blend": "Combined forecast", "naive_momentum": "Recent trend", "zero": "No change"}
    disp = m.copy()
    disp["direction_acc"] *= 100
    disp["coverage80"] *= 100
    disp = disp.rename(index=names, columns={
        "MAE": "Typical miss (points)", "bias": "Bias (points)", "direction_acc": "Direction right (%)",
        "rank_ic": "Ranking skill", "top_decile_lift": "Top picks beat average (points)", "coverage80": "Range hit rate (%)",
        "width80": "Range width (points)", "years": "Years tested"})
    st.dataframe(disp.round(2), width="stretch")

    bt = result.backtest
    per_year = bt[bt["predictor"].isin(["model", "blend", "naive_momentum"])].pivot(
        index="year", columns="predictor", values=["MAE", "bias", "rank_ic", "top_decile_lift"]
    )
    per_year.columns = [f"{metric} · {names[pred]}" for metric, pred in per_year.columns]
    blend_iv = bt[bt["predictor"] == "blend"].set_index("year")
    per_year["coverage80 · blend"] = blend_iv["coverage80"]
    per_year["width80 · blend"] = blend_iv["width80"]
    per_year["n"] = bt[bt["predictor"] == "model"].set_index("year")["n"]
    st.dataframe(per_year.round(2), width="stretch")

    st.subheader("Ranking skill by year")
    fig = go.Figure()
    for p, color, dash in (("model", INK, "solid"), ("blend", TEAL, "solid"), ("naive_momentum", GREY, "dash")):
        d = bt[bt["predictor"] == p].sort_values("year")
        fig.add_scatter(x=d["year"], y=d["rank_ic"], name=names[p], line=dict(color=color, dash=dash, width=2.5 if p == "model" else 1.5))
    fig.add_hline(y=0, line_width=1, line_color=GREY)
    fig.update_yaxes(title="Ranking skill (rank IC)")
    fig.update_xaxes(dtick=1)
    show(fig, 280)

    mo, bl, nv, zr = m.loc["model"], m.loc["blend"], m.loc["naive_momentum"], m.loc["zero"]
    tone = "pessimistic" if mo["bias"] < 0 else "optimistic"
    st.markdown(
        f"- Typical miss: model {mo['MAE']:.2f} points vs combined forecast {bl['MAE']:.2f} vs recent trend {nv['MAE']:.2f} vs no-change {zr['MAE']:.2f}.\n"
        f"- The model leans {tone} by {abs(mo['bias']):.2f} points on average.\n"
        f"- Ranking skill (rank IC {mo['rank_ic']:.2f} model, {bl['rank_ic']:.2f} blend, {nv['rank_ic']:.2f} momentum): "
        "how well forecasts order metros from best to worst. 0 is random, 1 is perfect.\n"
        f"- Top picks (top 10%) beat the average metro by {mo['top_decile_lift']:.2f} points over {h} months "
        f"(recent trend: {nv['top_decile_lift']:.2f}).\n"
        f"- Direction right {mo['direction_acc'] * 100:.0f}% of the time."
    )
    st.info(
        f"Served forecast: **blend** = {result.blend_weight:.2f} x ML model + "
        f"{1 - result.blend_weight:.2f} x recent trend "
        f"{result.blend_intercept * 100:+.2f} pp bias correction (learned from past misses, off at 24 months). "
        f"Average miss: combined {bl['MAE']:.2f} pp vs model {mo['MAE']:.2f} pp vs trend {nv['MAE']:.2f} pp; "
        f"rank IC: combined {bl['rank_ic']:.2f} vs model {mo['rank_ic']:.2f} vs trend {nv['rank_ic']:.2f}. "
        "Combining two partly independent forecasts cuts the miss. "
        "The model weights recent history more (3-year half-life) and also uses for-sale inventory and price-cut "
        "share (Zillow, from 2018)."
    )
    st.caption(
        f"80% range: in tests from {2010 + 1 + math.ceil(h / 12)} on (ranges built only from earlier years) the actual {h}-month change "
        f"fell inside it {bl['coverage80']:.0%} of the time; average width {bl['width80']:.1f} pp. "
        "Misses cluster in market-wide shocks (2020, 2022), when the range is too narrow."
    )


render_forecast()

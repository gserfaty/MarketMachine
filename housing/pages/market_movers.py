"""Market movers page: recent economic and housing headlines with a short impact note."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from housing import news, ui
from housing.shared import _data_dir_key, _footer_disclaimer, cached_fred, cached_news


def _ago(ts: pd.Timestamp) -> str:
    mins = max(int((pd.Timestamp.now(tz="UTC") - ts).total_seconds() // 60), 0)
    return f"{mins}m ago" if mins < 60 else f"{mins // 60}h ago" if mins < 1440 else f"{mins // 1440}d ago"


@st.fragment(run_every="30m")
def _stories() -> None:
    try:
        stories, failed, fetched = cached_news()
    except Exception:
        ui.data_down("Heads up: we can't reach the news feeds right now.")
        return
    s30 = cached_fred("MORTGAGE30US", _data_dir_key())
    s30 = s30.dropna() if s30 is not None else None
    rate = float(s30.iloc[-1]) if s30 is not None and not s30.empty else None
    st.caption(f"Updated {fetched} ET · refreshes every 30 minutes")
    if failed:
        st.caption(f"{failed} of {len(news.FEEDS)} news sources did not load.")
    if not stories:
        st.info("No new housing or economy headlines in the last 3 days.")
    for s in stories:
        title = s.title.replace("[", "(").replace("]", ")").replace("$", "\\$")
        link = s.link.replace(" ", "%20").replace(")", "%29")
        st.markdown(f"**[{title}]({link})**  \n{s.source} · {_ago(pd.Timestamp(s.published))}")
        note = news.impact_note(s.title, rate)
        if note:
            st.caption(f"Possible market impact: {note}")


def render_market_movers() -> None:
    st.header("Market movers")
    st.caption("Recent economy and housing headlines. Impact notes are automated, rule-based summaries, not financial advice.")
    _stories()
    _footer_disclaimer()


render_market_movers()

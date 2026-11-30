"""Market movers page: recent North American housing headlines with a thumbnail and a short impact note."""
from __future__ import annotations

import html

import pandas as pd
import streamlit as st

from housing import news, ui
from housing.shared import _data_dir_key, _footer_disclaimer, cached_fred, cached_news


def _ago(ts: pd.Timestamp) -> str:
    mins = max(int((pd.Timestamp.now(tz="UTC") - ts).total_seconds() // 60), 0)
    return f"{mins}m ago" if mins < 60 else f"{mins // 60}h ago" if mins < 1440 else f"{mins // 1440}d ago"


def _url(u: str) -> str:
    """http(s) only, spaces encoded, HTML-escaped for use in an attribute; '' if not allowed."""
    if not u.lower().startswith(("http://", "https://")) or any(ord(c) < 32 or ord(c) == 127 for c in u):
        return ""  # control characters (e.g. a newline in a feed link) are rejected, not passed through
    return html.escape(u.replace(" ", "%20"), quote=True)


def _card(s: news.Story, rate: float | None) -> None:
    theme, _ = news.classify(s.title)
    canada = news.is_canadian(s.title, s.source)
    label = html.escape((theme or "Housing").capitalize())
    img = _url(s.image)
    pic = (f'<img class="mm-thumb" src="{img}" alt="" loading="lazy" referrerpolicy="no-referrer">' if img
           else f'<div class="mm-ph">{label}</div>')
    note = news.impact_note(s.title, rate, canada)
    note_html = f'<div class="mm-note">Possible market impact: {html.escape(note)}</div>' if note else ""
    with st.container(border=True):
        c1, c2 = st.columns([1, 3], vertical_alignment="center")
        c1.markdown(pic, unsafe_allow_html=True)
        c2.markdown(
            f'<a class="mm-hl" href="{_url(s.link)}" target="_blank" rel="noopener noreferrer">{html.escape(s.title)}</a>'
            f'<div class="mm-meta">{html.escape(s.source)} · {_ago(pd.Timestamp(s.published))}<span class="mm-chip">{label}</span></div>{note_html}',
            unsafe_allow_html=True)


@st.fragment(run_every="15m")
def _stories() -> None:
    try:
        stories, failed, fetched = cached_news()
    except Exception:
        ui.data_down("Heads up: we can't reach the news feeds right now.")
        return
    s30 = cached_fred("MORTGAGE30US", _data_dir_key())
    s30 = s30.dropna() if s30 is not None else None
    rate = float(s30.iloc[-1]) if s30 is not None and not s30.empty else None
    st.caption(f"Updated {fetched} ET · refreshes every 15 minutes")
    if failed:
        st.caption(f"{failed} of {len(news.FEEDS)} news sources did not load.")
    if not stories:
        st.info("No new US or Canada housing headlines in the last 3 days.")
    for s in stories:
        _card(s, rate)


def render_market_movers() -> None:
    st.header("Market movers")
    st.caption("Recent US and Canada housing headlines. Impact notes are automated, rule-based summaries, not financial advice.")
    _stories()
    _footer_disclaimer()


render_market_movers()

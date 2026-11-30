"""MarketMachine — US housing market analytics and ML forecast (Streamlit app)."""
import sys
from pathlib import Path

import streamlit as st


def _drop_stale_housing_modules() -> None:
    """After a redeploy, re-import housing.* if its source on disk is newer than the loaded modules.

    Streamlit Cloud pulls new code into the running process but keeps already-imported modules,
    so a page importing a new helper from housing.shared failed with ImportError until a reboot.
    """
    pkg = sys.modules.get("housing")
    if pkg is None:
        return
    files = list((Path(__file__).parent / "housing").rglob("*.py"))
    try:
        newest = max(p.stat().st_mtime_ns for p in files)
    except FileNotFoundError:  # a file vanished mid-pull; check again next run
        return
    # a package without LOADED_NS predates this check, so it is stale by definition
    if newest > getattr(pkg, "LOADED_NS", 0) or len(files) != getattr(pkg, "N_FILES", -1):
        # ponytail: a session importing at the same moment may see one ImportError; its next rerun recovers
        for name in [m for m in sys.modules if m == "housing" or m.startswith("housing.")]:
            del sys.modules[name]


_drop_stale_housing_modules()

from housing import shared, ui  # noqa: E402  (after the stale-module check)

st.set_page_config(page_title="MarketMachine — US Housing", layout="wide")

NAV = {
    "overview": st.Page("housing/pages/overview.py", title="Market overview", url_path="overview", default=True),
    "findings": st.Page("housing/pages/findings.py", title="Findings", url_path="findings", visibility="hidden"),
    "movers": st.Page("housing/pages/market_movers.py", title="Market movers", url_path="movers"),
    "explorer": st.Page("housing/pages/explorer.py", title="Regional explorer", url_path="explorer"),
    "profile": st.Page("housing/pages/profile.py", title="Market profile", url_path="profile"),
    "forecast": st.Page("housing/pages/forecast.py", title="ML forecast", url_path="forecast"),
    "financing": st.Page("housing/pages/financing.py", title="Financing estimator", url_path="financing"),
    "affordability": st.Page("housing/pages/affordability.py", title="Affordability", url_path="affordability"),
    "rent_vs_buy": st.Page("housing/pages/rent_vs_buy.py", title="Rent vs buy", url_path="rent-vs-buy"),
}


def main() -> None:
    ui.inject_css()
    st.session_state["_nav"] = NAV
    regions = shared.metro_regions()
    ui.sync_metro(regions)
    ui.sidebar(regions)
    pg = st.navigation({
        "Market": [NAV["overview"], NAV["movers"], NAV["findings"]],
        "Metro": [NAV["explorer"], NAV["profile"]],
        "Money": [NAV["forecast"], NAV["financing"], NAV["affordability"], NAV["rent_vs_buy"]],
    })
    pg.run()


if __name__ == "__main__":
    main()

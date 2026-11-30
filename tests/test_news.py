from datetime import datetime, timezone

from housing import news
from housing.news import _norm

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
RSS = """<rss><channel>
<item><title>Fed hikes interest rates by a quarter point - Reuters</title><link>https://x.test/a</link>
<pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate><source url="https://reuters.com">Reuters</source></item>
<item><title>Fed hikes interest rates by a quarter point - Reuters</title><link>https://x.test/a2</link>
<pubDate>Mon, 30 Nov 2026 09:00:00 GMT</pubDate><source url="https://reuters.com">Reuters</source></item>
<item><title>Celebrity chef opens new restaurant - Food Blog</title><link>https://x.test/b</link>
<pubDate>Mon, 30 Nov 2026 11:00:00 GMT</pubDate><source url="https://food.test">Food Blog</source></item>
<item><title>Mortgage rates fall for third week - AP</title><link>https://x.test/c</link>
<pubDate>Mon, 23 Nov 2026 11:00:00 GMT</pubDate><source url="https://ap.test">AP</source></item>
</channel></rss>"""


def test_pipeline():
    parsed = news.parse_rss(RSS)
    assert len(parsed) == 4 and parsed[0].title == "Fed hikes interest rates by a quarter point" and parsed[0].source == "Reuters"
    out = news.select(parsed, NOW)
    assert [s.link for s in out] == ["https://x.test/a"]  # dupe, irrelevant and stale items dropped


def test_classify_and_notes():
    assert news.classify("Fed hikes interest rates") == ("Fed and interest rates", "up")
    assert news.classify("Mortgage rates fall again") == ("mortgage rates", "down")
    assert "may" in news.impact_note("Fed hikes interest rates")
    assert "6.10%" in news.impact_note("Mortgage rates fall again", 6.1)
    assert news.impact_note("Celebrity chef opens new restaurant") is None


def test_foreign_and_mixed():
    assert not news.is_relevant("Australia records fall in house prices as buyers flee")
    assert not news.is_relevant("Kenya's inflation rises to 7.6% in November")
    assert news.is_relevant("Australia housing slump hits US homebuilder stocks")
    assert news.is_relevant("Fed holds rates as UK inflation rises")
    assert not news.is_relevant("U.K. residents hold advantage in the housing market")
    t = "Treasury yield lower even as the Fed gets ready to hike"
    assert news.classify(t) == ("Fed and interest rates", None)
    assert news.impact_note(t) == news.NOTES[("Fed and interest rates", None)]


def test_jobs_inversion_and_us_places():
    assert news.classify("Unemployment rate rises to 4.6%")[1] == "down"
    assert news.classify("Jobless claims fall to lowest in months")[1] == "up"
    assert news.classify("Employers add jobs as payrolls rise")[1] == "up"
    for t in ("New Mexico housing market cools", "New England home prices rise", "New Jersey home sales fall"):
        assert news.is_relevant(t), t
    assert not news.is_relevant("Bank of England holds rates as house prices rise")
    assert not news.is_relevant("Mexico housing market cools")


def test_blocked_sources_and_opinion():
    def story(title, source):
        return news.Story(title, "https://x.test/" + _norm(title)[:8], source, NOW)
    items = [story("Fed Rate Hike Odds Hit 95% as inflation stays high", "CoinGape"),
             story("Ron Paul: The Chained CPI Con - OpEd", "Eurasia Review"),
             story("Opinion: why mortgage rates matter", "Some Paper"),
             story("Mortgage rates edge higher this week", "AP")]
    assert [s.source for s in news.select(items, NOW)] == ["AP"]

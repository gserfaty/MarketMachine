from datetime import datetime, timedelta, timezone

from housing import news
from housing.news import _norm

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
RSS = """<rss><channel>
<item><title>Mortgage rates climb as Fed signals a hike - Reuters</title><link>https://x.test/a</link>
<pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate><source url="https://reuters.com">Reuters</source></item>
<item><title>Mortgage rates climb as Fed signals a hike - Reuters</title><link>https://x.test/a2</link>
<pubDate>Mon, 30 Nov 2026 09:00:00 GMT</pubDate><source url="https://reuters.com">Reuters</source></item>
<item><title>Celebrity chef opens new restaurant - Food Blog</title><link>https://x.test/b</link>
<pubDate>Mon, 30 Nov 2026 11:00:00 GMT</pubDate><source url="https://food.test">Food Blog</source></item>
<item><title>Mortgage rates fall for third week - AP</title><link>https://x.test/c</link>
<pubDate>Mon, 23 Nov 2026 11:00:00 GMT</pubDate><source url="https://ap.test">AP</source></item>
</channel></rss>"""


def test_pipeline():
    parsed = news.parse_rss(RSS)
    assert len(parsed) == 4 and parsed[0].title == "Mortgage rates climb as Fed signals a hike" and parsed[0].source == "Reuters"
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
    assert news.is_relevant("Fed holds rates as UK inflation rises, mortgage rates steady")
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


IMG_RSS = """<rss xmlns:media="http://search.yahoo.com/mrss/" xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item><title>Home prices rise in Toronto</title><link>https://a.test/1</link><pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate>
<media:content url="https://img.test/small.jpg" width="200" medium="image"/><media:content url="https://img.test/mid.jpg" width="800" type="image/jpeg"/>
<media:content url="https://img.test/huge.jpg" width="4000" type="image/jpeg"/></item>
<item><title>Mortgage rates fall</title><link>https://a.test/2</link><pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate>
<enclosure url="https://img.test/enc.png" type="image/png"/></item>
<item><title>Housing starts jump</title><link>https://a.test/3</link><pubDate>Mon, 30 Nov 2026 10:00:00 GMT">
<description>&lt;p&gt;&lt;img src="https://img.test/desc.jpg" /&gt; text&lt;/p&gt;</description></item>
<item><title>Rents rise</title><link>https://a.test/4</link><pubDate>Mon, 30 Nov 2026 10:00:00 GMT</pubDate>
<enclosure url="javascript:alert(1)" type="image/png"/><enclosure url="https://a.test/clip.mp3" type="audio/mpeg"/></item>
</channel></rss>""".replace('GMT">', "GMT</pubDate>")


def test_rss_images():
    assert [s.image for s in news.parse_rss(IMG_RSS)] == ["https://img.test/mid.jpg", "https://img.test/enc.png", "https://img.test/desc.jpg", ""]


def test_og_image_and_add_images(monkeypatch):
    page = """<html><head><meta content="/pics/a.jpg&amp;x=1" property="og:image"><meta name="twitter:image" content="https://t.test/b.jpg"></head></html>"""
    assert news.og_image(page, "https://site.test/story") == "https://site.test/pics/a.jpg&x=1"
    assert news.og_image('<meta property="og:image" content="javascript:x">', "https://site.test/") == ""
    assert news.og_image("<html></html>", "https://site.test/") == ""
    monkeypatch.setattr(news, "_fetch_page", lambda url: page if "ok" in url else (_ for _ in ()).throw(OSError("down")))
    items = [news.Story("t", "https://site.test/ok", "X", NOW), news.Story("t", "https://site.test/bad", "X", NOW),
             news.Story("t", "https://news.google.com/rss/articles/abc", "X", NOW), news.Story("t", "https://site.test/ok2", "X", NOW, "https://i.test/keep.jpg")]
    assert [s.image for s in news.add_images(items)] == ["https://site.test/pics/a.jpg&x=1", "", "", "https://i.test/keep.jpg"]


def test_dedupe_keeps_best_tier():
    low = news.Story("Mortgage rates jump to 7.2% as Treasury yields climb", "https://a.test/1", "Some Blog", NOW)
    high = news.Story("Mortgage rates jump to 7.2% as Treasury yields climb, Reuters says", "https://a.test/2", "Reuters", NOW - timedelta(hours=5))
    other = news.Story("Homebuilder sentiment falls in November", "https://a.test/3", "Some Blog", NOW)
    assert [news.tier(s.source) for s in (high, news.Story("t", "https://x.test", "CNBC", NOW), low)] == [1, 2, 3]
    kept = news.select([low, high, other], NOW)
    assert {s.link for s in kept} == {"https://a.test/2", "https://a.test/3"}


def test_tier3_only_fills_when_thin():
    topics = ["Austin condo supply", "Denver rent growth", "Boston zoning reform", "Phoenix homebuilder margins", "Miami insurance costs",
              "Seattle listings surge", "Atlanta foreclosure filings", "Chicago property taxes", "Dallas builder incentives", "Tampa mortgage delinquencies"]
    mk = lambda i, src: news.Story(f"{topics[i]} shift, housing report shows", f"https://x.test/{i}", src, NOW)
    t3 = [mk(i, "Local Paper") for i in range(3)]
    t2 = [mk(i, "CNBC") for i in range(3, 10)] + [news.Story("Hartford lumber tariffs housing outlook", "https://x.test/h", "CNBC", NOW)]
    assert any(s.source == "Local Paper" for s in news.select(t3 + t2[:3], NOW))  # thin: tier 3 included
    assert all(s.source == "CNBC" for s in news.select(t3 + t2, NOW))  # 8 tier-2 stories: tier 3 dropped


def test_housing_only_filter():
    assert news.is_relevant("Toronto home prices slip as Bank of Canada holds rates")
    assert news.is_relevant("Canada's housing starts jump in October, CMHC says")
    assert news.is_relevant("Fed signals rate hike, pushing mortgage rates higher")
    assert not news.is_relevant("Fed signals rate hike in December")
    assert not news.is_relevant("Jobs report: payrolls rise by 200,000")
    assert not news.is_relevant("Stocks slide as inflation worries return")
    assert not news.is_relevant("White House unveils tariffs")
    assert not news.is_relevant("Calgary gym rental fees draw complaints")
    assert not news.is_relevant("UK house prices fall")


def test_canada_notes():
    assert news.is_canadian("Toronto home prices fall", "") and news.is_canadian("Condo sales slump", "The Globe and Mail")
    n = news.impact_note("Mortgage rates fall again", 6.1, canada=True)
    assert "6.10" not in n and "Fed" not in news.impact_note("Bank of Canada holds interest rates", 6.1, canada=True)
    assert news.tier("The Globe and Mail") == 1 and news.tier("Redfin") == 2 and news.tier("Norada") == 3


def test_relevance_theme_cap_and_atom():
    assert news.relevance("HUD seeks key manufactured housing committee nominees") < 0 < news.relevance("Home prices fall as mortgage rates climb")
    mk = lambda i, t: news.Story(t, f"https://x.test/{i}", "CNBC", NOW)
    items = [mk(1, "Mortgage rates hold steady this week, lenders report"), mk(2, "Mortgage rates edge lower as bond yields ease"),
             mk(3, "Mortgage rates rebound after holiday lull stalls"), mk(4, "Home prices slip in Phoenix as inventory builds")]
    assert sum("Mortgage" in s.title for s in news.select(items, NOW)) == 2
    atom = """<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Existing home sales rise</title><link rel="alternate" href="https://c.test/p"/>
<published>2026-11-30T10:00:00-05:00</published><content type="html">&lt;img src="https://c.test/i.png"&gt;</content></entry></feed>"""
    s = news.parse_rss(atom, "Calculated Risk")[0]
    assert (s.title, s.link, s.image, s.source, s.published.hour) == ("Existing home sales rise", "https://c.test/p", "https://c.test/i.png", "Calculated Risk", 15)

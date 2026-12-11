from news_scraper.extraction.trafilatura_extractor import extract_article

# SYNTHETIC page for a smoke test. Replace with real saved publisher HTML (tests/fixtures/<source>/).
HTML = """<html><head><title>Council approves new bike lanes | T News</title>
<link rel="canonical" href="https://t.test/news/bike-lanes"></head><body>
<nav>Home | World | Sport</nav>
<article><h1>Council approves new bike lanes</h1>
<p>The city council voted on Tuesday evening to approve a network of protected bike lanes across the downtown core.</p>
<p>Supporters said the project would reduce traffic injuries and make short trips by bicycle far more attractive for residents.</p>
<p>Opponents argued that the plan removes too many parking spaces and could hurt small businesses along the main avenue.</p>
<p>Construction is expected to begin next spring, with the first phase covering roughly a dozen city blocks.</p>
</article><footer>Copyright T News</footer></body></html>"""


def test_extracts_title_body_canonical():
    result = extract_article(HTML, "https://t.test/news/bike-lanes?utm_source=x")
    assert result is not None
    assert "bike lanes" in result.title.lower()
    assert len(result.body) >= 300
    assert result.canonical_url == "https://t.test/news/bike-lanes"
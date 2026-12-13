"""Loopback-only fictional RSS publisher for exercising the scraper."""

import argparse
from datetime import datetime, timezone
from email.utils import format_datetime
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, SubElement, tostring


HOST = "127.0.0.1"
PORT = 8765
FEED_SIZE = 5
IMAGES = ("ferry.svg", "library.svg", "garden.svg", "workshop.svg", "transport-app.svg")
IMAGE_ROOT = Path(__file__).resolve().parents[1] / "src/news_scraper/web/assets/demo"
STORIES = (
    ("Coastal town trials electric ferries", (
        "In the fictional harbour of Alder Bay, a transport team is testing an electric commuter ferry on a short route. The imagined pilot examines charging arrangements, boarding accessibility and the effect of quieter engines on the waterfront.",
        "The demo scenario follows a small group of fictional passengers as they discuss departure times and connections with local buses. It illustrates how an article can report a transport experiment without making claims about an actual community.",
    )),
    ("Community library experiments with reading sessions", (
        "The imaginary Cedar Library is preparing a programme of reading sessions for residents who want to explore unfamiliar books. Volunteers in this fictional scenario help visitors find materials and organise discussions in a shared meeting room.",
        "The simulated programme considers accessible seating, flexible opening hours and a selection of books in different languages. Its purpose is to demonstrate a community news story, not to describe a real library or announce an event.",
    )),
    ("Research team explores water-saving gardens", (
        "At a fictional outdoor laboratory, researchers are comparing watering schedules for demonstration gardens. The invented project examines soil conditions and plant care while considering how different irrigation approaches might be evaluated.",
        "The sample article describes observations that could be recorded during an experiment, including weather notes and the condition of the garden beds. No scientific results or measurements are asserted because the entire research programme is fictional.",
    )),
    ("Local makers consider a shared workshop", (
        "An imaginary neighbourhood association is exploring a shared workspace where residents could learn about repairing household objects. In this synthetic story, workshop organisers discuss equipment storage, training and the design of communal workbenches.",
        "The fictional proposal also considers how visitors could book a session and obtain guidance before using tools. The article is intended to represent a local business and community story without identifying a real organisation or soliciting participation.",
    )),
    ("Student team designs a fictional transport app", (
        "A team of invented university students is developing a prototype that presents departure information for a simulated transport network. Their fictional design explores clear navigation, accessible typography and the presentation of service information on smaller screens.",
        "The example describes a software development process involving feedback on interface sketches and testing with synthetic data. It is a demonstration of technology reporting rather than an announcement of an available product or a claim about any actual students.",
    )),
)


# Each channel has its own stable article URLs and original fictional stories.
PUBLISHERS = {
    "demo-wire": ("Demo Wire", STORIES, IMAGES, ""),
    "tech-bulletin": ("Tech Bulletin", (
        ("Students prototype an accessible campus map", (
            "At a fictional college, a software club is designing a campus map that works with keyboard navigation and screen readers. The team compares different layouts on paper before building a prototype for a simulated campus.",
            "The imagined students discuss how to describe entrances, paths and landmarks clearly without collecting location data. Their exercise demonstrates accessibility testing and does not refer to an existing institution.",
        )),
        ("Makers test a repair guide for old electronics", (
            "An invented community laboratory is preparing a digital guide to basic electronics repair. The fictional volunteers organise troubleshooting notes and test the readability of instructions against sample devices.",
            "The scenario follows a design review focused on navigation, documentation and avoiding unnecessary replacement of equipment. It describes a fictional project rather than a commercial service or actual product test.",
        )),
    ), ("transport-app.svg", "workshop.svg"), "/tech-bulletin"),
    "green-journal": ("Green Journal", (
        ("Volunteers plan a fictional rooftop garden", (
            "In the imagined town of Willow Point, volunteers are sketching a rooftop garden with shaded seating and planting beds. The fictional group discusses how to arrange containers and make the space accessible for visitors.",
            "The story describes a proposal to observe soil moisture and seasonal changes over time. No measurements or environmental benefits are claimed because the location and project are entirely invented.",
        )),
        ("Coastal planners study a fictional low-noise ferry", (
            "A fictional island planning group is comparing options for a quieter harbour crossing. In the imagined scenario, the planners examine departure schedules, accessibility and ways to record noise near the water.",
            "The exercise is intended to show how environmental questions can be explored through a small pilot and careful observations. No real harbour, vessel or measured result is represented by this demonstration.",
        )),
    ), ("garden.svg", "ferry.svg"), "/green-journal"),
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def edition_hour(now: datetime) -> int:
    return int(now.timestamp()) // 3600


def story_for(hour: int, publisher: str = "demo-wire") -> tuple[str, datetime, tuple[str, ...]]:
    published = datetime.fromtimestamp(hour * 3600, timezone.utc)
    name, stories, _, _ = PUBLISHERS[publisher]
    title, paragraphs = stories[hour % len(stories)]
    edition = f"{published:%Y-%m-%d %H:%M} UTC"
    return f"Synthetic: {title} ({edition})", published, (
        f"This fictional {name} article belongs to the {edition} demonstration edition. It describes a simulated event and is not real reporting.",
        *paragraphs,
    )


def feed_xml(origin: str, now: datetime, publisher: str = "demo-wire") -> bytes:
    name, _, _, prefix = PUBLISHERS[publisher]
    origin += prefix
    rss = Element("rss", version="2.0")
    channel = SubElement(rss, "channel")
    SubElement(channel, "title").text = f"{name} — synthetic articles"
    SubElement(channel, "link").text = origin + "/"
    SubElement(channel, "description").text = "Fictional articles for scraper demonstrations."
    current = edition_hour(now)
    # Oldest first so the scraper's descending insertion IDs put new articles first.
    for hour in range(max(0, current - FEED_SIZE + 1), current + 1):
        title, published, _ = story_for(hour, publisher)
        url = f"{origin}/articles/{hour}"
        item = SubElement(channel, "item")
        SubElement(item, "title").text = title
        SubElement(item, "link").text = url
        SubElement(item, "guid", isPermaLink="true").text = url
        SubElement(item, "pubDate").text = format_datetime(published, usegmt=True)
    return tostring(rss, encoding="utf-8", xml_declaration=True)


def article_html(origin: str, hour: int, publisher: str = "demo-wire") -> bytes:
    name, _, images, prefix = PUBLISHERS[publisher]
    title, published, paragraphs = story_for(hour, publisher)
    url = f"{origin}{prefix}/articles/{hour}"
    body = "".join(f"<p>{escape(paragraph)}</p>" for paragraph in paragraphs)
    image = f"{origin}/images/demo/{images[hour % len(images)]}"
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
            f'<title>{escape(title)}</title><link rel="canonical" href="{escape(url)}">'
            f'<meta name="author" content="{escape(name)}"><meta property="og:image" content="{escape(image)}">'
            f'<meta property="article:published_time" content="{published.isoformat()}">'
            f'</head><body><main><article><h1>{escape(title)}</h1>{body}'
            f'</article></main></body></html>').encode("utf-8")


def create_server(port: int = PORT, clock=utcnow) -> HTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def send_content(self, content: bytes, content_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            origin = f"http://{HOST}:{self.server.server_port}"
            now = clock()
            publisher = "demo-wire"
            for slug, (_, _, _, prefix) in PUBLISHERS.items():
                if prefix and path.startswith(prefix + "/"):
                    publisher = slug
                    path = path.removeprefix(prefix)
                    break
            name = PUBLISHERS[publisher][0]
            if path == "/robots.txt":
                self.send_content(b"User-agent: *\nAllow: /\nCrawl-delay: 5\n", "text/plain")
            elif path == "/feed.xml":
                self.send_content(feed_xml(origin, now, publisher), "application/rss+xml; charset=utf-8")
            elif path == "/":
                self.send_content(
                    f'<html><body><h1>{escape(name)}</h1><p>Fictional articles, not real news.</p>'
                    '<a href="feed.xml">Synthetic RSS feed</a></body></html>'.encode("utf-8"),
                    "text/html; charset=utf-8",
                )
            elif path.startswith("/images/demo/"):
                name = path.removeprefix("/images/demo/")
                if name not in IMAGES:
                    self.send_error(404)
                    return
                self.send_content((IMAGE_ROOT / name).read_bytes(), "image/svg+xml")
            elif path.startswith("/articles/"):
                token = path.removeprefix("/articles/")
                if not (token.isascii() and token.isdecimal() and len(token) <= 8):
                    self.send_error(404)
                    return
                hour = int(token)
                if str(hour) != token or hour > edition_hour(now):
                    self.send_error(404)
                    return
                self.send_content(article_html(origin, hour, publisher), "text/html; charset=utf-8")
            else:
                self.send_error(404)

    return HTTPServer((HOST, port), Handler)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()
    with create_server(args.port) as server:
        print(f"Synthetic publisher: http://{HOST}:{server.server_port}/feed.xml", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

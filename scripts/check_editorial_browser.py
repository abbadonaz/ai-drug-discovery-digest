"""Exercise generated static pages at desktop and mobile widths, offline."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("docs", type=Path)
    parser.add_argument("screenshots", type=Path)
    args = parser.parse_args()
    docs = args.docs.resolve()
    out = args.screenshots.resolve()
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width, height in ((1440, 1000), (390, 844)):
            page = browser.new_page(viewport={"width": width, "height": height})
            page.route("http**/*", lambda route: route.abort())
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            for name, path in (("home", docs / "index.html"),
                               ("issue", next(iter(sorted((docs / "posts").glob("*.html"))))),
                               ("library", docs / "library.html"),
                               ("archive", docs / "archive.html")):
                page.goto(path.as_uri())
                assert page.locator("main").count() == 1
                assert page.locator("h1").count() == 1
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (name, width)
                page.screenshot(path=str(out / f"{name}-{width}.png"), full_page=True)
            page.goto((docs / "index.html").as_uri())
            page.locator(".editorial-lead h2 a").click()
            assert page.locator(".paper-card-featured:target").is_visible()
            citation = page.locator(".paper-card-featured:target details.evidence-detail").first
            citation.locator("summary").click()
            assert citation.evaluate("(el) => el.open")
            page.goto((docs / "library.html").as_uri())
            count = page.locator(".library-entry").count()
            assert count > 0
            page.locator("#library-query").fill("no-match-synthetic-preview-123")
            assert page.locator(".library-entry:visible").count() == 0
            page.locator("#library-query").fill("")
            assert page.locator(".library-entry:visible").count() == count
            page.locator("#library-topic").select_option(index=1)
            assert 0 < page.locator(".library-entry:visible").count() <= count
            page.locator("#library-topic").select_option(index=0)
            page.locator("#library-issue").select_option(index=1)
            assert page.locator(".library-entry:visible").count() == count
            assert not errors, errors
            page.close()
        browser.close()


if __name__ == "__main__":
    main()

from datetime import date, datetime
from html import escape
from web.editorial_style import SITE_CSS


GITHUB_PROFILE = "https://github.com/abbadonaz"
GITHUB_AVATAR = "https://github.com/abbadonaz.png"


def _format_publication_date(value=None):
    if value is None:
        return date.today().strftime("%B %d, %Y")

    if isinstance(value, datetime):
        return value.strftime("%B %d, %Y")

    if isinstance(value, date):
        return value.strftime("%B %d, %Y")

    return str(value)


def render_blog(content_html, publication_date=None, page_title=None, page_tagline=None, *, root_prefix='', library_enabled=False):
    title = page_title or "Molecular Intelligence"
    if root_prefix not in ("", "../"):
        raise ValueError("Unsupported navigation prefix")
    library_nav = f'<a href="{root_prefix}library.html">Research library</a>' if library_enabled else ""
    tagline = page_tagline or "Weekly literature intelligence for drug discovery, cheminformatics, and molecular AI"
    title, tagline = escape(title), escape(tagline)
    publication_label = escape(_format_publication_date(publication_date))

    return f"""
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{title}</title>
    <style>{SITE_CSS}</style>
</head>
<body>
    <a class="skip-link" href="#main-content">Skip to content</a>
    <div class="page-shell">
        <header class="hero">
            <div class="masthead"><a class="masthead-brand" href="{root_prefix}index.html">Molecular Intelligence</a><nav class="site-nav" aria-label="Site navigation"><a href="{root_prefix}index.html">Latest issue</a><a href="{root_prefix}archive.html">Archive</a>{library_nav}</nav></div>
            <div class="hero-inner">
                <div>
                    <div class="eyebrow">Scientific Literature Intelligence</div>
                    <h1>{title}</h1>
                    <p>{tagline}</p>
                    <div class="meta-strip">
                        <div class="meta-chip">Published {publication_label}</div>
                        <div class="meta-chip">Sources: arXiv, PubMed, ChemRxiv</div>
                        <div class="meta-chip">Evidence-aware summarization</div>
                    </div>
                </div>
                <aside class="profile-card">
                    <img src="{GITHUB_AVATAR}" alt="GitHub avatar for abbadonaz">
                    <strong>abbadonaz</strong>
                    <span>Maintainer of this automated digest for drug discovery and molecular AI.</span>
                    <a href="{GITHUB_PROFILE}">View GitHub Profile</a>
                </aside>
            </div>
        </header>

        <main class="content-frame" id="main-content">
            {content_html}
            <footer class="footer">
                <div>Curated pipeline for recent literature triage, evidence extraction, and scientific summarization.</div>
                <div>Built for GitHub Pages and local LLM workflows.</div>
            </footer>
        </main>
    </div>
</body>
</html>
"""

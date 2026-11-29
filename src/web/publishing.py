import os
from datetime import date, datetime, timezone
from collections import Counter
import json
from pathlib import Path
import uuid

from digest_core.atomic import atomic_write_text, publication_lock, replace_files
from digest_core.publication import content_hash, validate_artifact
from html import escape

from web.blog_template import render_blog
from web.digest import featured_anchors, generate_digest_html
from web.research_library import load_library, merge_library, render_library


class DigestPublisher:
    def __init__(self, paths):
        self.paths = paths

    def ensure_dirs(self):
        os.makedirs("data", exist_ok=True)
        os.makedirs(self.paths.posts_dir, exist_ok=True)

    def save_weekly_post(self, html):
        today = date.today().isoformat()
        filename = f"{self.paths.posts_dir}/{today}.html"

        atomic_write_text(filename, html)

        return filename

    def save_latest_post(self, html):
        atomic_write_text(self.paths.index, html)

    def build_navigation_index(self, summaries, latest_post_filename, *, library_enabled=False):
        featured = [paper for paper in summaries if not paper.get("brief", False)]
        brief = [paper for paper in summaries if paper.get("brief", False)]
        latest_post_name = os.path.basename(latest_post_filename)
        library_link = '<a href="library.html" class="btn-secondary">Research library</a>' if library_enabled else ''

        featured_links = ""
        lead = ""
        visible_featured = featured[:12]
        anchors = featured_anchors(paper["title"] for paper in visible_featured)
        for idx, (paper, anchor) in enumerate(zip(visible_featured, anchors, strict=True), start=1):
            cluster = paper.get("cluster_label") or paper.get("topic", "Other")
            if idx == 1:
                lead = f'<article class="editorial-lead"><p class="editorial-kicker">Lead research spotlight · {escape(cluster)}</p><h2><a href="posts/{escape(latest_post_name)}#{anchor}">{escape(paper["title"])}</a></h2><p class="editorial-meta">Highest-ranked featured paper in this issue, not an independent assessment of scientific quality.</p><a href="posts/{escape(latest_post_name)}#{anchor}">Read the analysis</a></article>'
            featured_links += f"""
            <div class="paper-card">
                <div class="paper-title">#{idx} {escape(paper["title"])}</div>
                <div class="section-subtitle">{escape(cluster)}</div>
                <a href="posts/{latest_post_name}#{anchor}">Open summary</a>
            </div>
            """

        brief_links = ""
        for paper in brief[:20]:
            brief_links += f"""
            <div class="paper-card">
                <div class="paper-title">{escape(paper["title"])}</div>
                <div class="section-subtitle">{escape(paper.get("cluster_label") or paper.get("topic", "Other"))}</div>
                <a href="{escape(paper["url"])}">Open source paper</a>
            </div>
            """

        return render_blog(
            f"""
            <div class="digest-stats">
                <div class="stat-card">
                    <span class="stat-value">{len(featured)}</span>
                    <span class="stat-label">Featured summaries</span>
                </div>
                <div class="stat-card">
                    <span class="stat-value">{len(brief)}</span>
                    <span class="stat-label">Additional references</span>
                </div>
            </div>

            <section class="must-read-container">
                <div class="editorial-kicker">Current issue</div>
                <article class="must-read-paper">
                    <h2 class="must-read-title">This week in computational discovery</h2>
                    <p class="section-subtitle">Explore the latest selected research, source-bound analysis and literature references.</p>
                    <div class="must-read-action">
                        <a href="posts/{latest_post_name}" class="btn-primary">Open latest digest</a>
                        <a href="archive.html" class="btn-secondary">Browse archive</a>
                        {library_link}
                    </div>
                </article>
            </section>

            {lead}
            <section class="featured-section">
                <h2 class="section-headline">Featured summaries</h2>
                <p class="section-subtitle">Direct links into the latest digest for the current featured papers.</p>
                <div class="editorial-list">
                    {featured_links or '<p>No featured summaries are available for this run.</p>'}
                </div>
            </section>

            <section class="optional-section">
                <h2 class="section-headline">Additional references</h2>
                <p class="section-subtitle">Relevant papers kept as lightweight references in the current run.</p>
                <div class="papers-grid">
                    {brief_links or '<p>No additional references were included in this run.</p>'}
                </div>
            </section>
            """,
            publication_date=date.today(),
            page_title="Molecular Intelligence",
            page_tagline="Perspectives in computational drug discovery, molecular design and scientific machine learning.",
            library_enabled=library_enabled,
        )

    def rebuild_archive(self):
        atomic_write_text(self.paths.archive, self.build_archive())

    def build_archive(self, new_post=None):
        posts = set(os.listdir(self.paths.posts_dir)) if os.path.isdir(self.paths.posts_dir) else set()
        if new_post:
            posts.add(Path(new_post).name)
        posts = sorted(posts, reverse=True)
        links = ""

        for post_name in posts:
            if not post_name.endswith(".html"):
                continue

            date_str = post_name.replace(".html", "")
            links += f"""
            <div class="paper-card">
                <div class="paper-title">
                    Weekly Digest - {date_str}
                </div>

                <a href="posts/{post_name}">Read digest -&gt;</a>
            </div>
            """

        page = render_blog(
            f"""
            <div class="section-title">
            Digest Archive
            </div>

            {links}
            """,
            page_title="Molecular Intelligence | Issue archive",
            page_tagline="An index of weekly digests focused on drug discovery, computational chemistry, and molecular machine learning.",
        )

        return page

    def publish(self, summaries, narrative, *, artifacts=None, metadata=None, run_id=None):
        with publication_lock(Path(self.paths.index).parent / ".publication.lock"):
            return self._publish(summaries, narrative, artifacts, metadata, run_id)

    def _publish(self, summaries, narrative, artifacts, metadata, run_id):
        from pipeline.deduplication import deduplicate_papers
        summaries = deduplicate_papers(sorted(summaries, key=lambda paper: bool(paper.get("brief"))))
        if not any(not paper.get("brief") for paper in summaries):
            raise ValueError("Publication requires featured summaries")
        if any(paper.get("generation_mode") == "unavailable" for paper in summaries if not paper.get("brief")):
            raise ValueError("Cannot publish failure placeholders as summaries")
        filename = f"{self.paths.posts_dir}/{date.today().isoformat()}.html"
        content_html = generate_digest_html(summaries, narrative)
        library_enabled = bool((metadata or {}).get('interest_profile_version'))
        page = render_blog(content_html, publication_date=date.today(), root_prefix="../", library_enabled=library_enabled)
        navigation = self.build_navigation_index(summaries, filename, library_enabled=True) if library_enabled else self.build_navigation_index(summaries, filename)
        archive = self.build_archive(filename)
        if f"posts/{Path(filename).name}" not in navigation or f"posts/{Path(filename).name}" not in archive:
            raise ValueError("Navigation does not reference the staged post")
        outputs = {Path(path): text for path, text in (artifacts or {}).items()}
        outputs[Path(self.paths.summaries)] = json.dumps(summaries, indent=2, ensure_ascii=False)
        outputs[Path(filename)] = page
        outputs[Path(self.paths.index)] = navigation
        outputs[Path(self.paths.archive)] = archive
        manifest_path = Path(self.paths.index).parent / "publication.json"
        if library_enabled:
            library_path = manifest_path.parent / "research_library.json"
            library_page = manifest_path.parent / "library.html"
            library = merge_library(load_library(library_path), summaries, Path(filename).stem)
            for target, content in ((library_path, json.dumps(library, indent=2, ensure_ascii=False)),
                                    (library_page, render_library(library))):
                if target.resolve() in {path.resolve() for path in outputs} or target.resolve() == manifest_path.resolve():
                    raise ValueError("Library output path conflicts with publication artifacts")
                outputs[target] = content
        required_paths = [filename, self.paths.index, self.paths.archive, self.paths.summaries, manifest_path]
        if len({Path(path).resolve() for path in required_paths}) != len(required_paths):
            raise ValueError("Publication paths must be distinct")
        roles = {Path(filename): "post", Path(self.paths.index): "index",
                 Path(self.paths.archive): "archive", Path(self.paths.summaries): "summaries"}
        manifest = {
            "status": "published", "run_id": run_id or uuid.uuid4().hex,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "metadata": metadata or {},
            "generation_modes": dict(Counter(paper.get("generation_mode", "unknown") for paper in summaries)),
            "artifacts": [
                {"path": os.path.relpath(path.resolve(), manifest_path.parent.resolve()),
                 "role": roles.get(path, "state"), "sha256": content_hash(text.encode("utf-8"))}
                for path, text in outputs.items()
            ],
        }
        # The marker is replaced last. Its hashes detect incomplete/mixed state.
        outputs[manifest_path] = json.dumps(manifest, indent=2, ensure_ascii=False)
        replace_files(outputs, validate_artifact)
        return filename

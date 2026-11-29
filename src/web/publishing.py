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
        issue_url = "posts/" + escape(latest_post_name, quote=True)
        anchors = featured_anchors(paper["title"] for paper in featured)
        lead = ""
        other = []
        for idx, (paper, anchor) in enumerate(zip(featured, anchors, strict=True), start=1):
            topic = escape(paper.get("topic") or "Other")
            title = escape(paper["title"])
            href = f"{issue_url}#{anchor}"
            if idx == 1:
                lead = (f'<article class="editorial-lead"><p class="editorial-kicker">Lead research spotlight</p>'
                        f'<p class="editorial-meta">{topic}</p><h2><a href="{href}">{title}</a></h2>'
                        f'<a class="editorial-link" href="{href}">Read the analysis</a></article>')
            else:
                other.append(f'<article class="spotlight-row"><span class="spotlight-number">{idx:02d}</span>'
                             f'<div><p class="editorial-meta">{topic}</p><h3><a href="{href}">{title}</a></h3>'
                             f'<a class="editorial-link" href="{href}">Open summary</a></div></article>')
        groups = {}
        for paper in brief:
            groups.setdefault(paper.get("topic") or "Other", []).append(paper)
        radar = []
        for topic, papers in sorted(groups.items()):
            links = "".join(f'<li><a href="{escape(p["url"], quote=True)}">{escape(p["title"])}</a></li>' for p in papers)
            radar.append(f'<section class="radar-group"><h3>{escape(topic)} <span>{len(papers)}</span></h3><ul>{links}</ul></section>')
        counts = Counter(p.get("topic") or "Other" for p in summaries)
        topic_rows = "".join(
            f'<li><span>{escape(topic)}</span><span class="coverage-track" aria-hidden="true"><span class="coverage-fill" style="width:{100*n/max(1,len(summaries)):.4f}%"></span></span><span>{n}</span></li>'
            for topic, n in sorted(counts.items(), key=lambda item: (-item[1], item[0])))
        coverage = ('<figure class="evidence-coverage issue-coverage"><figcaption>Research in this issue</figcaption>'
                    '<p>Counts of selected papers by recorded category, not literature-wide trends.</p><ul>' +
                    topic_rows + '</ul></figure>') if counts else ''
        return render_blog(
            f"""
            <section class="issue-strip" aria-label="Current issue">
                <div><p class="editorial-kicker">Current issue</p><p class="issue-count">{len(featured)} featured analyses · {len(brief)} references</p></div>
                <a href="{issue_url}" class="btn-primary">Open latest digest</a>
            </section>
            <div class="homepage-layout">
                <div class="spotlights">
                    {lead}
                    <section class="featured-section"><h2 class="section-headline">More research spotlights</h2>
                        {"".join(other) or '<p>No further featured summaries in this issue.</p>'}
                    </section>
                </div>
                <aside class="issue-sidebar">{coverage}<p class="editorial-meta">Selection priority is not an assessment of scientific quality.</p></aside>
            </div>
            <section class="literature-radar">
                <h2 class="section-headline">Literature radar</h2>
                <p class="section-subtitle">Additional references organized by scientific category.</p>
                <div class="radar-grid">{"".join(radar) or '<p>No additional references in this issue.</p>'}</div>
            </section>
            """,
            publication_date=date.today(),
            page_title="Molecular Intelligence",
            page_tagline="Methodological advances in computational molecular discovery.",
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

"""Build the static site: python -m mosaic.build [--samples | --preview]"""

import argparse
import json
import os
import re
import shutil
import sys
from datetime import date
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from mosaic.linkedin_profile import load_profile
from mosaic.posts import load_posts
from mosaic.quotes import load_quote
from mosaic.summary import load_summaries

ROOT = Path(__file__).resolve().parent.parent
PAGES = {"index.html": "home", "professional.html": "professional", "personal.html": "personal"}
MAX_POSTS = 200  # keeps the site well inside the free 250 MB limit


def points(text: str) -> list[str]:
    """Split a description into its bullet points, undoing the line wrapping of a PDF."""
    if not re.search(r"[•●▪◦]", text):
        return [line.strip() for line in text.splitlines() if line.strip()]
    return [part.strip() for part in re.split(r"[•●▪◦]", " ".join(text.split())) if part.strip()]


def headline_parts(headline: str) -> tuple[str, list[str]]:
    """Split "Role | A, B | C" into the role and a list of short tags."""
    parts = [part.strip() for part in headline.split("|") if part.strip()]
    tags = [tag.strip() for part in parts[1:] for tag in part.split(",") if tag.strip()]
    return (parts[0] if parts else ""), tags


def build(content_dir: Path, out_dir: Path) -> list[str]:
    """Write the site to out_dir and return problems found in the content."""
    posts, problems = load_posts(content_dir)
    posts = posts[:MAX_POSTS]
    profile, profile_problems = load_profile(content_dir)
    quote, quote_problems = load_quote(content_dir)
    summaries, summary_problems = load_summaries(content_dir)
    updated = date.fromisoformat(profile["updated"]) if profile else None
    site = json.loads((ROOT / "site.json").read_text(encoding="utf-8"))
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), autoescape=True)
    env.filters["points"] = points
    role, tags = headline_parts(profile["headline"]) if profile else ("", [])

    if out_dir.exists():
        shutil.rmtree(out_dir)
    shutil.copytree(ROOT / "static", out_dir)
    (out_dir / "media").mkdir()
    for post in posts:
        for image in post.images:
            shutil.copy2(content_dir / "media" / image.file, out_dir / "media")

    for filename, section in PAGES.items():
        shown = [post for post in posts if section in ("home", post.section)]
        html = env.get_template(filename).render(
            site=site, section=section, posts=shown, profile=profile, updated=updated, quote=quote,
            summary=summaries.get(section), role=role, tags=tags,
        )
        (out_dir / filename).write_text(html, encoding="utf-8")
    (out_dir / "updates").mkdir()
    for post in posts:
        html = env.get_template("update.html").render(site=site, section=post.section, post=post)
        (out_dir / "updates" / f"{post.id}.html").write_text(html, encoding="utf-8")
    html = env.get_template("404.html").render(site=site, section="")
    (out_dir / "404.html").write_text(html, encoding="utf-8")
    # Lets the Verifier tell which version is live. Azure DevOps sets this variable.
    (out_dir / "version.txt").write_text(os.environ.get("BUILD_SOURCEVERSION", "local"), encoding="utf-8")
    return problems + profile_problems + quote_problems + summary_problems


def main() -> None:
    parser = argparse.ArgumentParser()
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--samples", dest="source", action="store_const", const="samples", help="use made-up content")
    choice.add_argument("--preview", dest="source", action="store_const", const="preview", help="use the local preview")
    parser.set_defaults(source="content")
    args = parser.parse_args()
    problems = build(ROOT / args.source, ROOT / "dist")
    for problem in problems:
        print(f"skipped {problem}", file=sys.stderr)
    print(f"built {ROOT / 'dist'}")


if __name__ == "__main__":
    main()

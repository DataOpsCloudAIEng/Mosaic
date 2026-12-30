"""The story format, and loading stories from disk."""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

SOURCES = ("travel",)


class InvalidPost(ValueError):
    pass


@dataclass(frozen=True)
class Image:
    file: str
    alt: str = ""


@dataclass(frozen=True)
class Post:
    id: str
    source: str
    published_at: datetime
    title: str
    text: str
    summary: str = ""
    images: tuple[Image, ...] = ()


def parse_post(data: dict) -> Post:
    try:
        post = Post(
            id=data["id"],
            source=data["source"],
            published_at=datetime.fromisoformat(data["published_at"]),
            title=data["title"],
            text=data["text"],
            summary=data.get("summary", ""),
            images=tuple(Image(**image) for image in data.get("images", ())),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise InvalidPost(f"missing or malformed field: {error}") from error
    # The id becomes a file name.
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", post.id):
        raise InvalidPost("id may only use lowercase letters, digits and hyphens")
    if post.source not in SOURCES:
        raise InvalidPost(f"unknown source: {post.source!r}")
    if post.published_at.tzinfo is None:
        raise InvalidPost("published_at needs a timezone")
    if not post.title:
        raise InvalidPost("a story needs a title")
    for image in post.images:
        if not image.file or Path(image.file).name != image.file:
            raise InvalidPost("image must be a bare file name in the media folder")
    return post


def load_posts(content_dir: Path) -> tuple[list[Post], list[str]]:
    """Return valid posts, newest first, and a message for each bad file.

    One bad file must not take the whole site down, so it is reported and skipped.
    """
    posts, problems = [], []
    for path in sorted((content_dir / "posts").glob("*.json")):
        try:
            post = parse_post(json.loads(path.read_text(encoding="utf-8")))
            for image in post.images:
                if not (content_dir / "media" / image.file).is_file():
                    raise InvalidPost(f"image not found: {image.file}")
            posts.append(post)
        except (InvalidPost, json.JSONDecodeError) as error:
            problems.append(f"{path.name}: {error}")
    posts.sort(key=lambda post: post.published_at, reverse=True)
    return posts, problems

"""The few GitHub calls the agents need, limited to this repository."""

from collections.abc import Iterator

import requests
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

from mosaic.config import setting


class GitHub:
    def __init__(self, repo: str, token: str):
        self.base = f"https://api.github.com/repos/{repo}"
        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
        )
        # Only GET is retried, so nothing is ever posted twice.
        retry = Retry(total=3, backoff_factor=2, status_forcelist=(500, 502, 503, 504), allowed_methods=["GET"])
        self.session.mount("https://", HTTPAdapter(max_retries=retry))

    def call(self, method: str, path: str, **options):
        response = self.session.request(method, self.base + path, timeout=60, **options)
        response.raise_for_status()
        return response.json() if response.content else None

    def open_issues(self, label: str) -> Iterator[dict]:
        params = {"labels": label, "state": "open", "per_page": 100, "page": 1}
        while issues := self.call("GET", "/issues", params=params):
            yield from (issue for issue in issues if "pull_request" not in issue)
            params["page"] += 1

    def comment(self, number: int, text: str) -> None:
        self.call("POST", f"/issues/{number}/comments", json={"body": text})

    def close(self, number: int) -> None:
        self.call("PATCH", f"/issues/{number}", json={"state": "closed"})


def connect() -> GitHub | None:
    repo, token = setting("GITHUB_REPO"), setting("GITHUB_TOKEN")
    return GitHub(repo, token) if repo and token else None

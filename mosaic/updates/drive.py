"""Read your shared folder in Google Drive with a service account that sees only what you share."""

from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from google.auth.transport.requests import AuthorizedSession
from google.oauth2.service_account import Credentials
from requests.adapters import HTTPAdapter
from urllib3.util import Retry

API = "https://www.googleapis.com/drive/v3/files"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"
FOLDER = "application/vnd.google-apps.folder"
PROFILE_FILES = {"profile.csv", "positions.csv", "education.csv", "certifications.csv", "skills.csv"}
DOCUMENT = "application/vnd.google-apps.document"


def is_profile_pdf(name: str) -> bool:
    """LinkedIn's "Save to PDF" file is called Profile.pdf."""
    name = name.lower()
    return name.endswith(".pdf") and ("profile" in name or "linkedin" in name)


class Drive:
    def __init__(self, key_file: Path):
        credentials = Credentials.from_service_account_file(str(key_file), scopes=[SCOPE])
        self.session = AuthorizedSession(credentials)
        retry = Retry(total=4, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))
        self.session.mount("https://", HTTPAdapter(max_retries=retry))

    def children(self, folder_id: str) -> Iterator[dict]:
        params = {
            "q": f"'{folder_id}' in parents and trashed = false",
            "fields": "nextPageToken,files(id,name,mimeType,createdTime,modifiedTime)",
            "pageSize": 1000,
        }
        while True:
            response = self.session.get(API, params=params, timeout=60)
            response.raise_for_status()
            page = response.json()
            yield from page.get("files", [])
            if not page.get("nextPageToken"):
                return
            params["pageToken"] = page["nextPageToken"]

    def download(self, file: dict, target: Path) -> None:
        with self.session.get(f"{API}/{file['id']}", params={"alt": "media"}, stream=True, timeout=120) as response:
            response.raise_for_status()
            with target.open("wb") as output:
                for chunk in response.iter_content(1 << 20):
                    output.write(chunk)

    def read_text(self, file: dict) -> str:
        if file["mimeType"] == DOCUMENT:
            response = self.session.get(f"{API}/{file['id']}/export", params={"mimeType": "text/plain"}, timeout=60)
        else:
            response = self.session.get(f"{API}/{file['id']}", params={"alt": "media"}, timeout=60)
        response.raise_for_status()
        return response.content.decode("utf-8-sig", errors="replace")


def files_in(drive: Drive, folder_id: str, depth: int = 3) -> Iterator[dict]:
    """All files in a folder, including those in folders inside it."""
    for file in drive.children(folder_id):
        if file["mimeType"] != FOLDER:
            yield file
        elif depth > 1:
            yield from files_in(drive, file["id"], depth - 1)


def created(file: dict) -> datetime:
    return datetime.fromisoformat(file["createdTime"])

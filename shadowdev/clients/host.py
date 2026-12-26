"""What the clients of the code hosts share: requests with the developer's token, kept to its own host."""
from datetime import UTC, datetime

from ..models.forge import host_of, path_of
from .refusals import guarded, key
from .rest import HTTPError, download, request_json

MAX_DIFF_BYTES = 2 * 1024**2


class HostClient:
    """One developer on one code host. A subclass sets `platform`, `_api` and `_headers`."""
    platform = ""
    _api = ""

    def __init__(self, token: str, host: str):
        self.host = host
        self._credential = key(token)  # a token the host keeps refusing is not sent again (refusals.py)
        self._headers = {"Authorization": f"Bearer {token}"}

    def _request(self, method: str, path: str, body: dict | list | None = None):
        return guarded(self._credential, self.platform, request_json, method, self._api + path, self._headers, body, self.platform)

    def _download(self, path: str, max_bytes: int, accept: str = "text/plain") -> str:
        """A file of the API as text. Raises HTTPError 413 when it is over `max_bytes`."""
        return guarded(self._credential, self.platform, download, self._api + path, {**self._headers, "Accept": accept},
                       max_bytes, self.platform).decode(errors="replace")

    def _path(self, repo: str) -> str:
        """The repo's path, of a repo on this client's host: the token is never used for another's."""
        if host_of(repo) != self.host:
            raise HTTPError(f"{repo} is not on {self.host}, where this account is", 404)
        return path_of(repo)

    def _moved_on(self, repo: str, number: int) -> HTTPError:
        return HTTPError(f"{self.platform}: {repo}#{number} was updated since it was read", 409)


def from_ms(at: int | None) -> str | None:
    """A time in milliseconds as GitHub writes times."""
    return datetime.fromtimestamp(at / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z") if at else None

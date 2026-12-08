"""Client tests: tokens, paging and errors."""

from __future__ import annotations

from datetime import UTC, datetime
import json
from typing import Any

import aiohttp
import pytest

from custom_components.tophdo import api


class Response:
    """One prepared answer."""

    def __init__(self, status: int, body: Any) -> None:
        """Store status and body."""
        self.status = status
        self._text = (
            body if isinstance(body, str) else "" if body is None else json.dumps(body)
        )

    async def __aenter__(self) -> Response:
        """Enter."""
        return self

    async def __aexit__(self, *_: object) -> None:
        """Leave."""

    async def text(self) -> str:
        """Return the raw text."""
        return self._text

    async def json(self, content_type: str | None = None) -> Any:
        """Decode."""
        return json.loads(self._text)


class Session:
    """Answers requests from a list and records them."""

    def __init__(self, *answers: Any) -> None:
        """Queue the answers."""
        self.answers = list(answers)
        self.sent: list[tuple[str, str, dict[str, Any]]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> Response:
        """Return the next answer."""
        self.sent.append((method, url, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(*answer)

    @property
    def grants(self) -> list[str]:
        """Grant types in the order they were used."""
        return [k["params"]["grant_type"] for _, u, k in self.sent if "/auth/" in u]


def token(name: str, expires_in: int = 3600) -> tuple[int, dict[str, Any]]:
    """Build a sign-in answer."""
    return 200, {
        "access_token": name,
        "refresh_token": f"r-{name}",
        "expires_in": expires_in,
        "user": {"id": "user-1"},
    }


def client(session: Session) -> api.TophDoClient:
    """Build a client."""
    return api.TophDoClient(session, "https://x.test/", "anon", "a@x.test", "pw")


async def test_login_once_and_reuse_token() -> None:
    """The token is kept between requests."""
    s = Session(token("t1"), (200, []), (200, []))
    c = client(s)
    assert await c.login() == "user-1"
    await c.fetch_lists()
    await c.fetch_sections()
    assert s.grants == ["password"]
    assert s.sent[1][2]["headers"]["Authorization"] == "Bearer t1"


async def test_refresh_then_password_if_refresh_is_refused() -> None:
    """Expired tokens are refreshed; if that is refused, the password is used."""
    s = Session(
        token("t1", 1), token("t2", 1), (200, []), (400, {}), token("t3"), (200, [])
    )
    c = client(s)
    await c.login()
    await c.fetch_lists()
    await c.fetch_lists()
    assert s.grants == ["password", "refresh_token", "refresh_token", "password"]


async def test_refused_token_is_renewed_once() -> None:
    """401 leads to one new sign-in, not to a loop."""
    s = Session(token("t1"), (401, {}), token("t2"), (200, [{"id": "L1"}]))
    assert await client(s).fetch_lists() == [{"id": "L1"}]
    s = Session(token("t1"), (401, {}), token("t2"), (401, {}))
    with pytest.raises(api.TophDoAuthError):
        await client(s).fetch_lists()


async def test_paging(monkeypatch: pytest.MonkeyPatch) -> None:
    """All pages are read."""
    monkeypatch.setattr(api, "PAGE_SIZE", 2)
    s = Session(token("t"), (200, [{"id": 1}, {"id": 2}]), (200, [{"id": 3}]))
    assert [r["id"] for r in await client(s).fetch_tasks(datetime.now(UTC))] == [
        1,
        2,
        3,
    ]
    assert [k["params"]["offset"] for _, _, k in s.sent[1:]] == ["0", "2"]


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        ((503, "<html>down</html>"), api.TophDoConnectionError),
        ((429, {"message": "slow"}), api.TophDoConnectionError),
        ((200, "<html>portal</html>"), api.TophDoConnectionError),
        ((400, {"code": "TD001", "message": "nicht gefunden"}), api.TophDoError),
        (aiohttp.ClientConnectionError("https://secret"), api.TophDoConnectionError),
        (TimeoutError(), api.TophDoConnectionError),
    ],
)
async def test_errors(answer: Any, error: type[Exception]) -> None:
    """Failures never look like an empty list."""
    with pytest.raises(error) as caught:
        await client(Session(token("t"), answer)).fetch_lists()
    assert type(caught.value) is error
    assert "secret" not in str(caught.value)


async def test_wrong_password_and_missing_task() -> None:
    """Both are reported."""
    with pytest.raises(api.TophDoAuthError):
        await client(Session((400, {"msg": "Invalid login credentials"}))).login()
    with pytest.raises(api.TophDoError, match="not found"):
        await client(Session(token("t"), (200, []))).update_task("x", {"title": "y"})


async def test_fetch_by_refs_quotes_and_splits() -> None:
    """References are quoted and sent in portions."""
    session = Session(token("t1"), (200, []), (200, []))
    refs = ['cookidoo:a"b'] + [f"cookidoo:{i}" for i in range(100)]
    assert await client(session).fetch_by_refs("L1", refs) == []
    first, second = (k["params"]["external_ref"] for _, _, k in session.sent[1:])
    assert first.startswith('in.("cookidoo:a\\"b","cookidoo:0",')
    assert second == 'in.("cookidoo:99")'

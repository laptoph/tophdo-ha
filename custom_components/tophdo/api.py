"""Small async client for the TOphDO backend (Supabase Auth and PostgREST)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
import time
from typing import Any

import aiohttp

PAGE_SIZE = 1000
REFS_PER_REQUEST = 100
TIMEOUT = aiohttp.ClientTimeout(total=20)
# Renew the access token this many seconds before it expires.
TOKEN_MARGIN = 60

TASK_COLUMNS = (
    "id,list_id,section_id,title,notes,due_date,due_time,recurrence,"
    "external_ref,source,sort,done_at,created_at"
)


class TophDoError(Exception):
    """The server rejected a request."""

    def __init__(self, message: str, code: str = "") -> None:
        """Keep the server's error code."""
        super().__init__(message)
        self.code = code


class TophDoAuthError(TophDoError):
    """Email, password or API key are wrong."""


class TophDoConnectionError(TophDoError):
    """The server cannot be reached or is out of order."""


def timestamp(value: datetime) -> str:
    """Format a time for PostgREST without characters that need quoting."""
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class TophDoClient:
    """Talk to TOphDO as one technical user. Tokens only live in memory."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        url: str,
        key: str,
        email: str,
        password: str,
    ) -> None:
        """Store the credentials; nothing is sent yet."""
        self._session = session
        self._url = url.rstrip("/")
        self._key = key
        self._email = email
        self._password = password
        self._access = ""
        self._refresh = ""
        self._expires = 0.0
        self._lock = asyncio.Lock()
        self.user_id = ""

    async def login(self) -> str:
        """Sign in and return the user id."""
        await self._token()
        return self.user_id

    async def fetch_lists(self) -> list[dict[str, Any]]:
        """Return all lists this user is a member of."""
        return await self._all(
            "lists",
            {
                "select": "id,name,kind,sort",
                "archived_at": "is.null",
                "order": "sort,id",
            },
        )

    async def fetch_sections(self) -> list[dict[str, Any]]:
        """Return the sections of all visible lists."""
        return await self._all(
            "sections",
            {
                "select": "id,list_id,name,sort",
                "archived_at": "is.null",
                "order": "sort,id",
            },
        )

    async def fetch_tasks(self, done_since: datetime) -> list[dict[str, Any]]:
        """Return open and recently completed top-level tasks."""
        return await self._all(
            "tasks",
            {
                "select": TASK_COLUMNS,
                "deleted_at": "is.null",
                "parent_id": "is.null",
                "or": f"(done_at.is.null,done_at.gte.{timestamp(done_since)})",
                "order": "sort,created_at,id",
            },
        )

    async def create_task(self, fields: Mapping[str, Any]) -> dict[str, Any]:
        """Create a task."""
        rows = await self._request(
            "POST", "tasks", json=dict(fields), prefer="return=representation"
        )
        return rows[0]

    async def update_task(self, task_id: str, fields: Mapping[str, Any]) -> None:
        """Change only the given columns of a task."""
        rows = await self._request(
            "PATCH",
            "tasks",
            params={"id": f"eq.{task_id}", "select": "id"},
            json=dict(fields),
            prefer="return=representation",
        )
        if not rows:
            raise TophDoError("Task not found", "TD001")

    async def complete_task(self, task_id: str) -> None:
        """Complete a task; a recurring task moves to its next date."""
        await self._request("POST", "rpc/complete_task", json={"p_task_id": task_id})

    async def reopen_task(self, task_id: str) -> None:
        """Reopen a completed task."""
        await self._request("POST", "rpc/reopen_task", json={"p_task_id": task_id})

    async def delete_tasks(self, task_ids: list[str]) -> None:
        """Soft-delete tasks together with their subtasks, like the app does."""
        ids = ",".join(task_ids)
        await self._request(
            "PATCH",
            "tasks",
            params={
                "or": f"(id.in.({ids}),parent_id.in.({ids}))",
                "deleted_at": "is.null",
            },
            json={"deleted_at": timestamp(datetime.now(UTC))},
        )

    async def fetch_by_refs(
        self, list_id: str, refs: list[str]
    ) -> list[dict[str, Any]]:
        """Return tasks by external reference, also completed and deleted ones."""
        rows: list[dict[str, Any]] = []
        for start in range(0, len(refs), REFS_PER_REQUEST):
            quoted = ",".join(
                '"' + ref.replace("\\", "\\\\").replace('"', '\\"') + '"'
                for ref in refs[start : start + REFS_PER_REQUEST]
            )
            rows += await self._all(
                "tasks",
                {
                    "select": "id,external_ref,done_at,deleted_at",
                    "list_id": f"eq.{list_id}",
                    "external_ref": f"in.({quoted})",
                    "order": "id",
                },
            )
        return rows

    async def upsert_external_task(
        self, list_id: str, ref: str, fields: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Create a task with an external reference, or update it if it exists."""
        result = await self._request(
            "POST",
            "rpc/upsert_external_task",
            json={
                "p_list_id": list_id,
                "p_external_ref": ref,
                "p_fields": dict(fields),
            },
        )
        return result["task"]

    async def create_section(self, list_id: str, name: str) -> dict[str, Any]:
        """Create a section."""
        rows = await self._request(
            "POST",
            "sections",
            json={"list_id": list_id, "name": name},
            prefer="return=representation",
        )
        return rows[0]

    async def archive_section(self, section_id: str) -> None:
        """Hide a section; its completed tasks stay."""
        await self._request(
            "PATCH",
            "sections",
            params={"id": f"eq.{section_id}"},
            json={"archived_at": timestamp(datetime.now(UTC))},
        )

    async def join_list(self, code: str) -> str:
        """Redeem an invitation code and return the name of the list."""
        rows = await self._request("POST", "rpc/join_list", json={"p_code": code})
        return rows[0]["name"]

    async def _all(self, table: str, params: dict[str, str]) -> list[dict[str, Any]]:
        """Read every page of a table."""
        rows: list[dict[str, Any]] = []
        while True:
            page = await self._request(
                "GET",
                table,
                params={**params, "limit": str(PAGE_SIZE), "offset": str(len(rows))},
            )
            rows += page
            if len(page) < PAGE_SIZE:
                return rows

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json: Any = None,
        prefer: str | None = None,
    ) -> Any:
        """Send a request, signing in again once if the token was refused."""
        for attempt in (1, 2):
            token = await self._token()
            headers = {"apikey": self._key, "Authorization": f"Bearer {token}"}
            if prefer:
                headers["Prefer"] = prefer
            status, body = await self._send(
                method,
                f"{self._url}/rest/v1/{path}",
                headers=headers,
                params=params,
                json=json,
            )
            if status == 401 and attempt == 1:
                if self._access == token:
                    self._access = ""
                continue
            break
        if status < 400:
            return body
        raise _error(status, body)

    async def _token(self) -> str:
        """Return a valid access token."""
        async with self._lock:
            if self._access and time.time() < self._expires - TOKEN_MARGIN:
                return self._access
            if self._refresh:
                refresh, self._refresh = self._refresh, ""
                try:
                    return await self._grant("refresh_token", refresh_token=refresh)
                except TophDoAuthError:
                    pass  # Expired or already used: sign in with the password.
            return await self._grant(
                "password", email=self._email, password=self._password
            )

    async def _grant(self, grant_type: str, **data: str) -> str:
        """Get new tokens."""
        status, body = await self._send(
            "POST",
            f"{self._url}/auth/v1/token",
            headers={"apikey": self._key},
            params={"grant_type": grant_type},
            json=data,
        )
        if status in (400, 401, 403):
            raise TophDoAuthError("Sign-in refused")
        if status >= 400:
            raise _error(status, body)
        try:
            self._access = body["access_token"]
            self._refresh = body.get("refresh_token") or ""
            self._expires = time.time() + float(body.get("expires_in") or 3600)
            self.user_id = body["user"]["id"]
        except (KeyError, TypeError) as err:
            self._access = ""
            raise TophDoConnectionError("Unexpected answer to sign-in") from err
        return self._access

    async def _send(self, method: str, url: str, **kwargs: Any) -> tuple[int, Any]:
        """Send one HTTP request and decode the JSON answer."""
        try:
            async with self._session.request(
                method, url, timeout=TIMEOUT, **kwargs
            ) as response:
                text = await response.text()
                if not text:
                    return response.status, None
                try:
                    return response.status, await response.json(content_type=None)
                except ValueError as err:
                    if response.status >= 400:
                        return response.status, None
                    raise TophDoConnectionError("Answer is not JSON") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            # The exception text may contain the address, so only name its type.
            raise TophDoConnectionError(type(err).__name__) from err


def _error(status: int, body: Any) -> TophDoError:
    """Turn an error answer into an exception."""
    info = body if isinstance(body, dict) else {}
    message = str(info.get("message") or info.get("msg") or f"HTTP {status}")
    if status == 401:
        return TophDoAuthError(message)
    if status == 429 or status >= 500:
        return TophDoConnectionError(message)
    return TophDoError(message, str(info.get("code") or ""))

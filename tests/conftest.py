"""A tiny in-memory TOphDO server for the tests."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tophdo.api import TophDoError
from custom_components.tophdo.const import DOMAIN

DATA = {
    "url": "https://example.test",
    "key": "anon",
    "email": "ha@example.test",
    "password": "secret",
}


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components in every test."""


def task(task_id: str, title: str, list_id: str = "L1", **extra: Any) -> dict[str, Any]:
    """Build a task row."""
    return {
        "id": task_id,
        "list_id": list_id,
        "section_id": None,
        "title": title,
        "notes": "",
        "due_date": None,
        "due_time": None,
        "recurrence": None,
        "external_ref": None,
        "source": "app",
        "sort": 1.0,
        "done_at": None,
        "created_at": "2026-12-01T10:00:00+00:00",
    } | extra


class FakeClient:
    """Stands in for TophDoClient."""

    def __init__(self) -> None:
        """Start with a shopping list and a normal list."""
        self.lists = [
            {"id": "L1", "name": "Einkauf", "kind": "einkauf", "sort": 1},
            {"id": "L2", "name": "Haus", "kind": "normal", "sort": 2},
        ]
        self.sections = [{"id": "S1", "list_id": "L1", "name": "Suppe", "sort": 1}]
        self.tasks = [
            task("a", "Brokkoli", section_id="S1", sort=0.0),
            task("b", "Milch", notes="2 l", sort=3.0),
            task("c", "Brot", done_at="2026-12-08T08:00:00+00:00", sort=1.0),
            task("d", "Müll", "L2", due_date="2026-12-09", due_time="07:30:00"),
        ]
        self.deleted: list[dict[str, Any]] = []
        self.calls: list[tuple[Any, ...]] = []
        self.fail: TophDoError | None = None

    def _call(self, *call: Any) -> None:
        self.calls.append(call)
        if self.fail:
            raise self.fail

    async def login(self) -> str:
        """Sign in."""
        if self.fail:
            raise self.fail
        return "user-1"

    async def fetch_lists(self) -> list[dict[str, Any]]:
        """Return lists."""
        if self.fail:
            raise self.fail
        return self.lists

    async def fetch_sections(self) -> list[dict[str, Any]]:
        """Return sections."""
        return self.sections

    async def fetch_tasks(self, done_since: Any) -> list[dict[str, Any]]:
        """Return tasks."""
        return [dict(t) for t in self.tasks]

    async def create_task(self, fields: dict[str, Any]) -> dict[str, Any]:
        """Create."""
        self._call("create", fields)
        row = task("new", **fields)
        self.tasks.append(row)
        return row

    async def update_task(self, task_id: str, fields: dict[str, Any]) -> None:
        """Update."""
        self._call("update", task_id, fields)
        next(t for t in self.tasks if t["id"] == task_id).update(fields)

    async def complete_task(self, task_id: str) -> None:
        """Complete."""
        self._call("complete", task_id)
        row = next(t for t in self.tasks if t["id"] == task_id)
        if row["recurrence"]:
            row["due_date"] = "2026-12-16"
        else:
            row["done_at"] = "2026-12-08T12:00:00+00:00"

    async def reopen_task(self, task_id: str) -> None:
        """Reopen."""
        self._call("reopen", task_id)
        next(t for t in self.tasks if t["id"] == task_id)["done_at"] = None

    async def delete_tasks(self, task_ids: list[str]) -> None:
        """Delete."""
        self._call("delete", task_ids)
        self.deleted += [t for t in self.tasks if t["id"] in task_ids]
        self.tasks = [t for t in self.tasks if t["id"] not in task_ids]

    async def fetch_by_refs(
        self, list_id: str, refs: list[str]
    ) -> list[dict[str, Any]]:
        """Return tasks by reference."""
        return [
            t | {"deleted_at": "2026-12-08" if t in self.deleted else None}
            for t in self.tasks + self.deleted
            if t["list_id"] == list_id and t["external_ref"] in refs
        ]

    async def upsert_external_task(
        self, list_id: str, ref: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        """Create with reference."""
        self._call("upsert", ref, fields)
        row = task(f"t-{ref}", list_id=list_id, external_ref=ref, **fields)
        self.tasks.append(row)
        return row

    async def create_section(self, list_id: str, name: str) -> dict[str, Any]:
        """Create a section."""
        self._call("section", name)
        row = {"id": f"S-{name}", "list_id": list_id, "name": name, "sort": 0}
        self.sections.append(row)
        return row

    async def archive_section(self, section_id: str) -> None:
        """Hide a section."""
        self._call("archive", section_id)
        self.sections = [s for s in self.sections if s["id"] != section_id]

    async def join_list(self, code: str) -> str:
        """Join the garden list."""
        self._call("join", code)
        self.lists.append({"id": "L3", "name": "Garten", "kind": "normal", "sort": 3})
        return "Garten"


@pytest.fixture
def client() -> Any:
    """Replace the client in setup and setup dialog."""
    fake = FakeClient()
    with (
        patch("custom_components.tophdo.TophDoClient", return_value=fake),
        patch("custom_components.tophdo.config_flow.TophDoClient", return_value=fake),
    ):
        yield fake


@pytest.fixture
def entry() -> MockConfigEntry:
    """Return a configured account."""
    return MockConfigEntry(domain=DOMAIN, title="TOphDO", unique_id="user-1", data=DATA)

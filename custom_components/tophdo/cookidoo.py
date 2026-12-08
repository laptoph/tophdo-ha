"""Keeps the Cookidoo shopping list and the TOphDO shopping list in step.

Items are read and ticked through Cookidoo's own to-do entities. Only the recipe names
come from inside the Cookidoo integration; without them the sync goes on, just without
sections. Runs after every successful poll of TOphDO, so it always sees a fresh state.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
import logging
import time
from typing import Any

from homeassistant.components.todo import DOMAIN as TODO_DOMAIN
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store

from .api import TophDoAuthError, TophDoConnectionError, TophDoError
from .const import (
    COOKIDOO_DOMAIN,
    DOMAIN,
    MISSING_GRACE,
    MODE_ON,
    RECIPE_RETRY,
    RECIPE_TIMEOUT,
)
from .coordinator import TophDoConfigEntry, TophDoCoordinator
from .sync import (
    REF,
    SOURCE,
    Item,
    Plan,
    Recipe,
    Task,
    plan_items,
    recipe_labels,
    recipe_names,
    target_section,
    task_uid,
)

_LOGGER = logging.getLogger(__name__)

ISSUE_RECIPES = "cookidoo_recipes"


class NotReadyError(Exception):
    """One side is not in a state that can be trusted, so nothing may happen."""


def storage(hass: HomeAssistant, entry: TophDoConfigEntry) -> Store[dict[str, Any]]:
    """Return the store of one account."""
    return Store(hass, 1, f"{DOMAIN}.{entry.entry_id}")


class CookidooSync:
    """Sync for one TOphDO account."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TophDoConfigEntry,
        coordinator: TophDoCoordinator,
        mode: str,
    ) -> None:
        """Nothing runs before async_start."""
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.client = coordinator.client
        self.dry_run = mode != MODE_ON
        self._store = storage(hass, entry)
        self._saved: dict[str, Any] = {}
        # Uids that were open on both sides after the last run.
        self._paired: set[str] | None = None
        # Sections filled by the sync: name -> id. Only these are archived when empty.
        self._sections: dict[str, str] = {}
        # Uid -> since when it is missing in Cookidoo.
        self._missing: dict[str, float] = {}
        # Uid -> names of its recipes.
        self._recipes: dict[str, list[str]] = {}
        self._recipes_blocked_until = 0.0
        self._running = False
        self._failed = False
        self._reason = ""
        self._reason_logged = False
        self._last_dry_run: list[str] = []
        self._errors: set[str] = set()
        self._last_errors: set[str] = set()

    async def async_start(self) -> None:
        """Load the memory and run after every poll."""
        self._saved = await self._store.async_load() or {}
        self._sections = dict(self._saved.get("sections") or {})
        if not self.dry_run and (paired := self._saved.get("paired")) is not None:
            self._paired = set(paired)
        self.entry.async_on_unload(self.coordinator.async_add_listener(self._polled))
        self._polled()

    @callback
    def _polled(self) -> None:
        """Start a run unless one is active."""
        if not self._running:
            self._running = True
            self.entry.async_create_task(self.hass, self._async_run(), "cookidoo sync")

    async def _async_run(self) -> None:
        self._failed = False
        self._errors = set()
        changed = False
        try:
            changed = await self._async_sync()
            self._not_ready("")
        except NotReadyError as err:
            # Missing items only count while both sides answer without a gap.
            self._missing.clear()
            self._not_ready(str(err))
        except (TophDoAuthError, TophDoConnectionError) as err:
            self._missing.clear()
            self._error(f"TOphDO: {err}")
            changed = True
        finally:
            self._last_errors = self._errors
            try:
                if not self.dry_run:
                    await self._async_save()
                    if changed:
                        # Still marked as running: this refresh must not start a run,
                        # or a change without effect would repeat endlessly.
                        await self.coordinator.async_refresh()
            finally:
                self._running = False

    async def _async_sync(self) -> bool:
        """Compare and act. Return whether something was changed."""
        list_id, open_tasks = self._read_tophdo()
        items = await self._async_read_cookidoo()

        by_uid = {uid: t for t in open_tasks if (uid := task_uid(t))}
        unknown = [i.uid for i in items if not i.done and i.uid not in by_uid]
        other_refs: dict[str, bool] = {}
        if unknown:
            rows = await self.client.fetch_by_refs(list_id, [REF + u for u in unknown])
            other_refs = {
                uid: bool(row["done_at"] or row["deleted_at"])
                for row in rows
                if (uid := task_uid(row))
            }
        gone = self._update_missing(set(by_uid) - {i.uid for i in items})
        plan = plan_items(items, open_tasks, other_refs, self._paired, gone)
        await self._async_update_recipes(items, by_uid, plan)

        sections = self.coordinator.data.sections.get(list_id, {})
        completed = {t["id"] for t in plan.complete}
        stay = [t for t in open_tasks if t["id"] not in completed]
        targets = {
            t["id"]: name
            for t in stay
            if t["source"] == SOURCE
            and (name := self._section_for(task_uid(t) or "")) is not None
        }
        moves = [
            (t, targets[t["id"]])
            for t in stay
            if t["id"] in targets
            and t["section_id"] != sections.get(targets[t["id"]], "")
        ]
        wanted = set(targets.values()) | {
            name for i in plan.create if (name := self._section_for(i.uid))
        }
        own = {n: i for n, i in self._sections.items() if sections.get(n) == i}
        own |= {n: sections[n] for n in wanted if n in sections}
        used = {t["section_id"] for t in stay if t["id"] not in targets}
        empty = [n for n, i in own.items() if n not in wanted and i not in used]

        if self.dry_run:
            self._log_dry_run(plan, moves, empty)
            return False

        before = {i.uid for i in items if not i.done} & set(by_uid)
        self._paired = before | (
            set(by_uid) if self._paired is None else self._paired & set(by_uid)
        )
        self._sections = own
        ids = dict(sections)
        for name in sorted(wanted - set(ids)):
            if row := await self._step(
                f"section {name}", self.client.create_section(list_id, name)
            ):
                ids[name] = self._sections[name] = row["id"]
        for item in plan.create:
            names = self._recipes.get(item.uid, [])
            if await self._step(
                f"add {item.name}",
                self.client.upsert_external_task(
                    list_id,
                    REF + item.uid,
                    {
                        "title": item.name,
                        "notes": item.amount,
                        "labels": recipe_labels(names),
                        "section_id": ids.get(target_section(names) or ""),
                        "source": SOURCE,
                    },
                ),
            ):
                self._paired.add(item.uid)
        for item, task in plan.link:
            await self._step(
                f"link {item.name}",
                self.client.update_task(task["id"], {"external_ref": REF + item.uid}),
            )
        for item in plan.tick:
            await self._step(
                f"tick {item.name} in Cookidoo",
                self.hass.services.async_call(
                    TODO_DOMAIN,
                    "update_item",
                    {"item": item.uid, "status": "completed"},
                    target={"entity_id": item.entity_id},
                    blocking=True,
                ),
            )
        for task in plan.complete:
            if await self._step(
                f"complete {task['title']}", self.client.complete_task(task["id"])
            ):
                self._paired.discard(task_uid(task) or "")
        for task, name in moves:
            if name in ids:
                await self._step(
                    f"move {task['title']}",
                    self.client.update_task(task["id"], {"section_id": ids[name]}),
                )
        # After a failed step it is not certain that the sections are really empty.
        for name in [] if self._failed else empty:
            if await self._step(
                f"archive section {name}", self.client.archive_section(own[name])
            ):
                self._sections.pop(name, None)

        counts = {
            "added": len(plan.create),
            "linked": len(plan.link),
            "ticked in Cookidoo": len(plan.tick),
            "completed in TOphDO": len(plan.complete),
            "moved": len(moves),
            "sections archived": len(empty),
        }
        if done := ", ".join(f"{n} {what}" for what, n in counts.items() if n):
            _LOGGER.info("Cookidoo sync: %s", done)
        return bool(done)

    def _read_tophdo(self) -> tuple[str, list[Task]]:
        """Return the shopping list and its open tasks."""
        if not self.coordinator.last_update_success:
            raise NotReadyError("TOphDO is not reachable")
        data = self.coordinator.data
        shopping = [i for i, item in data.lists.items() if item["kind"] == "einkauf"]
        if len(shopping) != 1:
            raise NotReadyError(
                f"exactly one shopping list is needed, found {len(shopping)}"
            )
        return shopping[0], [t for t in data.tasks[shopping[0]] if not t["done_at"]]

    async def _async_read_cookidoo(self) -> list[Item]:
        """Return all items, or raise if any of Cookidoo's lists gives no answer."""
        entities = [
            e
            for e in er.async_get(self.hass).entities.values()
            if e.platform == COOKIDOO_DOMAIN and e.domain == TODO_DOMAIN
        ]
        if not entities:
            raise NotReadyError("the Cookidoo integration is not set up")
        for entity in entities:
            state = self.hass.states.get(entity.entity_id)
            # A disabled list looks like an empty one, so it stops the sync as well.
            if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                raise NotReadyError(f"{entity.entity_id} is not available")
        ids = [e.entity_id for e in entities]
        try:
            answer = await self.hass.services.async_call(
                TODO_DOMAIN,
                "get_items",
                {"status": ["needs_action", "completed"]},
                target={"entity_id": ids},
                blocking=True,
                return_response=True,
            )
        except HomeAssistantError as err:
            raise NotReadyError("Cookidoo's lists cannot be read") from err
        items: list[Item] = []
        for entity_id in ids:
            part = (answer or {}).get(entity_id)
            if not isinstance(part, dict) or not isinstance(part.get("items"), list):
                raise NotReadyError(f"{entity_id} gave no answer")
            items += [
                Item(
                    uid=row["uid"],
                    name=row["summary"].strip(),
                    amount=(row.get("description") or "").strip(),
                    entity_id=entity_id,
                    done=row.get("status") == "completed",
                )
                for row in part["items"]
                if row.get("uid") and (row.get("summary") or "").strip()
            ]
        return items

    def _update_missing(self, missing: set[str]) -> set[str]:
        """Return the uids that have been missing without interruption for a while."""
        now = time.monotonic()
        self._missing = {uid: self._missing.get(uid, now) for uid in missing}
        grace = MISSING_GRACE.total_seconds()
        return {uid for uid, since in self._missing.items() if now - since >= grace}

    def _section_for(self, uid: str) -> str | None:
        return target_section(self._recipes.get(uid, []))

    async def _async_update_recipes(
        self, items: list[Item], by_uid: dict[str, Task], plan: Plan
    ) -> None:
        """Look up recipes, but only if an item created by the sync has none yet."""
        present = {i.uid for i in items} | set(by_uid)
        self._recipes = {u: n for u, n in self._recipes.items() if u in present}
        new = {i.uid for i in plan.create}
        wanted = [
            i
            for i in items
            if not i.done
            and i.uid not in self._recipes
            and (
                i.uid in new or (i.uid in by_uid and by_uid[i.uid]["source"] == SOURCE)
            )
        ]
        if not wanted or time.monotonic() < self._recipes_blocked_until:
            return
        try:
            recipes = await self._async_fetch_recipes()
        except Exception as err:
            # The text of Cookidoo's errors may contain the email address.
            kind = type(err).__name__
            _LOGGER.warning("Cookidoo recipes are not available (%s)", kind)
            self._recipes_blocked_until = (
                time.monotonic() + RECIPE_RETRY.total_seconds()
            )
            if isinstance(err, AttributeError | TypeError):
                # Not an outage: the inside of the Cookidoo integration has changed.
                ir.async_create_issue(
                    self.hass,
                    DOMAIN,
                    ISSUE_RECIPES,
                    is_fixable=False,
                    severity=ir.IssueSeverity.WARNING,
                    translation_key=ISSUE_RECIPES,
                )
            return
        ir.async_delete_issue(self.hass, DOMAIN, ISSUE_RECIPES)
        for item in wanted:
            self._recipes[item.uid] = recipe_names(item, recipes)

    async def _async_fetch_recipes(self) -> list[Recipe]:
        """Ask the client of the Cookidoo integration, which is already signed in."""
        recipes: list[Recipe] = []
        async with asyncio.timeout(RECIPE_TIMEOUT.total_seconds()):
            for entry in self.hass.config_entries.async_loaded_entries(COOKIDOO_DOMAIN):
                client = entry.runtime_data.cookidoo
                recipes += [
                    Recipe(
                        r.name,
                        tuple((i.name, i.description or "") for i in r.ingredients),
                    )
                    for r in await client.get_shopping_list_recipes()
                ]
        return recipes

    async def _step(self, what: str, call: Awaitable[Any]) -> Any:
        """Do one change. A refused one is logged and does not stop the others."""
        try:
            return await call or True
        except TophDoAuthError, TophDoConnectionError:
            self._failed = True
            raise
        except (TophDoError, HomeAssistantError) as err:
            self._failed = True
            self._error(f"{what}: {err}")
            return None

    def _error(self, message: str) -> None:
        """Log an error, but not again every minute."""
        self._errors.add(message)
        if message not in self._last_errors:
            _LOGGER.warning("Cookidoo sync failed: %s", message)

    def _not_ready(self, reason: str) -> None:
        """Log why the sync pauses, once and only if it lasts longer than one poll."""
        if reason != self._reason:
            if not reason and self._reason_logged:
                _LOGGER.warning("Cookidoo sync is running again")
            self._reason = reason
            self._reason_logged = False
        elif reason and not self._reason_logged:
            _LOGGER.warning("Cookidoo sync is paused: %s", reason)
            self._reason_logged = True

    def _log_dry_run(
        self, plan: Plan, moves: list[tuple[Task, str]], empty: list[str]
    ) -> None:
        """Write down what would happen, whenever that changes."""
        lines = [
            f"add to TOphDO: {i.name}"
            + (f" ({i.amount})" if i.amount else "")
            + (f" in section {name}" if (name := self._section_for(i.uid)) else "")
            for i in plan.create
        ]
        lines += [f"link with existing task: {i.name}" for i, _ in plan.link]
        lines += [f"tick in Cookidoo: {i.name}" for i in plan.tick]
        lines += [f"complete in TOphDO: {t['title']}" for t in plan.complete]
        lines += [f"move to section {name}: {t['title']}" for t, name in moves]
        lines += [f"archive empty section: {name}" for name in empty]
        if lines != self._last_dry_run:
            # Home Assistant hides INFO by default, and reading this is the whole point.
            for line in lines or ["do nothing"]:
                _LOGGER.warning("Cookidoo check only, would %s", line)
            self._last_dry_run = lines

    async def _async_save(self) -> None:
        """Write the memory to disk if it has changed."""
        data = {
            "paired": None if self._paired is None else sorted(self._paired),
            "sections": self._sections,
        }
        if data != self._saved:
            self._saved = {**data, "sections": dict(self._sections)}
            await self._store.async_save(self._saved)

"""A small HubSpot CRM client for the date-versioned API."""

import logging
import random
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx

log = logging.getLogger(__name__)

BASE_URL = "https://api.hubapi.com"
VERSION = "2026-03"
Json = dict[str, Any]
# HubSpot's fixed ids for links from a task.
TASK_LINKS = {"contacts": 204, "companies": 192, "deals": 216}


class HubSpotError(Exception):
    def __init__(self, status: int, message: str, correlation_id: str = "") -> None:
        super().__init__(f"HubSpot HTTP {status}: {message} (correlation id {correlation_id})")
        self.status = status


class HubSpotClient:
    def __init__(
        self,
        token: str,
        *,
        transport: httpx.BaseTransport | None = None,
        max_attempts: int = 4,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = httpx.Client(
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {token}"},
            timeout=15,
            transport=transport,
        )
        self._max_attempts = max_attempts
        self._sleep = sleep

    def close(self) -> None:
        self._http.close()

    def request(
        self, method: str, path: str, *, json: Json | None = None,
        params: dict[str, str] | None = None, repeatable: bool | None = None,
    ) -> Json:
        """Send a request, retrying only when a repeat cannot create a second record.

        A 429 was never processed, so it is always retried. After a 5xx or a dropped
        connection a create may have succeeded, so only repeatable calls are retried.
        """
        if repeatable is None:
            repeatable = method != "POST"
        for attempt in range(1, self._max_attempts + 1):
            last = attempt == self._max_attempts
            try:
                response = self._http.request(method, path, json=json, params=params)
            except httpx.TransportError as error:
                if last or not repeatable:
                    raise HubSpotError(0, f"connection failed: {type(error).__name__}") from error
                self._sleep(self._delay(attempt, None))
                continue
            if response.is_success:
                return response.json() if response.content else {}
            status = response.status_code
            if not last and (status == 429 or (status >= 500 and repeatable)):
                log.info("HubSpot HTTP %s; attempt %s", status, attempt)
                self._sleep(self._delay(attempt, response.headers.get("Retry-After")))
                continue
            raise self._error(response)
        raise AssertionError("unreachable")

    @staticmethod
    def _delay(attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(max(float(retry_after), 0), 30)
            except ValueError:
                pass
        return float(2 ** (attempt - 1)) + random.random()  # noqa: S311 - jitter, not security

    @staticmethod
    def _error(response: httpx.Response) -> HubSpotError:
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not isinstance(body, dict):
            body = {}
        return HubSpotError(
            response.status_code, body.get("message", "no message"), body.get("correlationId", "")
        )

    # Records

    def get(
        self, kind: str, record_id: str, properties: list[str], *, id_property: str | None = None
    ) -> Json | None:
        """Read one record, by its id or by a unique property. None when it does not exist."""
        params = {"properties": ",".join(properties)}
        if id_property:
            params["idProperty"] = id_property
        try:
            return self.request(
                "GET", f"/crm/objects/{VERSION}/{kind}/{quote(record_id, safe='')}", params=params
            )
        except HubSpotError as error:
            if error.status == 404:
                return None
            raise

    def create(
        self, kind: str, properties: Json, *, links: list[tuple[str, str]] | None = None
    ) -> Json:
        """Create a record. links, as (kind, id), are made in the same step; tasks only."""
        body: Json = {"properties": properties}
        if links:
            body["associations"] = [
                {"to": {"id": to_id}, "types": [{"associationCategory": "HUBSPOT_DEFINED",
                                                "associationTypeId": TASK_LINKS[to_kind]}]}
                for to_kind, to_id in links
            ]
        return self.request("POST", f"/crm/objects/{VERSION}/{kind}", json=body)

    def update(self, kind: str, record_id: str, properties: Json) -> Json:
        return self.request(
            "PATCH", f"/crm/objects/{VERSION}/{kind}/{record_id}", json={"properties": properties}
        )

    def upsert(
        self, kind: str, id_property: str, value: str, properties: Json
    ) -> tuple[Json, bool]:
        """Update the record whose unique property matches, or create it."""
        found = self.get(kind, value, [id_property], id_property=id_property)
        if not found:
            try:
                return self.create(kind, {**properties, id_property: value}), True
            except HubSpotError as error:
                if error.status != 409:
                    raise
            # Someone else created it between the read and the write.
            found = self.get(kind, value, [id_property], id_property=id_property)
            if not found:
                raise HubSpotError(409, f"{kind} conflicts with a record that can't be read")
        return self.update(kind, found["id"], properties), False

    def find(
        self, kind: str, prop: str, value: str, properties: list[str] | None = None
    ) -> Json | None:
        """Search for one record. New records can take a moment to appear in search."""
        body = {
            "filterGroups": [
                {"filters": [{"propertyName": prop, "operator": "EQ", "value": value}]}
            ],
            "properties": [prop, *(properties or [])],
            "limit": 1,
        }
        found = self.request(
            "POST", f"/crm/objects/{VERSION}/{kind}/search", json=body, repeatable=True
        )
        results = found.get("results", [])
        return results[0] if results else None

    def search(
        self, kind: str, filter_groups: list[list[Json]], properties: list[str], *, limit: int
    ) -> tuple[list[Json], bool]:
        """Records that match every filter of any group, and whether there are more."""
        rows: list[Json] = []
        after: str | None = None
        while True:
            body: Json = {"filterGroups": [{"filters": group} for group in filter_groups],
                          "properties": properties, "limit": min(100, limit - len(rows))}
            if after:
                body["after"] = after
            found = self.request(
                "POST", f"/crm/objects/{VERSION}/{kind}/search", json=body, repeatable=True
            )
            rows += found.get("results", [])
            after = found.get("paging", {}).get("next", {}).get("after")
            if not after or len(rows) >= limit:
                return rows, bool(after)

    def associate(self, kind: str, record_id: str, to_kind: str, to_id: str) -> None:
        """Link two records with HubSpot's default link type. Safe to repeat."""
        self.request(
            "PUT",
            f"/crm/objects/{VERSION}/{kind}/{record_id}/associations/default/{to_kind}/{to_id}",
        )

    def linked_ids(self, kind: str, record_id: str, to_kind: str) -> list[str]:
        """Ids of the linked records. Unlike search, this does not wait for an index."""
        try:
            found = self.request(
                "GET", f"/crm/objects/{VERSION}/{kind}/{record_id}/associations/{to_kind}"
            )
        except HubSpotError as error:
            if error.status == 404:  # the record itself is gone
                return []
            raise
        return [str(row["toObjectId"]) for row in found.get("results", [])]

    # Set-up

    def first_stage(self, pipeline: str) -> str:
        """The id of the first stage of a deal pipeline."""
        stages = self._stages(pipeline)
        # HubSpot sorts stages with the same displayOrder by label.
        return str(min(stages, key=lambda s: (s["displayOrder"], s["label"]))["id"])

    def closed_stage(self, pipeline: str, *, won: bool) -> str:
        """The id of the won or lost stage. HubSpot marks them with probability 1 and 0."""
        for stage in self._stages(pipeline):
            info = stage.get("metadata", {})
            if info.get("isClosed") == "true" and (float(info.get("probability", 0)) == 1) == won:
                return str(stage["id"])
        raise HubSpotError(
            0, f"deal pipeline {pipeline} has no closed {'won' if won else 'lost'} stage")

    def _stages(self, pipeline: str) -> list[Json]:
        found = self.request(
            "GET", f"/crm/pipelines/{VERSION}/deals/{quote(pipeline, safe='')}"
        )
        stages = [s for s in found.get("stages", []) if not s.get("archived")]
        if not stages:
            raise HubSpotError(0, f"deal pipeline {pipeline} has no stages")
        return stages

    def ensure_property(self, kind: str, definition: Json) -> bool:
        """Create a custom property unless it exists. True when it was created."""
        try:
            self.request("POST", f"/crm/properties/{VERSION}/{kind}", json=definition)
        except HubSpotError as error:
            if error.status == 409:
                return False
            raise
        return True

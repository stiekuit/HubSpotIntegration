"""An in-memory stand-in for HubSpot, for the offline demo and the tests.

It covers only the calls this project makes, as we understand them from HubSpot's docs.
Passing against it does not prove that the real HubSpot behaves the same.
"""

import itertools
import json
from typing import Any
from urllib.parse import unquote

import httpx

from .hubspot import VERSION

UNIQUE = {"contacts": {"email"}, "deals": {"source_lead_id"}}


class FakeHubSpot:
    def __init__(self, auto_company_after: int | None = None) -> None:
        """auto_company_after: make a nameless company for each new contact's email domain, as
        HubSpot's own setting does, once this many more requests have arrived."""
        self.auto_company_after = auto_company_after
        self._due: list[tuple[int, str]] = []
        self.records: dict[str, dict[str, dict[str, Any]]] = {}
        self.links: set[tuple[str, str, str, str]] = set()
        self.properties: set[tuple[str, str]] = set()
        self.calls: list[tuple[str, str]] = []
        self.fail_next: list[httpx.Response] = []
        self._ids = itertools.count(1001)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append((request.method, path))
        self._make_due_companies()
        if self.fail_next:
            return self.fail_next.pop(0)
        raw = request.url.raw_path.decode().split("?")[0]
        parts = [unquote(p) for p in raw.strip("/").split("/")]
        body = json.loads(request.content) if request.content else {}
        if parts[:3] == ["crm", "properties", VERSION]:
            key = (parts[3], body["name"])
            if key in self.properties:
                return self._error(409, "property already exists")
            self.properties.add(key)
            return httpx.Response(201, json=body)
        if parts[:4] == ["crm", "pipelines", VERSION, "deals"]:
            # Listed out of order on purpose: displayOrder decides.
            return httpx.Response(200, json={"id": parts[4], "stages": [
                {"id": "closedwon", "label": "Won", "displayOrder": 2, "archived": False},
                {"id": "101", "label": "Qualified", "displayOrder": 1, "archived": False},
                {"id": "100", "label": "Old", "displayOrder": 0, "archived": True},
            ]})
        if parts[:3] != ["crm", "objects", VERSION]:
            return self._error(404, "unknown path")
        return self._objects(request, parts[3], parts[4:], body)

    def _make_due_companies(self) -> None:
        for due, contact_id in list(self._due):
            if len(self.calls) < due:
                continue
            self._due.remove((due, contact_id))
            domain = self.records["contacts"][contact_id]["properties"]["email"].split("@")[1]
            company_id = str(next(self._ids))
            self.records.setdefault("companies", {})[company_id] = {
                "id": company_id, "properties": {"domain": domain}}
            self.links.add(("contacts", contact_id, "companies", company_id))

    def _objects(
        self, request: httpx.Request, kind: str, rest: list[str], body: dict[str, Any]
    ) -> httpx.Response:
        table = self.records.setdefault(kind, {})
        method = request.method
        if method == "POST" and not rest:
            props = body["properties"]
            for name in UNIQUE.get(kind, set()):
                if any(r["properties"].get(name) == props.get(name) for r in table.values()):
                    return self._error(409, f"{name} is already in use")
            record = {"id": str(next(self._ids)), "properties": props}
            table[record["id"]] = record
            if kind == "contacts" and self.auto_company_after is not None:
                self._due.append((len(self.calls) + self.auto_company_after, record["id"]))
            return httpx.Response(201, json=record)
        if method == "POST" and rest == ["search"]:
            f = body["filterGroups"][0]["filters"][0]
            hits = [r for r in table.values()
                    if r["properties"].get(f["propertyName"]) == f["value"]]
            return httpx.Response(200, json={"total": len(hits), "results": hits[:1]})
        if method == "PUT" and rest[1:3] == ["associations", "default"]:
            self.links.add((kind, rest[0], rest[3], rest[4]))
            return httpx.Response(200, json={"status": "COMPLETE"})
        if method == "GET" and rest[1:2] == ["associations"]:
            linked = [link[3] for link in self.links if link[:3] == (kind, rest[0], rest[2])]
            return httpx.Response(200, json={"results": [{"toObjectId": i} for i in linked]})
        id_property = request.url.params.get("idProperty")
        found = next((r for r in table.values() if r["properties"].get(id_property) == rest[0]),
                     None) if id_property else table.get(rest[0])
        if not found:
            return self._error(404, "record not found")
        if method == "PATCH":
            found["properties"].update(body["properties"])
        return httpx.Response(200, json=found)

    @staticmethod
    def _error(status: int, message: str) -> httpx.Response:
        return httpx.Response(status, json={"status": "error", "message": message,
                                            "correlationId": "simulated"})

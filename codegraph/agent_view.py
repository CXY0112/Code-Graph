"""Short-lived canvas sessions for sharing selections and displaying Agent evidence."""

from dataclasses import dataclass
from time import monotonic
from uuid import uuid4

from .agent_api import AgentQuery, QueryError


def evidence_presentation(index, origin, params):
    resolved = AgentQuery(index, origin, params).respond("resolve")
    reference = resolved["reference"]
    query = AgentQuery(index, origin, {
        "project": [reference["project"]], "revision": [reference["revision"]], "id": [reference["id"]],
        "direction": params.get("direction", ["both"]), "kind": params.get("relation", ["all"]),
        "depth": params.get("depth", [1]), "limit": [16],
    })
    relations = query.respond("relations")
    edges = [{key: edge[key] for key in ("source", "target", "kind", "status")} for edge in relations["edges"]]
    return {"reference": reference, "edges": edges, "truncated": relations["truncated"]}


@dataclass
class View:
    project: str
    expires: float
    sequence: int = 0
    presentation: dict | None = None
    selection_sequence: int = 0
    selection: tuple[str, dict] | None = None


class AgentViews:
    lifetime = 120
    max_views = 24

    def __init__(self):
        self.views: dict[str, View] = {}

    def clear(self):
        self.views.clear()

    def active(self, project, now):
        self.views = {key: view for key, view in self.views.items() if view.expires > now}
        return {key: view for key, view in self.views.items() if view.project == project}

    def read_selection(self, index, origin, project, token=None):
        if project != index.identity["id"]:
            raise QueryError(409, "The workbench is displaying a different project.")
        views = self.active(project, monotonic())
        if token:
            view = views.get(token)
            if view is None:
                return {"status": "disconnected"}
        elif not views:
            return {"status": "disconnected"}
        elif len(views) > 1:
            return {"status": "multiple", "views": [
                {"view": key, "selection": self.selection_summary(view)}
                for key, view in views.items()
            ]}
        else:
            token, view = next(iter(views.items()))
        if view.selection is None:
            return {"status": "empty", "view": token}
        revision, node = view.selection
        reference = AgentQuery(index, origin, {}).reference(node, revision=revision)
        return {"status": "selected", "view": token, "selection": {
            **self.selection_summary(view), "reference": {**reference, "view": token},
        }}

    @staticmethod
    def selection_summary(view):
        if view.selection is None:
            return None
        _, node = view.selection
        return {key: node[key] for key in ("name", "kind", "path", "line") if key in node}

    @staticmethod
    def update_selection(index, view, data):
        sequence = data.get("selectionSequence")
        if type(sequence) is not int or sequence <= 0 or "selection" not in data:
            raise QueryError(400, "Invalid canvas selection update.")
        if sequence <= view.selection_sequence:
            return
        node = data["selection"]
        if node is None:
            view.selection = None
        else:
            revision = data.get("revision")
            fields = ("id", "kind", "qualified", "name")
            if (not isinstance(revision, str) or not revision or not isinstance(node, dict)
                    or not all(isinstance(node.get(key), str) and node[key] for key in fields)
                    or ("path" in node and (not isinstance(node["path"], str)
                                          or type(node.get("line")) is not int or node["line"] < 1))):
                raise QueryError(400, "Invalid selected node.")
            if revision == index.identity["revision"]:
                current = index.nodes.get(node["id"])
                if current is None:
                    raise QueryError(404, "The selected node is unavailable in this snapshot.")
                node = current
            # A visible canvas can retain its older snapshot while another scope is indexed.
            view.selection = (revision, {key: node[key] for key in (*fields, "path", "line") if key in node})
        view.selection_sequence = sequence

    def respond(self, index, origin, data, *, present=False):
        # The workbench serializes view changes with project and snapshot changes.
        project = index.identity["id"]
        if data.get("project") != project:
            raise QueryError(409, "The workbench is displaying a different project.")
        now = monotonic()
        views = self.active(project, now)
        action = "present" if present else data.get("action")
        if action == "connect":
            if len(self.views) >= self.max_views:
                raise QueryError(429, "Too many active canvas sessions.")
            token = uuid4().hex
            self.views[token] = View(project, now + self.lifetime)
            return {"view": token}

        token = data.get("view")
        view = views.get(token) if isinstance(token, str) else None
        if view is None:
            raise QueryError(404, "The canvas session is unavailable. Use the evidence link or reconnect the canvas.")
        if action == "close":
            del self.views[token]
            return {}
        if action == "selection":
            self.update_selection(index, view, data)
            return {}
        if action == "poll":
            after = data.get("after", 0)
            if type(after) is not int or after < 0:
                raise QueryError(400, "Invalid canvas cursor.")
            view.expires = now + self.lifetime
            return {"sequence": view.sequence,
                    "presentation": view.presentation if view.sequence > after else None}
        if action != "present":
            raise QueryError(400, "Unknown canvas action.")

        revision = data.get("revision")
        if revision != index.identity["revision"]:
            raise QueryError(409, "The graph changed. Resolve the reference again before showing it.")
        allowed = ("id", "line", "direction", "kind", "qualified", "path", "relation", "depth")
        params = {key: [str(data[key])] for key in allowed if key in data and data[key] is not None}
        params.update(project=[project], revision=[revision])
        view.presentation = evidence_presentation(index, origin, params)
        view.sequence += 1
        reference = view.presentation["reference"]
        return {"sequence": view.sequence, "open": reference["open"], "node": reference["id"],
                "edges": len(view.presentation["edges"]), "truncated": view.presentation["truncated"]}

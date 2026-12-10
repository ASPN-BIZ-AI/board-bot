"""Read and update a GitHub Projects (v2) board."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterator

from .client import GitHubClient, GraphQLError
from .schedule import Row

_PROJECT = """
query($org: String!, $number: Int!) {
  organization(login: $org) {
    projectV2(number: $number) {
      id
      fields(first: 100) {
        nodes {
          ... on ProjectV2FieldCommon { id name }
          ... on ProjectV2SingleSelectField { options { id name color description } }
          ... on ProjectV2IterationField {
            configuration { iterations { id title } completedIterations { id title } }
          }
        }
      }
    }
  }
}"""

# Cheap pass over every item: just enough to tell whether it needs a closer look.
_SCAN = """
query($id: ID!, $after: String, $imported: String!, $owner: String!, $week: String!) {
  node(id: $id) {
    ... on ProjectV2 {
      items(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          type
          imported: fieldValueByName(name: $imported) {
            ... on ProjectV2ItemFieldTextValue { text }
          }
          owner: fieldValueByName(name: $owner) {
            ... on ProjectV2ItemFieldSingleSelectValue { name }
          }
          week: fieldValueByName(name: $week) {
            ... on ProjectV2ItemFieldIterationValue { title }
          }
          content { ... on Issue { assignees { totalCount } } }
        }
      }
    }
  }
}"""

_DETAIL = """
query($ids: [ID!]!) {
  nodes(ids: $ids) {
    ... on ProjectV2Item {
      id
      type
      content {
        ... on DraftIssue { id updatedAt creator { login } assignees(first: 10) { nodes { login } } }
        ... on Issue { id updatedAt author { login } repository { name owner { login } }
                       assignees(first: 10) { nodes { login } } }
      }
      fieldValues(first: 50) {
        nodes {
          ... on ProjectV2ItemFieldSingleSelectValue {
            name
            field { ... on ProjectV2FieldCommon { name } }
          }
          ... on ProjectV2ItemFieldIterationValue {
            name: title
            field { ... on ProjectV2FieldCommon { name } }
          }
          ... on ProjectV2ItemFieldTextValue {
            text
            field { ... on ProjectV2FieldCommon { name } }
          }
        }
      }
    }
  }
}"""

_SET_SINGLE_SELECT = """
mutation($input: UpdateProjectV2ItemFieldValueInput!) {
  updateProjectV2ItemFieldValue(input: $input) { projectV2Item { id } }
}"""

# Also used to rename drafts: the input takes any of title / body / assigneeIds.
_SET_DRAFT_ASSIGNEES = """
mutation($input: UpdateProjectV2DraftIssueInput!) {
  updateProjectV2DraftIssue(input: $input) { draftIssue { id } }
}"""

_CONVERT = """
mutation($input: ConvertProjectV2DraftIssueItemToIssueInput!) {
  convertProjectV2DraftIssueItemToIssue(input: $input) {
    item { content { ... on Issue { id url assignees(first: 10) { nodes { login } } } } }
  }
}"""

_TRANSFER = """
mutation($input: TransferIssueInput!) { transferIssue(input: $input) { issue { id } } }"""

_ADD_ASSIGNEES = """
mutation($input: AddAssigneesToAssignableInput!) {
  addAssigneesToAssignable(input: $input) { clientMutationId }
}"""

_SCHEDULE = """
query($id: ID!, $after: String) {
  node(id: $id) {
    ... on ProjectV2 {
      items(first: 100, after: $after) {
        pageInfo { hasNextPage endCursor }
        nodes {
          id
          type
          content {
            ... on DraftIssue { id title updatedAt }
            ... on Issue { id title updatedAt closed repository { name } }
          }
          %s
        }
      }
    }
  }
}"""

_FIELD_VALUE = """
          %s: fieldValueByName(name: %s) {
            ... on ProjectV2ItemFieldSingleSelectValue { name }
            ... on ProjectV2ItemFieldDateValue { date }
            ... on ProjectV2ItemFieldNumberValue { number }
            ... on ProjectV2ItemFieldTextValue { text }
            ... on ProjectV2ItemFieldIterationValue { name: title }
            ... on ProjectV2ItemIssueFieldValue { issueFieldValue { ... on IssueFieldDateValue { date: value } } }
          }"""

_ISSUE_FIELDS = """
query($org: String!) {
  organization(login: $org) {
    issueFields(first: 50) { nodes { ... on IssueFieldDate { id name } } }
  }
}"""

_SET_ISSUE_FIELDS = """
mutation($input: SetIssueFieldValueInput!) { setIssueFieldValue(input: $input) { clientMutationId } }"""

_CLOSE_ISSUE = """
mutation($input: CloseIssueInput!) { closeIssue(input: $input) { clientMutationId } }"""

_CREATE_ISSUE = """
mutation($input: CreateIssueInput!) { createIssue(input: $input) { issue { id } } }"""

_UPDATE_ISSUE = """
mutation($input: UpdateIssueInput!) { updateIssue(input: $input) { clientMutationId } }"""

_ADD_TO_PROJECT = """
mutation($input: AddProjectV2ItemByIdInput!) { addProjectV2ItemById(input: $input) { item { id } } }"""

_SET_VALUE = _SET_SINGLE_SELECT

_UPDATE_DRAFT = _SET_DRAFT_ASSIGNEES  # UpdateProjectV2DraftIssueInput takes title, body or assignees

_UPDATE_FIELD = """
mutation($input: UpdateProjectV2FieldInput!) {
  updateProjectV2Field(input: $input) {
    projectV2Field { ... on ProjectV2SingleSelectField { id options { id name color description } } }
  }
}"""

_ADD_DRAFT = """
mutation($input: AddProjectV2DraftIssueInput!) {
  addProjectV2DraftIssue(input: $input) { projectItem { id content { ... on DraftIssue { id } } } }
}"""

_CREATE_FIELD = """
mutation($input: CreateProjectV2FieldInput!) {
  createProjectV2Field(input: $input) {
    projectV2Field { ... on ProjectV2SingleSelectField { id name options { id name color description } } }
  }
}"""

_VIEWS = """
query($id: ID!) { node(id: $id) { ... on ProjectV2 { views(first: 100) { nodes { id name
  fields(first: 50) { nodes { ... on ProjectV2FieldCommon { id } } } } } } } }"""

_CREATE_VIEW = """
mutation($input: CreateProjectV2ViewInput!) { createProjectV2View(input: $input) { projectV2View { id } } }"""

_UPDATE_VIEW = """
mutation($input: UpdateProjectV2ViewInput!) { updateProjectV2View(input: $input) { projectV2View { id } } }"""

_CLEAR_VALUE = """
mutation($input: ClearProjectV2ItemFieldValueInput!) {
  clearProjectV2ItemFieldValue(input: $input) { projectV2Item { id } }
}"""

_DELETE_ITEM = """
mutation($input: DeleteProjectV2ItemInput!) {
  deleteProjectV2Item(input: $input) { deletedItemId }
}"""

_USER = "query($login: String!) { user(login: $login) { id } }"
_REPOSITORY = """
query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { id } }"""

DRAFT = "DRAFT_ISSUE"
ISSUE = "ISSUE"


@dataclass(frozen=True)
class Item:
    id: str
    kind: str
    content_id: str
    updated_at: datetime | None
    assignees: frozenset[str]
    values: dict[str, str] = field(default_factory=dict)
    creator: str | None = None      # who made the draft
    author: str | None = None       # who opened the issue
    repository: str | None = None   # the issue's repository (name)
    repository_owner: str | None = None


@dataclass(frozen=True)
class ConvertedIssue:
    id: str
    url: str
    assignees: frozenset[str]


def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def _logins(connection: dict) -> frozenset[str]:
    return frozenset(node["login"] for node in connection["nodes"])


class Board:
    def __init__(self, client: GitHubClient, organization: str, number: int) -> None:
        self._client = client
        self.organization = organization
        data = client.execute(_PROJECT, org=organization, number=number)
        project = data["organization"]["projectV2"]
        self.id: str = project["id"]
        self._fields = {f["name"]: f for f in project["fields"]["nodes"] if f}
        self._users: dict[str, str] = {}
        self._repositories: dict[str, str] = {}
        self._issue_fields: dict[str, str] | None = None

    @property
    def field_names(self) -> list[str]:
        return list(self._fields)

    def field(self, name: str) -> dict:
        return self._fields.get(name, {})

    def iterations(self, field_name: str) -> dict[str, str]:
        """Iteration id by title, past and upcoming."""
        config = self._fields.get(field_name, {}).get("configuration") or {}
        return {it["title"]: it["id"]
                for it in (config.get("iterations") or []) + (config.get("completedIterations") or [])}

    def option_id(self, field_name: str, option: str) -> str | None:
        options = self._fields.get(field_name, {}).get("options", [])
        return next((o["id"] for o in options if o["name"] == option), None)

    # -- reading ---------------------------------------------------------

    def scan(self, imported_field: str, backfill: int = 0, *, bars: bool = False,
             bar_marker: str = "wbs:", owner_field: str = "작성자", week_field: str = "주차") -> list[str]:
        """Return ids of items that may need work: new drafts, unassigned issues, weekly issues
        without 작성자 (opened straight in a repository instead of as a draft) and, up to
        ``backfill`` of them, older drafts (imported cards and roadmap bars) still to become issues."""
        ids: list[str] = []
        older: list[str] = []
        for node in self._paginate(imported_field, owner_field, week_field):
            if text := (node.get("imported") or {}).get("text"):
                if node["type"] == DRAFT and len(older) < backfill and (bars or not text.startswith(bar_marker)):
                    older.append(node["id"])
                continue
            if node["type"] == DRAFT:
                ids.append(node["id"])
            elif node["type"] == ISSUE:
                assignees = (node.get("content") or {}).get("assignees") or {}
                unowned = not (node.get("owner") or {}).get("name") and (node.get("week") or {}).get("title")
                if not assignees.get("totalCount") or unowned:
                    ids.append(node["id"])
        return ids + older

    def items(self, ids: list[str], batch: int = 50) -> Iterator[Item]:
        for start in range(0, len(ids), batch):
            data = self._client.execute(_DETAIL, ids=ids[start:start + batch])
            for node in data["nodes"]:
                if node and node.get("content"):
                    yield self._to_item(node)

    def _paginate(self, imported_field: str, owner_field: str, week_field: str) -> Iterator[dict]:
        cursor = None
        while True:
            data = self._client.execute(_SCAN, id=self.id, after=cursor, imported=imported_field,
                                        owner=owner_field, week=week_field)
            page = data["node"]["items"]
            yield from filter(None, page["nodes"])
            if not page["pageInfo"]["hasNextPage"]:
                return
            cursor = page["pageInfo"]["endCursor"]

    @staticmethod
    def _to_item(node: dict) -> Item:
        content = node["content"]
        values = {}
        for value in node["fieldValues"]["nodes"]:
            if value and value.get("field"):
                values[value["field"]["name"]] = value.get("name", value.get("text"))
        return Item(
            id=node["id"],
            kind=node["type"],
            content_id=content["id"],
            updated_at=_parse_time(content.get("updatedAt")),
            assignees=_logins(content["assignees"]),
            values=values,
            creator=((content.get("creator") or {}).get("login")),
            author=((content.get("author") or {}).get("login")),
            repository=((content.get("repository") or {}).get("name")),
            repository_owner=(((content.get("repository") or {}).get("owner") or {}).get("login")),
        )

    def add_options(self, field_name: str, new: list[tuple[str, str]]) -> None:
        """Append options (name, colour) to a single-select field, keeping existing option ids."""
        current = self._fields[field_name]
        payload = [{"id": o["id"], "name": o["name"], "color": o.get("color") or "GRAY",
                    "description": o.get("description") or ""} for o in current.get("options", [])]
        payload += [{"name": name, "color": color, "description": ""} for name, color in new]
        data = self._client.execute(_UPDATE_FIELD, input={"fieldId": current["id"], "singleSelectOptions": payload})
        updated = data["updateProjectV2Field"]["projectV2Field"]
        before = {o["id"] for o in current.get("options", [])}
        if not before <= {o["id"] for o in updated["options"]}:
            raise RuntimeError("option ids changed while adding options")
        current["options"] = updated["options"]

    def replace_options(self, field_name: str, payload: list[dict]) -> None:
        """Set a single-select field's options in order. Entries with an ``id`` keep it (and the
        values that use it); options left out are removed, clearing them from cards."""
        current = self._fields[field_name]
        data = self._client.execute(_UPDATE_FIELD, input={"fieldId": current["id"], "singleSelectOptions": payload})
        updated = data["updateProjectV2Field"]["projectV2Field"]
        kept = {p["id"] for p in payload if p.get("id")}
        if not kept <= {o["id"] for o in updated["options"]}:
            raise RuntimeError("option ids changed while replacing options")
        current["options"] = updated["options"]

    def options(self, field_name: str) -> list[tuple[str, str | None]]:
        return [(o["name"], o.get("description"))
                for o in self._fields.get(field_name, {}).get("options", [])]

    def rows(self, field_names: list[str]) -> Iterator[Row]:
        """Every item with the given field values, read in one light pass."""
        aliases = {f"f{index}": name for index, name in enumerate(field_names)}
        selection = "".join(_FIELD_VALUE % (alias, json.dumps(name, ensure_ascii=False))
                            for alias, name in aliases.items())
        query = _SCHEDULE % selection
        cursor = None
        while True:
            page = self._client.execute(query, id=self.id, after=cursor)["node"]["items"]
            for node in filter(None, page["nodes"]):
                content = node.get("content") or {}
                values = {}
                for alias, name in aliases.items():
                    value = node.get(alias) or {}
                    if "issueFieldValue" in value:   # organisation issue field shown on the board
                        value = value["issueFieldValue"] or {}
                    found = next((value[k] for k in ("name", "date", "number", "text") if k in value), None)
                    if found is not None:
                        values[name] = found
                yield Row(node["id"], content.get("title") or "",
                          _parse_time(content.get("updatedAt")), values, content.get("id") or "",
                          kind=node.get("type") or "", closed=bool(content.get("closed")),
                          repository=(content.get("repository") or {}).get("name", ""))
            if not page["pageInfo"]["hasNextPage"]:
                return
            cursor = page["pageInfo"]["endCursor"]

    # -- writing ---------------------------------------------------------

    def add_draft(self, title: str, body: str = "", assignees: frozenset[str] = frozenset()) -> tuple[str, str]:
        """Create a draft item; returns (item id, draft id)."""
        data = self._client.execute(_ADD_DRAFT, input={
            "projectId": self.id, "title": title, "body": body,
            "assigneeIds": [self.user_id(login) for login in sorted(assignees)],
        })
        item = data["addProjectV2DraftIssue"]["projectItem"]
        return item["id"], item["content"]["id"]

    def update_draft(self, draft_id: str, *, title: str | None = None, body: str | None = None,
                     assignees: frozenset[str] | None = None) -> None:
        payload: dict = {"draftIssueId": draft_id}
        if title is not None:
            payload["title"] = title
        if body is not None:
            payload["body"] = body
        if assignees is not None:
            payload["assigneeIds"] = [self.user_id(login) for login in sorted(assignees)]
        self._client.execute(_UPDATE_DRAFT, input=payload)

    def create_single_select(self, name: str, options: list[dict]) -> None:
        data = self._client.execute(_CREATE_FIELD, input={
            "projectId": self.id, "dataType": "SINGLE_SELECT", "name": name, "singleSelectOptions": options})
        created = data["createProjectV2Field"]["projectV2Field"]
        self._fields[created["name"]] = created

    def _view(self, name: str) -> dict | None:
        views = self._client.execute(_VIEWS, id=self.id)["node"]["views"]["nodes"]
        return next((v for v in views if v and v["name"] == name), None)

    def view(self, name: str) -> str | None:
        found = self._view(name)
        return found["id"] if found else None

    def view_field_ids(self, name: str) -> list[str] | None:
        found = self._view(name)
        return [f["id"] for f in found["fields"]["nodes"] if f and f.get("id")] if found else None

    def create_view(self, name: str, filter: str, visible: list[str] | None = None) -> str:
        """Add a board view; a new view's filter and fields are set with a follow-up update."""
        view_id = self._client.execute(_CREATE_VIEW, input={
            "projectId": self.id, "name": name, "layout": "BOARD_LAYOUT"})["createProjectV2View"]["projectV2View"]["id"]
        self.update_view(view_id, filter=filter, visible=visible)
        return view_id

    def update_view(self, view_id: str, *, name: str | None = None, filter: str | None = None,
                    visible: list[str] | None = None) -> None:
        payload: dict = {"viewId": view_id}
        if name is not None:
            payload["name"] = name
        if filter is not None:
            payload["filter"] = filter
        if visible:
            payload["configuration"] = {"visibleFieldIds": visible}
        self._client.execute(_UPDATE_VIEW, input=payload)

    def clear_value(self, item_id: str, field_name: str) -> None:
        self._client.execute(_CLEAR_VALUE, input={
            "projectId": self.id, "itemId": item_id, "fieldId": self._fields[field_name]["id"]})

    def delete_item(self, item_id: str) -> None:
        self._client.execute(_DELETE_ITEM, input={"projectId": self.id, "itemId": item_id})

    def set_text(self, item_id: str, field_name: str, value: str) -> None:
        self._client.execute(_SET_VALUE, input={
            "projectId": self.id,
            "itemId": item_id,
            "fieldId": self._fields[field_name]["id"],
            "value": {"text": value},
        })

    def set_values(self, item_id: str, values: list[tuple[str, dict]]) -> None:
        """Set several field values on one item in a single request."""
        if not values:
            return
        definitions, operations, variables = [], [], {}
        for index, (field_name, value) in enumerate(values):
            variables[f"v{index}"] = {"projectId": self.id, "itemId": item_id,
                                      "fieldId": self._fields[field_name]["id"], "value": value}
            definitions.append(f"$v{index}: UpdateProjectV2ItemFieldValueInput!")
            operations.append(f"f{index}: updateProjectV2ItemFieldValue(input: $v{index}) {{ projectV2Item {{ id }} }}")
        self._client.execute("mutation(" + ", ".join(definitions) + ") { " + " ".join(operations) + " }",
                             **variables)

    def set_values_many(self, updates: list[tuple[str, list[tuple[str, dict]]]]) -> None:
        """Set field values on several items in a single request: [(item id, [(field, value)])]."""
        definitions, operations, variables = [], [], {}
        index = 0
        for item_id, values in updates:
            for field_name, value in values:
                variables[f"v{index}"] = {"projectId": self.id, "itemId": item_id,
                                          "fieldId": self._fields[field_name]["id"], "value": value}
                definitions.append(f"$v{index}: UpdateProjectV2ItemFieldValueInput!")
                operations.append(f"f{index}: updateProjectV2ItemFieldValue(input: $v{index}) {{ projectV2Item {{ id }} }}")
                index += 1
        if operations:
            self._client.execute("mutation(" + ", ".join(definitions) + ") { " + " ".join(operations) + " }",
                                 **variables)

    def option_value(self, field_name: str, option: str) -> dict:
        return {"singleSelectOptionId": self.option_id(field_name, option)}

    def set_number(self, item_id: str, field_name: str, value: float) -> None:
        self._client.execute(_SET_VALUE, input={
            "projectId": self.id,
            "itemId": item_id,
            "fieldId": self._fields[field_name]["id"],
            "value": {"number": value},
        })

    def set_date(self, item_id: str, field_name: str, value: str) -> None:
        self._client.execute(_SET_VALUE, input={
            "projectId": self.id,
            "itemId": item_id,
            "fieldId": self._fields[field_name]["id"],
            "value": {"date": value},
        })


    def set_single_select(self, item_id: str, field_name: str, option: str) -> None:
        self._client.execute(_SET_SINGLE_SELECT, input={
            "projectId": self.id,
            "itemId": item_id,
            "fieldId": self._fields[field_name]["id"],
            "value": {"singleSelectOptionId": self.option_id(field_name, option)},
        })

    def set_draft_assignees(self, draft_id: str, logins: frozenset[str]) -> None:
        self._client.execute(_SET_DRAFT_ASSIGNEES, input={
            "draftIssueId": draft_id,
            "assigneeIds": [self.user_id(login) for login in sorted(logins)],
        })

    def convert(self, item_id: str, repository: str) -> ConvertedIssue:
        data = self._client.execute(_CONVERT, input={
            "itemId": item_id,
            "repositoryId": self.repository_id(repository),
        })
        issue = data["convertProjectV2DraftIssueItemToIssue"]["item"]["content"]
        return ConvertedIssue(issue["id"], issue["url"], _logins(issue["assignees"]))

    def transfer_issue(self, issue_id: str, repository: str) -> None:
        """Move an issue to another repository of the organisation; its board item and values stay."""
        self._client.execute(_TRANSFER, input={"issueId": issue_id,
                                               "repositoryId": self.repository_id(repository)})

    def add_assignees(self, assignable_id: str, logins: frozenset[str]) -> None:
        self._client.execute(_ADD_ASSIGNEES, input={
            "assignableId": assignable_id,
            "assigneeIds": [self.user_id(login) for login in sorted(logins)],
        })

    # -- issues ----------------------------------------------------------

    def issue_field_id(self, name: str) -> str | None:
        if self._issue_fields is None:
            data = self._client.execute(_ISSUE_FIELDS, org=self.organization)
            self._issue_fields = {f["name"]: f["id"] for f in data["organization"]["issueFields"]["nodes"] if f and f.get("id")}
        return self._issue_fields.get(name)

    def set_issue_dates(self, issue_id: str, dates: dict[str, str]) -> None:
        """Set organisation issue date fields (by name) on an issue in one request."""
        values = [{"fieldId": self.issue_field_id(name), "dateValue": value} for name, value in dates.items()]
        if any(v["fieldId"] is None for v in values):
            raise GraphQLError(f"issue field missing: {sorted(dates)}")
        self._client.execute(_SET_ISSUE_FIELDS, input={"issueId": issue_id, "issueFields": values})

    def close_issue(self, issue_id: str) -> None:
        self._client.execute(_CLOSE_ISSUE, input={"issueId": issue_id, "stateReason": "COMPLETED"})

    def create_issue(self, repository: str, title: str, body: str,
                     assignees: frozenset[str] = frozenset()) -> tuple[str, str]:
        """Open an issue and put it on the board; returns (item id, issue id)."""
        data = self._client.execute(_CREATE_ISSUE, input={
            "repositoryId": self.repository_id(repository), "title": title, "body": body,
            "assigneeIds": [self.user_id(login) for login in sorted(assignees)],
        })
        issue_id = data["createIssue"]["issue"]["id"]
        item = self._client.execute(_ADD_TO_PROJECT, input={"projectId": self.id, "contentId": issue_id})
        return item["addProjectV2ItemById"]["item"]["id"], issue_id

    def update_issue(self, issue_id: str, *, title: str | None = None, body: str | None = None,
                     assignees: frozenset[str] | None = None) -> None:
        payload: dict = {"id": issue_id}
        if title is not None:
            payload["title"] = title
        if body is not None:
            payload["body"] = body
        if assignees is not None:
            payload["assigneeIds"] = [self.user_id(login) for login in sorted(assignees)]
        self._client.execute(_UPDATE_ISSUE, input=payload)

    def user_id(self, login: str) -> str:
        if login not in self._users:
            self._users[login] = self._client.execute(_USER, login=login)["user"]["id"]
        return self._users[login]

    def repository_id(self, name: str) -> str:
        if name not in self._repositories:
            data = self._client.execute(_REPOSITORY, owner=self.organization, name=name)
            self._repositories[name] = data["repository"]["id"]
        return self._repositories[name]

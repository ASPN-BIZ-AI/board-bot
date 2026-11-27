"""Read and update a GitHub Projects (v2) board."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterator

from .client import GitHubClient

_PROJECT = """
query($org: String!, $number: Int!) {
  organization(login: $org) {
    projectV2(number: $number) {
      id
      fields(first: 100) {
        nodes {
          ... on ProjectV2FieldCommon { id name }
          ... on ProjectV2SingleSelectField { options { id name } }
        }
      }
    }
  }
}"""

# Cheap pass over every item: just enough to tell whether it needs a closer look.
_SCAN = """
query($id: ID!, $after: String, $imported: String!) {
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
        ... on DraftIssue { id updatedAt assignees(first: 10) { nodes { login } } }
        ... on Issue { id updatedAt assignees(first: 10) { nodes { login } } }
      }
      fieldValues(first: 50) {
        nodes {
          ... on ProjectV2ItemFieldSingleSelectValue {
            name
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

_ADD_ASSIGNEES = """
mutation($input: AddAssigneesToAssignableInput!) {
  addAssigneesToAssignable(input: $input) { clientMutationId }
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

    @property
    def field_names(self) -> list[str]:
        return list(self._fields)

    def option_id(self, field_name: str, option: str) -> str | None:
        options = self._fields.get(field_name, {}).get("options", [])
        return next((o["id"] for o in options if o["name"] == option), None)

    # -- reading ---------------------------------------------------------

    def scan(self, imported_field: str) -> list[str]:
        """Return ids of items that may need work (new drafts, unassigned issues)."""
        ids: list[str] = []
        for node in self._paginate(imported_field):
            if (node.get("imported") or {}).get("text"):
                continue
            if node["type"] == DRAFT:
                ids.append(node["id"])
            elif node["type"] == ISSUE:
                assignees = (node.get("content") or {}).get("assignees") or {}
                if not assignees.get("totalCount"):
                    ids.append(node["id"])
        return ids

    def items(self, ids: list[str], batch: int = 50) -> Iterator[Item]:
        for start in range(0, len(ids), batch):
            data = self._client.execute(_DETAIL, ids=ids[start:start + batch])
            for node in data["nodes"]:
                if node and node.get("content"):
                    yield self._to_item(node)

    def _paginate(self, imported_field: str) -> Iterator[dict]:
        cursor = None
        while True:
            data = self._client.execute(_SCAN, id=self.id, after=cursor, imported=imported_field)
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
        )

    # -- writing ---------------------------------------------------------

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

    def add_assignees(self, assignable_id: str, logins: frozenset[str]) -> None:
        self._client.execute(_ADD_ASSIGNEES, input={
            "assignableId": assignable_id,
            "assigneeIds": [self.user_id(login) for login in sorted(logins)],
        })

    def user_id(self, login: str) -> str:
        if login not in self._users:
            self._users[login] = self._client.execute(_USER, login=login)["user"]["id"]
        return self._users[login]

    def repository_id(self, name: str) -> str:
        if name not in self._repositories:
            data = self._client.execute(_REPOSITORY, owner=self.organization, name=name)
            self._repositories[name] = data["repository"]["id"]
        return self._repositories[name]

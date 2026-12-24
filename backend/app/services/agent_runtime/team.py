"""TEAM.md 解析与团队编排（流水线角色顺序、共享黑板与审核回退）。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

_VALID_MODES = ("auto", "lite", "feedback")
_FAIL_RE = re.compile(
    r"(不通过|未通过|未达标|失败|打回|需修改|需返工|FAIL(?:ED)?\b|REJECTED\b|"
    r"\"confirmed\"\s*:\s*false|\"passed\"\s*:\s*false)",
    re.IGNORECASE,
)
_PASS_RE = re.compile(r"(审核通过|测试通过|通过|PASS\b|LGTM)", re.IGNORECASE)


@dataclass
class TeamRole:
    name: str
    prompt: str = ""
    description: str = ""


@dataclass
class TeamDefinition:
    name: str = ""
    description: str = ""
    body: str = ""
    mode: str = "feedback"
    leader: str = ""
    roles: list[TeamRole] = field(default_factory=list)
    review_role: str = ""
    dev_role: str = ""
    max_loops: int = 2

    def role_index(self, name: str) -> int:
        for idx, role in enumerate(self.roles):
            if role.name == name:
                return idx
        return -1


def _split_frontmatter(text: str) -> tuple[str, str]:
    lines = text.replace("\ufeff", "").split("\n")
    if not lines or lines[0].strip() != "---":
        return "", text.strip()
    end = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end = idx
            break
    if end is None:
        return "", text.strip()
    return "\n".join(lines[1:end]), "\n".join(lines[end + 1 :]).strip()


def _parse_team_frontmatter(raw: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    lines = raw.split("\n")
    current_list: str | None = None
    current_item: dict[str, str] | None = None
    for line in lines:
        if not line.strip() or line.strip().startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent == 0 and ":" in stripped:
            key, _, value = stripped.partition(":")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            current_item = None
            if value:
                data[key] = value
                current_list = None
            else:
                current_list = key
                data.setdefault(key, [])
            continue
        if current_list is None:
            continue
        if stripped.startswith("- "):
            rest = stripped[2:].strip()
            if ":" in rest and current_list == "members":
                item_key, _, item_val = rest.partition(":")
                current_item = {item_key.strip(): item_val.strip().strip('"').strip("'")}
                data[current_list].append(current_item)
            else:
                current_item = None
                data[current_list].append(rest.strip('"').strip("'"))
            continue
        if current_item is not None and ":" in stripped:
            item_key, _, item_val = stripped.partition(":")
            current_item[item_key.strip()] = item_val.strip().strip('"').strip("'")
    return data


def _role_prompt_from_files(files: dict[str, bytes], role_name: str) -> str:
    candidates = [
        f"agents/{role_name}/PROMPT.md",
        f"agents/{role_name}/prompt.md",
        f"agents/{role_name}.md",
    ]
    raw = None
    for candidate in candidates:
        if candidate in files:
            raw = files[candidate]
            break
    if raw is None:
        return ""
    text = raw.decode("utf-8", errors="replace")
    _, body = _split_frontmatter(text)
    return body.strip()


def parse_team_definition(cap_or_files: Any) -> TeamDefinition:
    """解析能力包内 TEAM.md 与 agents/<角色>/PROMPT.md。"""
    if isinstance(cap_or_files, dict):
        files = cap_or_files
    else:
        from app.services.capabilities import read_capability_files

        try:
            files = read_capability_files(cap_or_files) or {}
        except Exception:  # noqa: BLE001
            files = {}
    raw = files.get("TEAM.md") or files.get("team.md")
    if not raw:
        return TeamDefinition()
    text = raw.decode("utf-8", errors="replace")
    frontmatter, body = _split_frontmatter(text)
    meta = _parse_team_frontmatter(frontmatter)
    mode = str(meta.get("pipeline_mode") or "feedback").strip().lower()
    if mode not in _VALID_MODES:
        mode = "feedback"
    members = meta.get("members") if isinstance(meta.get("members"), list) else []
    member_info: dict[str, str] = {}
    for item in members:
        if isinstance(item, dict) and item.get("name"):
            member_info[str(item["name"])] = str(
                item.get("role") or item.get("description") or ""
            )
    role_names: list[str] = []
    pipeline_roles = (
        meta.get("pipeline_roles") if isinstance(meta.get("pipeline_roles"), list) else []
    )
    for name in pipeline_roles:
        if isinstance(name, str) and name.strip() and name.strip() not in role_names:
            role_names.append(name.strip())
    for name in member_info:
        if name not in role_names:
            role_names.append(name)
    if not role_names:
        prefix = "agents/"
        for path in sorted(files):
            if not path.startswith(prefix):
                continue
            if path.endswith("/PROMPT.md"):
                name = path[len(prefix) : -len("/PROMPT.md")]
            elif path.endswith(".md") and path.count("/") == 1:
                name = path[len(prefix) : -len(".md")]
            else:
                continue
            if name and name not in role_names:
                role_names.append(name)
    roles: list[TeamRole] = []
    for name in role_names:
        prompt = _role_prompt_from_files(files, name)
        description = member_info.get(name, "")
        if not prompt:
            prompt = f"你是团队角色「{name}」。{description}".strip()
        roles.append(TeamRole(name=name, prompt=prompt, description=description))
    review_role = ""
    dev_role = ""
    for role in roles:
        lowered = role.name.lower()
        if not review_role and any(
            token in lowered for token in ("审核", "测试", "review", "test", "qa")
        ):
            review_role = role.name
        if not dev_role and any(
            token in lowered for token in ("开发", "代码", "工程师", "dev", "implementation")
        ) and role.name != review_role:
            dev_role = role.name
    if not dev_role and roles:
        dev_role = roles[-1].name
    return TeamDefinition(
        name=str(meta.get("name") or ""),
        description=str(meta.get("description") or ""),
        body=body,
        mode=mode,
        leader=str(meta.get("leader") or ""),
        roles=roles,
        review_role=review_role,
        dev_role=dev_role,
    )


def is_review_failure(output: str) -> bool:
    text = (output or "").strip()
    if not text:
        return False
    if _FAIL_RE.search(text):
        return True
    if _PASS_RE.search(text):
        return False
    return False


class TeamOrchestrator:
    """团队流水线编排器：负责角色顺序、上下文隔离与反馈回退。"""

    def __init__(self, definition: TeamDefinition, max_loops: int = 2) -> None:
        self.definition = definition
        self.max_loops = max(0, int(max_loops))

    @property
    def roles(self) -> list[TeamRole]:
        return list(self.definition.roles)

    def build_messages(
        self,
        role: TeamRole,
        task: str,
        *,
        blackboard: list[dict[str, Any]] | None = None,
        extra_feedback: str = "",
        system_static: str = "",
        system_dynamic: str = "",
    ) -> list[dict[str, str]]:
        parts = [role.prompt.strip()]
        if system_static.strip():
            parts.append(system_static.strip())
        if system_dynamic.strip():
            parts.append(system_dynamic.strip())
        system = "\n\n".join(part for part in parts if part)
        board_lines: list[str] = []
        for entry in blackboard or []:
            name = str(entry.get("role") or "")
            output = str(entry.get("output") or "").strip()
            if not output:
                continue
            board_lines.append(f"### {name}\n{output[:1500]}")
        board_text = "\n\n".join(board_lines) or "（暂无）"
        user_parts = [f"任务：{task}"]
        if self.definition.body.strip():
            user_parts.append(f"团队规范：\n{self.definition.body.strip()[:2000]}")
        user_parts.append(f"共享黑板（上游阶段产出摘要）：\n{board_text}")
        if extra_feedback.strip():
            user_parts.append(f"审核反馈（请修复后重新交付）：\n{extra_feedback.strip()[:2000]}")
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ]

    def review_failed(self, role_name: str, output: str) -> bool:
        if not self.definition.review_role or role_name != self.definition.review_role:
            return False
        return is_review_failure(output)

    def should_rollback(self, role_name: str, output: str, cycle: int) -> bool:
        return (
            self.review_failed(role_name, output)
            and cycle < self.max_loops
            and self.definition.role_index(self.definition.dev_role) >= 0
        )

    @staticmethod
    def parse_eval_json(content: str) -> dict[str, Any]:
        raw = (content or "").strip()
        candidates = [raw]
        fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
        if fence:
            candidates.insert(0, fence.group(1))
        brace = re.search(r"\{.*\}", raw, re.DOTALL)
        if brace:
            candidates.append(brace.group(0))
        for candidate in candidates:
            try:
                data = json.loads(candidate)
            except (TypeError, ValueError):
                continue
            if isinstance(data, dict):
                return data
        return {}

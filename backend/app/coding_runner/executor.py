"""编程工具执行器：文件/编辑/补丁/搜索/诊断/Git/终端，所有路径限制在工作区内。"""

from __future__ import annotations

import ast
import asyncio
import difflib
import json
import os
import re
import shutil
import time
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlparse

WORKSPACE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".tox", ".mypy_cache"}
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_OUTPUT_CHARS = 20000
MAX_READ_LINES = 2000
ALLOWED_TOOLS = {
    "file",
    "edit",
    "patch",
    "grep",
    "glob",
    "code_search",
    "repo_map",
    "code_diagnostics",
    "git",
    "terminal",
}
DEFAULT_ALLOWED_REPO_HOSTS = ("github.com", "gitlab.com", "192.168.31.8")


class PathViolation(ValueError):
    pass


def allowed_repo_hosts() -> set[str]:
    raw = os.environ.get("CODING_ALLOWED_REPO_HOSTS") or ",".join(DEFAULT_ALLOWED_REPO_HOSTS)
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def ensure_workspace(root: Path | str, workspace_id: str) -> Path:
    wid = str(workspace_id or "").strip()
    if not WORKSPACE_ID_RE.match(wid):
        raise PathViolation(f"非法工作区 ID：{workspace_id!r}")
    base = Path(root).resolve()
    path = (base / wid).resolve()
    if path != base and base not in path.parents:
        raise PathViolation("工作区路径越界")
    path.mkdir(parents=True, exist_ok=True)
    return path


def resolve_in_workspace(workspace: Path, rel_path: str | None, *, default: str = ".") -> Path:
    raw = str(rel_path if rel_path not in (None, "") else default).strip()
    if "\x00" in raw:
        raise PathViolation("路径包含非法字符")
    normalized = raw.replace("\\", "/")
    pure = PurePosixPath(normalized)
    if pure.is_absolute() or re.match(r"^[A-Za-z]:", normalized):
        raise PathViolation(f"禁止访问绝对路径：{raw}")
    if any(part == ".." for part in pure.parts):
        raise PathViolation(f"禁止路径穿越：{raw}")
    root = workspace.resolve()
    candidate = (root / Path(*pure.parts)).resolve(strict=False)
    if candidate != root and root not in candidate.parents:
        raise PathViolation(f"路径越界：{raw}")
    return candidate


def _clip(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"


def _read_text(path: Path) -> str:
    if not path.exists():
        raise FileNotFoundError(f"文件不存在：{path.name}")
    if path.is_dir():
        raise IsADirectoryError(f"目标是目录：{path.name}")
    size = path.stat().st_size
    if size > MAX_FILE_BYTES:
        raise ValueError(f"文件过大（{size} 字节），超过读取上限")
    data = path.read_bytes()
    for encoding in ("utf-8", "gbk", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _tool_file(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    operation = str(args.get("operation") or args.get("action") or "read").lower()
    path = resolve_in_workspace(workspace, args.get("path"))
    if operation in ("read", "cat", "view"):
        content = _read_text(path)
        lines = content.splitlines()
        try:
            offset = max(0, int(args.get("offset") or args.get("start_line") or 0))
        except (TypeError, ValueError):
            offset = 0
        try:
            limit = int(args.get("limit") or 200)
        except (TypeError, ValueError):
            limit = 200
        limit = max(1, min(limit, MAX_READ_LINES))
        selected = lines[offset : offset + limit]
        numbered = "\n".join(f"{offset + idx + 1}: {line}" for idx, line in enumerate(selected))
        return {
            "ok": True,
            "operation": "read",
            "path": path.relative_to(workspace).as_posix(),
            "total_lines": len(lines),
            "showing": len(selected),
            "has_more": offset + len(selected) < len(lines),
            "content": _clip(numbered),
        }
    if operation in ("write", "append"):
        content = str(args.get("content") or "")
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise ValueError("写入内容超过大小限制")
        path.parent.mkdir(parents=True, exist_ok=True)
        # 再次校验父目录解析后仍在工作区（防 symlink 目录逃逸）
        resolve_in_workspace(workspace, str(path.parent.relative_to(workspace.resolve())))
        mode = "a" if operation == "append" else "w"
        with path.open(mode, encoding="utf-8", newline="") as handle:
            handle.write(content)
        return {
            "ok": True,
            "operation": operation,
            "path": path.relative_to(workspace).as_posix(),
            "bytes": len(content.encode("utf-8")),
        }
    if operation in ("delete", "remove"):
        if not path.exists():
            raise FileNotFoundError(f"文件不存在：{path.name}")
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
        return {"ok": True, "operation": "delete", "path": path.relative_to(workspace).as_posix()}
    if operation in ("list", "ls"):
        if path.is_file():
            return {"ok": True, "entries": [{"name": path.name, "type": "file", "size": path.stat().st_size}]}
        entries = []
        for item in sorted(path.iterdir(), key=lambda p: p.name):
            if item.name in SKIP_DIRS:
                continue
            entries.append(
                {
                    "name": item.name,
                    "type": "dir" if item.is_dir() else "file",
                    "size": 0 if item.is_dir() else item.stat().st_size,
                }
            )
        return {"ok": True, "path": path.relative_to(workspace).as_posix(), "entries": entries[:500]}
    if operation in ("exists", "stat"):
        return {
            "ok": True,
            "exists": path.exists(),
            "is_dir": path.is_dir() if path.exists() else False,
            "size": path.stat().st_size if path.exists() and path.is_file() else 0,
        }
    raise ValueError(f"不支持的 file 操作：{operation}")


def _apply_edits(text: str, edits: list[dict[str, Any]], default_replace_all: bool = False) -> str:
    for edit in edits:
        if not isinstance(edit, dict):
            raise ValueError("edits 项必须是对象")
        old = edit.get("old_string", edit.get("old_text", edit.get("old")))
        new = edit.get("new_string", edit.get("new_text", edit.get("new", "")))
        if not isinstance(old, str) or not old:
            raise ValueError("编辑缺少 old_string")
        if not isinstance(new, str):
            new = str(new)
        replace_all = bool(edit.get("replace_all", default_replace_all))
        count = text.count(old)
        if count == 0:
            raise ValueError("未找到待替换文本")
        if count > 1 and not replace_all:
            raise ValueError(f"待替换文本出现 {count} 次，请提供更多上下文或使用 replace_all")
        text = text.replace(old, new) if replace_all else text.replace(old, new, 1)
    return text


def _tool_edit(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    path = resolve_in_workspace(workspace, args.get("path") or args.get("file"))
    if path.is_dir() or not path.exists():
        raise FileNotFoundError(f"文件不存在：{path.name}")
    original = _read_text(path)
    if isinstance(args.get("edits"), list):
        edits = args["edits"]
    else:
        edits = [
            {
                "old_string": args.get("old_string", args.get("old_text")),
                "new_string": args.get("new_string", args.get("new_text", "")),
                "replace_all": bool(args.get("replace_all")),
            }
        ]
    updated = _apply_edits(original, edits, bool(args.get("replace_all")))
    if updated == original:
        return {"ok": True, "changed": False, "path": path.relative_to(workspace).as_posix()}
    diff = "\n".join(
        difflib.unified_diff(
            original.splitlines(),
            updated.splitlines(),
            fromfile=f"a/{path.relative_to(workspace)}",
            tofile=f"b/{path.relative_to(workspace)}",
            lineterm="",
        )
    )
    path.write_text(updated, encoding="utf-8", newline="")
    return {
        "ok": True,
        "changed": True,
        "path": path.relative_to(workspace).as_posix(),
        "diff": _clip(diff),
    }


def _apply_unified_patch(original: str, patch_text: str) -> str:
    lines = original.splitlines(keepends=True)
    patch_lines = patch_text.splitlines(keepends=True)
    idx = 0
    hunks: list[tuple[int, list[str]]] = []
    while idx < len(patch_lines):
        line = patch_lines[idx]
        if line.startswith("@@"):
            match = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@", line)
            if not match:
                raise ValueError("无法解析 patch hunk 头")
            old_start = int(match.group(1))
            idx += 1
            body: list[str] = []
            while idx < len(patch_lines) and not patch_lines[idx].startswith("@@") and not patch_lines[idx].startswith("--- "):
                if patch_lines[idx].startswith((" ", "+", "-")):
                    body.append(patch_lines[idx])
                idx += 1
            hunks.append((old_start, body))
            continue
        idx += 1
    if not hunks:
        raise ValueError("patch 不包含有效 hunk")
    # 从后往前应用，避免行号变化
    for old_start, body in sorted(hunks, key=lambda item: item[0], reverse=True):
        start = max(0, old_start - 1)
        old_block: list[str] = []
        new_block: list[str] = []
        for entry in body:
            tag, text_line = entry[0], entry[1:]
            if tag == " ":
                old_block.append(text_line)
                new_block.append(text_line)
            elif tag == "-":
                old_block.append(text_line)
            elif tag == "+":
                new_block.append(text_line)
        current = lines[start : start + len(old_block)]
        if len(current) != len(old_block) or any(
            a.rstrip("\r\n") != b.rstrip("\r\n") for a, b in zip(current, old_block)
        ):
            raise ValueError("patch 上下文不匹配")
        lines[start : start + len(old_block)] = new_block
    return "".join(lines)


def _tool_patch(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    if isinstance(args.get("edits"), list):
        return _tool_edit(workspace, args)
    patch_text = str(args.get("patch") or "")
    if not patch_text.strip():
        raise ValueError("patch 工具需要 edits 列表或 unified diff 文本")
    target = str(args.get("path") or ".")
    target_path = resolve_in_workspace(workspace, target)
    if target_path.is_dir() or not target_path.exists():
        # 从 diff 的 +++ b/<path> 提取文件路径
        match = re.search(r"^\+\+\+ b/(.+)$", patch_text, re.MULTILINE)
        if match:
            target_path = resolve_in_workspace(workspace, match.group(1).strip())
    if not target_path.exists() or target_path.is_dir():
        raise FileNotFoundError("patch 目标文件不存在")
    original = _read_text(target_path)
    updated = _apply_unified_patch(original, patch_text)
    target_path.write_text(updated, encoding="utf-8", newline="")
    return {"ok": True, "changed": updated != original, "path": target_path.relative_to(workspace).as_posix()}


def _iter_files(root: Path, *, limit: int = 2000):
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".git")]
        for filename in filenames:
            if filename in (".DS_Store",):
                continue
            count += 1
            if count > limit:
                return
            yield Path(dirpath) / filename


def _tool_grep(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    pattern = str(args.get("pattern") or args.get("query") or "")
    if not pattern:
        raise ValueError("grep 需要 pattern")
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        raise ValueError(f"正则表达式非法：{exc}") from exc
    base = resolve_in_workspace(workspace, args.get("path"))
    limit = max(1, min(int(args.get("limit") or 50), 500))
    glob_pat = str(args.get("glob") or "")
    matches: list[dict[str, Any]] = []
    files = [base] if base.is_file() else list(_iter_files(base))
    for file_path in files:
        if glob_pat and not file_path.match(glob_pat):
            continue
        try:
            if file_path.stat().st_size > MAX_FILE_BYTES:
                continue
            raw = file_path.read_bytes()
            if b"\x00" in raw[:1000]:
                continue
            lines = raw.decode("utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for lineno, line in enumerate(lines, start=1):
            if regex.search(line):
                matches.append(
                    {
                        "path": file_path.relative_to(workspace).as_posix(),
                        "line": lineno,
                        "text": line[:500],
                    }
                )
                if len(matches) >= limit:
                    return {"ok": True, "matches": matches, "truncated": True}
    return {"ok": True, "matches": matches, "truncated": False}


def _tool_glob(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    pattern = str(args.get("pattern") or "*")
    base = resolve_in_workspace(workspace, args.get("path"))
    limit = max(1, min(int(args.get("limit") or 100), 1000))
    results: list[str] = []
    for candidate in base.glob(pattern):
        resolved = candidate.resolve(strict=False)
        root = workspace.resolve()
        if resolved != root and root not in resolved.parents:
            continue
        if any(part in SKIP_DIRS for part in candidate.relative_to(workspace).parts):
            continue
        results.append(candidate.relative_to(workspace).as_posix())
        if len(results) >= limit:
            break
    return {"ok": True, "files": sorted(results), "truncated": len(results) >= limit}


def _tool_code_search(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    return _tool_grep(workspace, args)


def _tool_repo_map(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    base = resolve_in_workspace(workspace, args.get("path"))
    max_files = max(1, min(int(args.get("max_files") or 100), 500))
    symbols: list[dict[str, Any]] = []
    files = [base] if base.is_file() else list(_iter_files(base))
    checked = 0
    for file_path in files:
        if file_path.suffix != ".py":
            continue
        checked += 1
        if checked > max_files:
            break
        try:
            tree = ast.parse(file_path.read_text(encoding="utf-8", errors="replace"))
        except (SyntaxError, OSError):
            continue
        rel = file_path.relative_to(workspace).as_posix()
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                symbols.append({"path": rel, "kind": "function", "name": node.name, "line": node.lineno})
            elif isinstance(node, ast.ClassDef):
                symbols.append({"path": rel, "kind": "class", "name": node.name, "line": node.lineno})
    return {"ok": True, "files": checked, "symbols": symbols[:500]}


def _tool_code_diagnostics(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    base = resolve_in_workspace(workspace, args.get("path"))
    issues: list[dict[str, Any]] = []
    checked = 0
    files = [base] if base.is_file() else list(_iter_files(base))
    for file_path in files:
        suffix = file_path.suffix.lower()
        if suffix not in (".py", ".json"):
            continue
        checked += 1
        rel = file_path.relative_to(workspace).as_posix()
        if suffix == ".py":
            try:
                ast.parse(file_path.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError as exc:
                issues.append(
                    {
                        "file": rel,
                        "line": int(exc.lineno or 1),
                        "col": int(exc.offset or 1),
                        "severity": "error",
                        "code": "syntax-error",
                        "message": str(exc.msg or "语法错误"),
                    }
                )
            except OSError:
                continue
        else:
            try:
                json.loads(file_path.read_text(encoding="utf-8", errors="replace"))
            except json.JSONDecodeError as exc:
                issues.append(
                    {
                        "file": rel,
                        "line": int(exc.lineno or 1),
                        "col": int(exc.colno or 1),
                        "severity": "error",
                        "code": "json-error",
                        "message": str(exc.msg or "JSON 格式错误"),
                    }
                )
            except OSError:
                continue
    return {
        "ok": not any(item["severity"] == "error" for item in issues),
        "checked_files": checked,
        "issues": issues[:200],
    }


def _minimal_env() -> dict[str, str]:
    keep = (
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "HOME",
        "USERPROFILE",
        "TEMP",
        "TMP",
        "LANG",
        "LC_ALL",
    )
    env = {key: os.environ[key] for key in keep if key in os.environ}
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.setdefault("GIT_AUTHOR_NAME", "Market Coding Runner")
    env.setdefault("GIT_AUTHOR_EMAIL", "coding-runner@local")
    env.setdefault("GIT_COMMITTER_NAME", "Market Coding Runner")
    env.setdefault("GIT_COMMITTER_EMAIL", "coding-runner@local")
    return env


async def _run_process(
    argv: list[str] | str,
    *,
    cwd: Path,
    timeout: float,
    shell: bool = False,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    process = await asyncio.create_subprocess_shell(
        argv,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    ) if shell else await asyncio.create_subprocess_exec(
        *argv,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    timed_out = False
    try:
        stdout_b, stderr_b = await asyncio.wait_for(
            process.communicate(), timeout=max(0.1, float(timeout))
        )
    except asyncio.TimeoutError:
        timed_out = True
        try:
            process.kill()
        except ProcessLookupError:
            pass
        try:
            stdout_b, stderr_b = await asyncio.wait_for(process.communicate(), timeout=3)
        except asyncio.TimeoutError:
            stdout_b, stderr_b = b"", b""
    return {
        "exit_code": process.returncode if process.returncode is not None else -1,
        "stdout": _clip(stdout_b.decode("utf-8", errors="replace")),
        "stderr": _clip(stderr_b.decode("utf-8", errors="replace")),
        "timed_out": timed_out,
        "duration_ms": int((time.monotonic() - started) * 1000),
    }


async def _tool_git(workspace: Path, args: dict[str, Any], *, credential: str | None) -> dict[str, Any]:
    operation = str(args.get("operation") or args.get("action") or "status").lower()
    env = _minimal_env()
    if operation == "clone":
        repo_url = str(args.get("repo_url") or args.get("url") or "").strip()
        parsed = urlparse(repo_url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            return {"ok": False, "error": "clone 仅允许 http(s) 仓库地址"}
        host = parsed.hostname.lower()
        if host not in allowed_repo_hosts():
            return {"ok": False, "error": f"仓库主机不在白名单：{host}"}
        target_arg = str(args.get("path") or args.get("target") or "").strip()
        target = workspace if not target_arg or target_arg == "." else resolve_in_workspace(workspace, target_arg)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and any(target.iterdir()):
            return {"ok": False, "error": "目标目录非空"}
        token = str(credential or args.get("token") or "").strip()
        if token:
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
            env["GIT_CONFIG_VALUE_0"] = f"Authorization: Bearer {token}"
        # 去掉 URL 中可能内嵌的凭据
        safe_url = f"{parsed.scheme}://{parsed.hostname}{':' + str(parsed.port) if parsed.port else ''}{parsed.path}"
        run = await _run_process(
            ["git", "clone", "--depth", "1", safe_url, str(target)],
            cwd=workspace,
            timeout=float(args.get("timeout") or 120),
            env=env,
        )
        if token:
            for key in ("stdout", "stderr"):
                run[key] = run[key].replace(token, "***")
        return {"ok": run["exit_code"] == 0 and not run["timed_out"], **run}

    git_dir = workspace / ".git"
    if not git_dir.exists():
        return {"ok": False, "error": "当前工作区不是 Git 仓库"}
    if operation == "status":
        argv = ["git", "status", "--short", "--branch"]
    elif operation == "diff":
        argv = ["git", "diff"]
    elif operation == "log":
        count = str(int(args.get("limit") or 10))
        argv = ["git", "log", f"-{count}", "--oneline"]
    elif operation == "add":
        target = str(args.get("path") or ".")
        if target != ".":
            resolve_in_workspace(workspace, target)
        argv = ["git", "add", "--", target]
    elif operation == "commit":
        message = str(args.get("message") or "").strip()
        if not message:
            return {"ok": False, "error": "commit 需要 message"}
        if bool(args.get("all", True)) and not args.get("files"):
            add_run = await _run_process(
                ["git", "add", "-A"], cwd=workspace, timeout=30, env=env
            )
            if add_run["exit_code"] != 0:
                return {"ok": False, **add_run}
        argv = ["git", "commit", "-m", message]
    elif operation == "checkout":
        branch = str(args.get("branch") or args.get("name") or "").strip()
        if not branch or branch.startswith("-"):
            return {"ok": False, "error": "checkout 需要合法 branch"}
        argv = ["git", "checkout", branch]
    elif operation == "branch":
        argv = ["git", "branch", "--all"]
    else:
        return {"ok": False, "error": f"不支持的 git 操作：{operation}"}
    run = await _run_process(
        argv, cwd=workspace, timeout=float(args.get("timeout") or 30), env=env
    )
    return {"ok": run["exit_code"] == 0 and not run["timed_out"], **run}


async def _tool_terminal(workspace: Path, args: dict[str, Any]) -> dict[str, Any]:
    command = str(args.get("command") or "").strip()
    if not command:
        raise ValueError("terminal 需要 command")
    cwd = resolve_in_workspace(workspace, args.get("cwd") or ".")
    if not cwd.is_dir():
        raise ValueError("cwd 不是目录")
    timeout = args.get("timeout", 30)
    try:
        timeout_value = max(0.1, min(float(timeout), 120.0))
    except (TypeError, ValueError):
        timeout_value = 30.0
    run = await _run_process(command, cwd=cwd, timeout=timeout_value, shell=True, env=_minimal_env())
    return {"ok": run["exit_code"] == 0 and not run["timed_out"], **run}


async def execute_tool(
    workspace: Path | str,
    workspace_id: str,
    tool: str,
    args: dict[str, Any] | None = None,
    *,
    credential: str | None = None,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """在指定工作区执行编程工具；路径越界抛 PathViolation。"""
    if tool not in ALLOWED_TOOLS:
        raise ValueError(f"不支持的编程工具：{tool}")
    ws = ensure_workspace(root or workspace, workspace_id) if root is not None else Path(workspace).resolve()
    if workspace_id and root is None:
        # 传入的是 workspace 根目录时仍校验 workspace_id 合法性由调用方 ensure 负责
        pass
    args = args if isinstance(args, dict) else {}
    if tool == "file":
        return _tool_file(ws, args)
    if tool == "edit":
        return _tool_edit(ws, args)
    if tool == "patch":
        return _tool_patch(ws, args)
    if tool == "grep":
        return _tool_grep(ws, args)
    if tool == "glob":
        return _tool_glob(ws, args)
    if tool == "code_search":
        return _tool_code_search(ws, args)
    if tool == "repo_map":
        return _tool_repo_map(ws, args)
    if tool == "code_diagnostics":
        return _tool_code_diagnostics(ws, args)
    if tool == "git":
        return await _tool_git(ws, args, credential=credential)
    if tool == "terminal":
        return await _tool_terminal(ws, args)
    raise ValueError(f"不支持的编程工具：{tool}")


async def execute_tool_in_workspace(
    workspace_root: Path | str,
    workspace_id: str,
    tool: str,
    args: dict[str, Any] | None = None,
    *,
    credential: str | None = None,
) -> dict[str, Any]:
    ws = ensure_workspace(workspace_root, workspace_id)
    return await execute_tool(ws, workspace_id, tool, args, credential=credential)


async def delete_workspace(workspace_root: Path | str, workspace_id: str) -> bool:
    ws = ensure_workspace(workspace_root, workspace_id)
    if ws.exists():
        shutil.rmtree(ws, ignore_errors=True)
    return True


# 便于测试直接引用
__all__ = [
    "ALLOWED_TOOLS",
    "PathViolation",
    "allowed_repo_hosts",
    "delete_workspace",
    "ensure_workspace",
    "execute_tool",
    "execute_tool_in_workspace",
    "resolve_in_workspace",
]

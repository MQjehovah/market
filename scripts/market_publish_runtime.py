"""在 market 容器内发布能力包：登录 → 建版本 → 上传 → 提交 → 另一账号审核。

市场禁止自己审自己。线上请同时提供审核账号，不要改 admin 口令哈希。

容器内工作目录必须是 /app/backend，且 PYTHONPATH=/app/backend：
    docker exec -w /app/backend -e PYTHONPATH=/app/backend market \
      python /tmp/market_publish_runtime.py \
        --zip /tmp/excel-1.1.0.zip --name excel --type mcp --version 1.1.0 \
        --admin-password-file /tmp/admin.pw \
        --reviewer-user ops-reviewer --reviewer-password-file /tmp/reviewer.pw
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = "http://127.0.0.1:8093"


def http(method: str, path: str, token: str = "", body: dict | None = None):
    data = None
    headers = {"Content-Type": "application/json"}
    if body is not None:
        data = json.dumps(body).encode()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw.strip().startswith(("{", "[")) else raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw


def http_multipart(path: str, token: str, filename: str, blob: bytes):
    boundary = "----publish" + uuid.uuid4().hex
    data = b"".join(
        [
            f"--{boundary}\r\n".encode(),
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode(),
            b"Content-Type: application/zip\r\n\r\n",
            blob,
            f"\r\n--{boundary}--\r\n".encode(),
        ]
    )
    req = urllib.request.Request(
        BASE + path,
        data=data,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=900) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw


def login(username: str, password: str) -> str:
    st, data = http("POST", "/api/auth/login", body={"username": username, "password": password})
    if st != 200 or not isinstance(data, dict) or not data.get("access_token"):
        raise SystemExit(f"登录失败 {username}: {st} {str(data)[:200]}")
    return str(data["access_token"])


def find_cap(token: str, name: str, kind: str, version: str) -> dict | None:
    st, rows = http("GET", "/api/publish/my", token)
    if st != 200 or not isinstance(rows, list):
        print(f"  /api/publish/my -> {st} {str(rows)[:200]}")
        return None
    hits = [c for c in rows if c.get("name") == name and c.get("type") == kind]
    if not hits:
        return None
    exact = [c for c in hits if c.get("version") == version]
    if exact:
        return max(exact, key=lambda c: str(c.get("created_at") or ""))
    published = [c for c in hits if c.get("status") == "published"]
    return max(published or hits, key=lambda c: str(c.get("version") or ""))


def publish(
    token: str,
    reviewer: str,
    *,
    name: str,
    kind: str,
    version: str,
    zip_path: Path,
    description: str,
    meta: dict,
) -> bool:
    print(f"== 发布 {name} {version} ({kind}) 来自 {zip_path.name}")
    existing = find_cap(token, name, kind, version)

    if existing and existing.get("version") != version:
        st, data = http(
            "POST",
            f"/api/publish/capabilities/{existing['id']}/versions",
            token,
            {"new_version": version, "change_type": "minor", "changelog": f"{existing.get('version')} -> {version}"},
        )
        if st not in (200, 201):
            print(f"  建版本失败 {st}: {str(data)[:300]}")
            return False
        cap_id = data["id"]
        print(f"  由 {existing.get('version')} 建新版本: {cap_id}")
    elif existing:
        cap_id = existing["id"]
        print(f"  复用同版本记录: {cap_id} status={existing.get('status')}")
        if existing.get("status") == "published":
            print("  已发布，跳过")
            return True
    else:
        payload = {
            "name": name,
            "type": kind,
            "version": version,
            "description": description,
            "visibility": "internal",
            "install_policy": "optional",
            "distribution": meta.get("distribution", "both"),
            "risk_default": meta.get("risk_default", "read"),
        }
        if kind == "mcp":
            payload["binding"] = meta.get("binding", "service")
        st, data = http("POST", "/api/publish/capabilities", token, payload)
        if st not in (200, 201):
            print(f"  新建能力失败 {st}: {str(data)[:300]}")
            return False
        cap_id = data["id"]
        print(f"  新建能力: {cap_id}")

    if kind == "mcp" and meta.get("binding"):
        st, _ = http("POST", f"/api/capabilities/{cap_id}/binding", token, {"binding": meta["binding"]})
        print(f"  binding={meta['binding']} -> {st}")

    st, data = http_multipart(
        f"/api/publish/capabilities/{cap_id}/artifact", token, zip_path.name, zip_path.read_bytes()
    )
    report = (data or {}).get("validation_report") if isinstance(data, dict) else None
    print(f"  上传包 -> {st} 校验 ok={report.get('ok') if report else None}")
    if st != 200:
        print(f"  上传失败: {str(data)[:600]}")
        return False

    st, _ = http("POST", f"/api/publish/capabilities/{cap_id}/submit", token)
    print(f"  提交审核 -> {st}")
    st, data = http(
        "POST",
        f"/api/admin/capabilities/{cap_id}/review",
        reviewer,
        {"action": "approve", "comment": "publish_runtime"},
    )
    status = data.get("status") if isinstance(data, dict) else data
    print(f"  审核 -> {st} status={status}")
    return st == 200 and status == "published"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--zip", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--type", required=True, choices=["mcp", "skill", "agent"])
    parser.add_argument("--version", required=True)
    parser.add_argument("--description", default="")
    parser.add_argument("--admin-user", default="admin")
    parser.add_argument("--admin-password-file", required=True)
    parser.add_argument("--reviewer-user", default="ops-reviewer")
    parser.add_argument("--reviewer-password-file", required=True)
    parser.add_argument("--binding", default="service")
    parser.add_argument("--risk", default="read")
    parser.add_argument("--distribution", default="both")
    args = parser.parse_args()

    zip_path = Path(args.zip)
    if not zip_path.is_file():
        print(f"找不到包: {zip_path}")
        return 2
    admin_pw = Path(args.admin_password_file).read_text(encoding="utf-8").strip()
    reviewer_pw = Path(args.reviewer_password_file).read_text(encoding="utf-8").strip()
    token = login(args.admin_user, admin_pw)
    reviewer = login(args.reviewer_user, reviewer_pw)
    ok = publish(
        token,
        reviewer,
        name=args.name,
        kind=args.type,
        version=args.version,
        zip_path=zip_path,
        description=args.description or args.name,
        meta={"binding": args.binding, "risk_default": args.risk, "distribution": args.distribution},
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

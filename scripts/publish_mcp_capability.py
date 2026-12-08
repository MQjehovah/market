#!/usr/bin/env python3
"""把自研 MCP server（agent 仓库 mcp_server/src/*.py）打包并发布到市场能力。

用法（在服务器或本机可访问 market 的机器执行）：
    python3 publish_mcp_capability.py \
        --market http://127.0.0.1:8093 \
        --admin-password-file /home/xzrobot/market/.admin-password-20260921_211612 \
        --name gitlab --version 1.0.0 \
        --server /path/to/gitlab.py --extra /path/to/env_guard.py \
        --description "GitLab DevOps 连接器" \
        [--risk write] [--distribution both] [--verify-token-file ...]

行为：
1. 组包（zip）：connection.json(implementation 约定) + mcp.json + tools.json + security.json + README + implementation/*.py
2. 发布：admin 登录 → 建能力(type=mcp) → 上传包 → 提交 → 审核发布（已存在同版本时复用草稿）
3. 可选 --verify-token-file：用服务令牌验证 /relay/{name} initialize + tools/list
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile


def http(method: str, url: str, token: str | None = None, body: dict | None = None,
         raw: bytes | None = None, ctype: str | None = None, timeout: int = 60):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if raw is not None:
        data = raw
        headers["Content-Type"] = ctype or "application/octet-stream"
    elif body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read().decode() or "{}")
        except Exception:
            d = {}
        return e.code, d


def multipart(filepath: str, field: str = "file"):
    boundary = "----mcpcap" + str(int(time.time() * 1000))
    content = open(filepath, "rb").read()
    filename = os.path.basename(filepath)
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; filename=\"{filename}\"\r\n"
            f"Content-Type: application/zip\r\n\r\n").encode() + content + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def extract_tools(server_src: str) -> list[dict]:
    """粗略提取 @mcp.tool 工具名（带注解函数名），仅用于元数据展示。"""
    names = []
    lines = server_src.splitlines()
    for i, line in enumerate(lines):
        if "@mcp.tool" in line:
            for j in range(i + 1, min(i + 4, len(lines))):
                m = re.match(r"\s*(?:async\s+)?def\s+(\w+)", lines[j])
                if m:
                    names.append({"name": m.group(1)})
                    break
    return names


def _load_package_dir(pkg_dir: str) -> tuple[dict | None, dict | None, list[str]]:
    """读包目录：返回 (mcp_meta, connection, implementation 文件列表)。

    `tools.json` 不从这里读——由实现自报（`--dump-tools`），避免 schema 手抄过期。
    """
    meta_path = os.path.join(pkg_dir, "mcp.json")
    if not os.path.isfile(meta_path):
        alt = os.path.join(pkg_dir, "server.json")
        if not os.path.isfile(alt):
            raise SystemExit(f"包目录缺少 mcp.json：{pkg_dir}")
        meta_path = alt
    with open(meta_path, encoding="utf-8-sig") as fh:
        meta = json.load(fh)
    conn_path = os.path.join(pkg_dir, "connection.json")
    conn = None
    if os.path.isfile(conn_path):
        with open(conn_path, encoding="utf-8-sig") as fh:
            conn = json.load(fh)
    impl_dir = os.path.join(pkg_dir, "implementation")
    impls: list[str] = []
    for root, _dirs, names in os.walk(impl_dir):
        for name in sorted(names):
            if name.endswith(".py"):
                impls.append(os.path.join(root, name))
    if not impls:
        raise SystemExit(f"包目录缺少 implementation/*.py：{pkg_dir}")
    impls.sort(key=lambda p: (0 if os.path.basename(p) == "server.py" else 1, p))
    return meta, conn, impls


def _dump_tools(entry: str) -> list[dict]:
    """跑实现自带的 `--dump-tools` 取工具清单；失败则回退正则扫描。"""
    import subprocess

    try:
        out = subprocess.run(
            [sys.executable, entry, "--dump-tools"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
            cwd=os.path.dirname(entry),
            check=True,
        ).stdout
        data = json.loads(out)
        tools = data.get("tools") if isinstance(data, dict) else data
        if isinstance(tools, list) and tools:
            return tools
    except Exception as exc:  # noqa: BLE001
        print(f"  [warn] --dump-tools 失败，回退源码扫描: {exc}")
    with open(entry, encoding="utf-8") as fh:
        return extract_tools(fh.read())


def build_package_from_dir(args) -> str:
    """把已有的包目录（mcp.json + connection.json + implementation/）打成 zip。"""
    pkg_dir = os.path.abspath(args.package_dir)
    meta, conn, impls = _load_package_dir(pkg_dir)
    name = args.name or str(meta.get("name") or "").strip()
    if not name:
        raise SystemExit("包目录 mcp.json 缺少 name（或用 --name 指定）")
    version = args.version or str(meta.get("version") or "1.0.0")
    description = args.description or str(meta.get("description") or "")

    out = args.output or f"/tmp/{name}-{version}.zip"
    entry = impls[0]
    if conn is None:
        conn = {
            "name": name,
            "transport": "stdio",
            "command": "python",
            "args": [f"implementation/{os.path.relpath(entry, os.path.join(pkg_dir, 'implementation'))}"],
        }
    env = {}
    for pair in args.env or []:
        if "=" not in pair:
            print(f"  [warn] 忽略非法 --env: {pair}")
            continue
        k, v = pair.split("=", 1)
        env[k.strip()] = v.strip()
    if env:
        conn.setdefault("env", {}).update(env)

    tools = _dump_tools(entry)
    mcp_meta = {
        "name": name,
        "description": description,
        "version": version,
        "category": str(meta.get("category") or ""),
        "tags": list(meta.get("tags") or []),
    }
    sec = {"notes": args.security_notes or "凭证走 ${VAR} 占位符（在市场「我的密钥」中配置）"}

    readme_path = os.path.join(pkg_dir, "README.md")
    if os.path.isfile(readme_path):
        with open(readme_path, encoding="utf-8") as fh:
            readme = fh.read()
    else:
        readme = f"# {name}\n\n{description}\n\n- 传输：stdio（平台侧解压 implementation 后拉起）\n"

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("connection.json", json.dumps(conn, ensure_ascii=False, indent=2))
        z.writestr("mcp.json", json.dumps(mcp_meta, ensure_ascii=False, indent=2))
        z.writestr("tools.json", json.dumps({"tools": tools}, ensure_ascii=False, indent=2))
        z.writestr("security.json", json.dumps(sec, ensure_ascii=False, indent=2))
        z.writestr("README.md", readme)
        for path in impls:
            rel = os.path.relpath(path, pkg_dir).replace(os.sep, "/")
            z.write(path, rel)
    print(f"  已打包: {out}（工具 {len(tools)} 个，实现 {len(impls)} 个）")
    return out


def build_package(args) -> str:
    if getattr(args, "package_dir", ""):
        return build_package_from_dir(args)
    out = args.output or f"/tmp/{args.name}-{args.version}.zip"
    server_src = open(args.server, encoding="utf-8").read()
    tools = extract_tools(server_src)
    conn = {
        "name": args.name,
        "transport": "stdio",
        "command": "python",
        "args": [f"implementation/{os.path.basename(args.server)}"],
    }
    env = {}
    for pair in args.env or []:
        if "=" not in pair:
            print(f"  [warn] 忽略非法 --env: {pair}")
            continue
        k, v = pair.split("=", 1)
        env[k.strip()] = v.strip()
    if env:
        conn["env"] = env
    mcp_meta = {"name": args.name, "description": args.description, "version": args.version}
    sec = {"notes": args.security_notes or "凭证走 ${VAR} 占位符（在市场「我的密钥」中配置）"}
    readme = f"# {args.name}\n\n{args.description}\n\n- 传输：stdio（平台侧解压 implementation 后拉起）\n- 依赖：见实现代码 import（市场镜像预装 requests/rich/pymysql/websockets 等）\n"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("connection.json", json.dumps(conn, ensure_ascii=False, indent=2))
        z.writestr("mcp.json", json.dumps(mcp_meta, ensure_ascii=False, indent=2))
        z.writestr("tools.json", json.dumps({"tools": tools}, ensure_ascii=False, indent=2))
        z.writestr("security.json", json.dumps(sec, ensure_ascii=False, indent=2))
        z.writestr("README.md", readme)
        z.write(args.server, f"implementation/{os.path.basename(args.server)}")
        for extra in args.extra or []:
            z.write(extra, f"implementation/{os.path.basename(extra)}")
    print(f"  已打包: {out}（工具 {len(tools)} 个，含附件 {len(args.extra or [])} 个）")
    return out


def resolve_cap_id(market: str, admin: str, name: str, version: str, payload: dict) -> str | None:
    st, d = http("POST", f"{market}/api/publish/capabilities", admin, body=payload)
    if st in (200, 201):
        return d["id"]
    st2, my = http("GET", f"{market}/api/publish/my", admin)
    if st2 == 200:
        for c in my:
            if c.get("name") == name and c.get("version") == version:
                print(f"  复用已存在草稿/版本: {c.get('status')}")
                return c["id"]
    print(f"  创建失败: {st} {str(d)[:200]}")
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", default="http://127.0.0.1:8093")
    ap.add_argument("--admin-password-file", required=True)
    ap.add_argument("--admin-user", default="admin")
    ap.add_argument("--name", default="", help="能力名；--package-dir 模式下省略则取包内 mcp.json")
    ap.add_argument("--version", default="", help="版本；--package-dir 模式下省略则取包内 mcp.json")
    ap.add_argument("--server", default="", help="server 入口 .py 路径（单文件模式）")
    ap.add_argument("--package-dir", default="",
                    help="包目录模式：目录即包（mcp.json/connection.json/implementation/README.md），"
                         "tools.json 由实现 --dump-tools 现算")
    ap.add_argument("--extra", action="append", help="随包附件（如 env_guard.py），可多次")
    ap.add_argument("--env", action="append", help="connection.json 的 env 键值（KEY=VALUE），可多次；值用 ${VAR} 占位符")
    ap.add_argument("--binding", default="service", choices=["user", "service", "user_only"],
                    help="执行身份绑定：service=平台值 / user=个人值优先(平台身份兜底) / user_only=仅个人值(平台身份拒绝)；个人键即 env 配置项")
    ap.add_argument("--description", default="")
    ap.add_argument("--risk", default="write", choices=["read", "write", "destructive"])
    ap.add_argument("--distribution", default="both", choices=["local", "remote", "both"])
    ap.add_argument("--security-notes", default="")
    ap.add_argument("--output", default="")
    ap.add_argument("--verify-token-file", default="")
    ap.add_argument("--skip-approve", action="store_true")
    args = ap.parse_args()

    if not args.package_dir and not args.server:
        ap.error("需要 --server（单文件）或 --package-dir（包目录）之一")

    # 包目录模式下 name/version 可来自包内 mcp.json，先解析再打包
    if args.package_dir:
        pkg_meta, _conn, _impls = _load_package_dir(os.path.abspath(args.package_dir))
        args.name = args.name or str(pkg_meta.get("name") or "").strip()
        args.version = args.version or str(pkg_meta.get("version") or "1.0.0").strip()
        args.description = args.description or str(pkg_meta.get("description") or "").strip()
    else:
        args.version = args.version or "1.0.0"
    if not args.name:
        ap.error("缺少能力名 --name")

    pack = build_package(args)

    pw = open(args.admin_password_file, encoding="utf-8").read().strip()
    st, d = http("POST", f"{args.market}/api/auth/login", body={"username": args.admin_user, "password": pw})
    if st != 200:
        print(f"  登录失败: {st}"); return 1
    admin = d["access_token"]

    payload = {
        "name": args.name, "type": "mcp", "version": args.version,
        "description": args.description, "distribution": args.distribution,
        "risk_default": args.risk, "visibility": "internal", "install_policy": "optional",
        "binding": args.binding,
    }
    cap_id = resolve_cap_id(args.market, admin, args.name, args.version, payload)
    if not cap_id:
        return 1

    # binding 幂等落定（含复用旧草稿的场景；按能力名跨版本统一）
    st, d = http("POST", f"{args.market}/api/capabilities/{cap_id}/binding", admin,
                 body={"binding": args.binding})
    if st != 200:
        print(f"  设置 binding 失败: {st} {str(d)[:200]}")
        return 1
    print(f"  binding={args.binding}")

    raw, ctype = multipart(pack)
    st, d = http("POST", f"{args.market}/api/publish/capabilities/{cap_id}/artifact", admin, raw=raw, ctype=ctype)
    vr = d.get("validation_report") or {}
    print(f"  包上传: {st} validation ok={vr.get('ok')} errors={vr.get('errors')}")
    if st != 200:
        return 1

    http("POST", f"{args.market}/api/publish/capabilities/{cap_id}/submit", admin)
    if not args.skip_approve:
        st, d = http("POST", f"{args.market}/api/admin/capabilities/{cap_id}/review", admin,
                     body={"action": "approve", "comment": "publish_mcp_capability"})
        print(f"  审核: {st} {d.get('status', str(d)[:120])}")
        if not (isinstance(d, dict) and d.get("status") == "published"):
            return 1

    if args.verify_token_file and args.binding != "service":
        print("  （user 级能力不支持 relay 直连，跳过 --verify-token-file 验证）")
    if args.verify_token_file and args.binding == "service":
        svc = open(args.verify_token_file, encoding="utf-8").read().strip()
        session = {}

        def rpc(msg):
            h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                 "Authorization": f"Bearer {svc}"}
            if session.get("id"):
                h["mcp-session-id"] = session["id"]
            req = urllib.request.Request(f"{args.market}/api/mcp-gateway/relay/{args.name}/stream",
                                         data=json.dumps(msg).encode(), headers=h, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    sid = resp.headers.get("mcp-session-id")
                    if sid:
                        session["id"] = sid
                    return resp.status, resp.read().decode()
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode()

        st, text = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                                   "clientInfo": {"name": "publish-verify", "version": "1"}}})
        print(f"  /relay/{args.name} initialize -> {st} {text[:110]}")
        if st != 200:
            print("  （云端托管未通：若见 mcp 版本/依赖类错误，先升级市场 mcp 或补依赖）")
            return 0
        rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
        st, text = rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        try:
            tools = [t["name"] for t in json.loads(text)["result"]["tools"]]
        except Exception:
            tools = []
        print(f"  tools/list -> {st} {len(tools)} 工具: {', '.join(tools[:8])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

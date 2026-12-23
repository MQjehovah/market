import json
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ZIP = ROOT / "packages" / "bms-ticket-auto-0.6.0.zip"
SRC = ROOT / "packages" / "bms-ticket-auto" / "workflow.json"


@pytest.fixture(autouse=True)
def _utf8_sandbox(monkeypatch):
    """本地 Windows 子进程默认 GBK；临时让沙箱 runner 用 UTF-8 输出。"""
    import app.services.sandbox as sb

    monkeypatch.setattr(sb, "_RUNNER", "import sys\nsys.stdout.reconfigure(encoding='utf-8')\n" + sb._RUNNER)


def _workflow():
    return json.loads(SRC.read_text(encoding="utf-8"))


def test_package_validation_and_definition():
    from app.services.packages import prepare_package
    from app.services.workflows import validate_definition, workflow_publish_issues

    wf = _workflow()
    flat, details = prepare_package("workflow", ZIP.read_bytes())
    assert details["meta"]["name"] == "bms-ticket-auto"
    assert details["meta"]["display_name"] == "工单自动预检"
    assert "workflow.json" in details["files"]
    assert "README.md" in details["files"]
    order = validate_definition(wf)
    assert order[0] == "start"
    assert order[-1] == "end"
    assert "evidence" in order and "poll" in order
    assert wf["version"] == "0.6.0"
    node_ids = {n["id"] for n in wf["nodes"]}
    for write_node in ("claim", "comment", "set_status", "handoff_comment", "handoff_status"):
        assert write_node not in node_ids
    assert "is50" not in node_ids and "conclude" not in node_ids
    by_id = {n["id"]: n for n in wf["nodes"]}
    assert wf["trigger"]["input"]["cloud_base_url"] == ""
    assert by_id["ticket"]["params"]["args"]["base_url"] == "{{#poll.result.cloud_base_url#}}"
    assert by_id["comments_before"]["params"]["args"]["base_url"] == "{{#poll.result.cloud_base_url#}}"
    assert by_id["poll"]["params"]["inputs"]["cloud_base_url"] == "{{#start.cloud_base_url#}}"
    assert "cloud_base_url" in by_id["end"]["params"]["outputs"]
    for node_id in ("is_target", "is810", "conclude_50", "conclude_810", "diagnosis_text", "kb", "fetch_logs"):
        assert node_id in by_id
    assert by_id["kb"]["type"] == "knowledge-retrieval"
    assert "{{#assess.result.name#}}" in by_id["kb"]["params"]["query"]
    assert by_id["fetch_logs"]["type"] == "code"
    fetch_code = by_id["fetch_logs"]["params"]["code"]
    assert "dev.xzrobot.com" in fetch_code
    assert "gzip -c" in fetch_code
    assert "/opt/xzrobot/logs" in fetch_code and "xzrobot_app2" in fetch_code
    assert "/userdata/xzrobot/logs" in fetch_code and "titan_app" in fetch_code
    assert "xzyz2022!" in fetch_code and "titan@810" in fetch_code
    assert by_id["fetch_logs"]["params"]["inputs"]["device_id"] == "{{#assess.result.device_id#}}"
    assert by_id["fetch_logs"]["params"]["inputs"]["family"] == "{{#assess.result.family#}}"
    assert "{{#assess.result.fault_summary#}}" in by_id["fetch_logs"]["params"]["inputs"].values()
    edge_pairs = {(e["from"], e["to"]): e for e in wf["edges"]}
    assert ("is_target", "kb") in edge_pairs and ("is_target", "fetch_logs") in edge_pairs
    assert ("is_target", "handoff") in edge_pairs
    assert edge_pairs[("is_target", "fetch_logs")]["condition"] == "true"
    assert ("kb", "is810") in edge_pairs and ("fetch_logs", "is810") in edge_pairs
    assert edge_pairs[("is810", "conclude_810")]["condition"] == "true"
    assert edge_pairs[("is810", "conclude_50")]["condition"] == "false"
    assert ("conclude_50", "diagnosis_text") in edge_pairs
    assert ("conclude_810", "diagnosis_text") in edge_pairs
    assert ("diagnosis_text", "parse") in edge_pairs
    assert ("handoff", "evidence") in edge_pairs
    p50 = by_id["conclude_50"]["params"]
    p810 = by_id["conclude_810"]["params"]
    assert "{{#kb.hits#}}" in p50["prompt"]
    assert "{{#fetch_logs.result.excerpt#}}" in p50["prompt"]
    assert "{{#fetch_logs.result.summary#}}" in p50["prompt"]
    assert "xzrobot-log-diagnosis" in p50["system"] and "Skywalker 50" in p50["system"]
    assert "Titan810" in p810["system"] and "supplyState" in p810["system"]
    assert "/userdata/xzrobot/logs" in p810["system"]
    assert "{{#fetch_logs.result.excerpt#}}" in p810["prompt"]
    assert "{{#fetch_logs.result#}}" in by_id["evidence"]["params"]["inputs"].values()
    assert by_id["parse"]["params"]["inputs"]["text"] == "{{#diagnosis_text.result#}}"
    for key in ("log_summary", "log_root", "log_modules", "log_source", "log_excerpt_chars"):
        assert key in by_id["end"]["params"]["outputs"]
    assert workflow_publish_issues(wf) == []
    assert wf["trigger"]["type"] == "webhook"
    assert wf["trigger"]["token"]
    assert wf["trigger"]["input"]["dry_run"] is True


@pytest.mark.asyncio
async def test_code_nodes_direct():
    from app.services.sandbox import run_code

    wf = _workflow()
    nodes = {n["id"]: n for n in wf["nodes"]}

    r = await run_code(
        "python",
        nodes["poll"]["params"]["code"],
        {"ticket_id": "215261", "force": False, "dry_run": True},
    )
    assert r["result"]["selected"] is True
    assert r["result"]["ticket_id"] == "215261"

    r = await run_code(
        "python",
        nodes["poll"]["params"]["code"],
        {
            "ticket_id": "215261",
            "force": False,
            "dry_run": True,
            "cloud_base_url": "https://test.rosiwit.com/rosiwit-cloud",
        },
    )
    assert r["result"]["cloud_base_url"] == "https://test.rosiwit.com/rosiwit-cloud"

    r = await run_code("python", nodes["poll"]["params"]["code"], {"ticket_id": ""})
    assert r["result"]["selected"] is False
    assert "ticket_id_missing" in r["result"]["reason"]

    r = await run_code(
        "python",
        nodes["assess"]["params"]["code"],
        {
            "ticket": {
                "success": True,
                "id": 215261,
                "status": 1,
                "deviceId": "SN1",
                "productId": "XZ-SC50",
                "name": "Skywalker 50 robot",
                "faultList": [],
                "description": "无法建图",
            },
            "comments": {"success": True, "comments": []},
            "force": False,
            "dry_run": True,
            "ticket_id": "215261",
        },
    )
    res = r["result"]
    assert res["family"] == "50" and res["can_process"] is True

    # 真实工单形态：status=5 需 force 才处理；工单与故障的 productId 重复只保留一份
    r = await run_code(
        "python",
        nodes["assess"]["params"]["code"],
        {
            "ticket": {
                "success": True,
                "id": "477835",
                "code": "OPS202612190000000408",
                "status": 5,
                "statusName": "线上运维",
                "deviceId": "130021R0",
                "productId": "XZ-SC50",
                "name": "130021R0前往充电点失败",
                "faultList": [
                    {
                        "id": "586518",
                        "faultCode": "0X10000109",
                        "faultName": "前往充电点失败",
                        "faultContent": "Dock Timeout",
                        "productId": "XZ-SC50",
                    }
                ],
                "description": "推回",
            },
            "comments": {"success": True, "comments": []},
            "force": True,
            "dry_run": True,
            "ticket_id": "477835",
        },
    )
    res5 = r["result"]
    assert res5["can_process"] is True
    assert res5["product_id"] == "XZ-SC50"
    assert res5["status_name"] == "线上运维"
    assert res5["fault_count"] == 1 and "Dock Timeout" in res5["fault_summary"]

    r = await run_code(
        "python",
        nodes["assess"]["params"]["code"],
        {
            "ticket": {
                "success": True,
                "id": 215262,
                "status": 1,
                "deviceId": "SN2",
                "productId": "XZ-TITAN810",
                "name": "Titan810",
                "faultList": [],
                "description": "",
            },
            "comments": {"success": True, "comments": []},
            "force": False,
            "dry_run": True,
            "ticket_id": "215262",
        },
    )
    assert r["result"]["family"] == "810" and r["result"]["can_process"] is True

    r = await run_code(
        "python",
        nodes["assess"]["params"]["code"],
        {
            "ticket": {"success": True, "id": 1, "status": 1, "deviceId": "SN3", "productId": "XZ-UNKNOWN", "faultList": []},
            "comments": {"success": True, "comments": []},
            "force": False,
            "dry_run": True,
            "ticket_id": "1",
        },
    )
    assert r["result"]["family"] == "other" and r["result"]["supported"] is False

    r = await run_code(
        "python",
        nodes["parse"]["params"]["code"],
        {"text": '{"comment": "日志显示已恢复。", "status": 3, "evidence": ["已恢复"], "next_steps": ["观察"]}'},
    )
    assert r["result"]["status"] == 3
    assert r["result"]["comment"].startswith("【AI工单预检】")
    assert r["result"]["evidence"] == ["已恢复"]

    r = await run_code("python", nodes["parse"]["params"]["code"], {"text": ""})
    assert r["result"]["status"] == 6
    assert r["result"]["fallback_reason"] == "empty_llm_output"

    # fetch_logs: 调用方已有日志时不重复远程下载
    r = await run_code(
        "python",
        nodes["fetch_logs"]["params"]["code"],
        {
            "device_id": "SN1",
            "product_id": "XZ-SC50",
            "fault_summary": "[]",
            "logs": "2026-12-19 13:00:04 Fault Is Occur",
        },
    )
    fl = r["result"]
    assert fl["ok"] is True and fl["source"] == "caller"
    assert "未重复远程下载" in fl["summary"]
    assert "Fault Is Occur" in fl["excerpt"]
    assert fl["family"] == "50"
    assert fl["log_root"] == "/opt/xzrobot/logs"
    assert "xzrobot_app2" in fl["modules"]

    # fetch_logs: Titan810 机型走 /userdata/xzrobot/logs 与 titan_* 模块
    r = await run_code(
        "python",
        nodes["fetch_logs"]["params"]["code"],
        {
            "device_id": "SN810",
            "product_id": "XZ-TITAN810",
            "family": "810",
            "fault_summary": "[]",
            "logs": "titan app log",
        },
    )
    fl810 = r["result"]
    assert fl810["ok"] is True and fl810["source"] == "caller"
    assert fl810["family"] == "810"
    assert fl810["label"] == "Titan810"
    assert fl810["log_root"] == "/userdata/xzrobot/logs"
    assert "titan_app" in fl810["modules"] and "dock" in fl810["modules"]

    # fetch_logs: 缺少设备号 / 未识别机型 / 缺少发生时间时优雅返回，不让工作流失败
    r = await run_code("python", nodes["fetch_logs"]["params"]["code"], {"device_id": "", "logs": ""})
    assert r["result"]["ok"] is False and "缺少 deviceId" in r["result"]["note"]
    r = await run_code(
        "python",
        nodes["fetch_logs"]["params"]["code"],
        {"device_id": "SN1", "product_id": "XZ-UNKNOWN", "logs": ""},
    )
    assert r["result"]["ok"] is False and "未识别机型" in r["result"]["note"]
    r = await run_code(
        "python",
        nodes["fetch_logs"]["params"]["code"],
        {
            "device_id": "SN1",
            "product_id": "XZ-SC50",
            "fault_summary": "[]",
            "ticket": {"success": True, "id": 1, "name": "no time"},
            "logs": "",
        },
    )
    assert r["result"]["ok"] is False and "缺少 happenTime" in r["result"]["note"]

    r = await run_code(
        "python",
        nodes["evidence"]["params"]["code"],
        {
            "ticket": {"id": 215261, "code": "WX-1", "deviceId": "SN1", "productId": "XZ-SC50"},
            "comments": {"success": True, "comments": []},
            "assess": {
                "ticket_id": "215261",
                "code": "WX-1",
                "label": "Skywalker 50",
                "device_id": "SN1",
                "product_id": "XZ-SC50",
                "status": 1,
                "status_name": "待处理",
                "fault_count": 0,
                "fault_summary": "[]",
            },
            "parse": {"comment": "【AI工单预检】暂时无法判断。", "status": 6, "evidence": ["无日志"], "next_steps": ["补充日志"]},
            "handoff": "",
            "logs": "some log",
            "fetch_logs": {
                "ok": True,
                "source": "device",
                "summary": "已从设备 SN1 下载 1 个日志文件：xzrobot_app2/_2026-12-19(2312B)",
                "log_root": "/opt/xzrobot/logs",
                "modules": ["xzrobot_app2", "xzrobot_driver2", "xzrobot_gateway2"],
                "excerpt": "### 设备日志文件 xzrobot_app2/_2026-12-19\n[2026-12-19 13:00:04.595][warning] Trigger Fault",
                "files": [
                    {
                        "module": "xzrobot_app2",
                        "date": "2026-12-19",
                        "path": "/opt/xzrobot/logs/xzrobot_app2/_2026-12-19",
                        "bytes": 2312,
                        "lines": 16,
                        "downloaded": True,
                        "excerpt_mode": "时间窗",
                        "window_matched_lines": 8,
                        "excerpt_chars": 1155,
                    }
                ],
                "missing": [],
            },
        },
    )
    ev = r["result"]
    assert ev["read_only"] is True and ev["write_back"] is False
    assert ev["conclusion"].startswith("【AI工单预检】")
    assert "只读预检" in ev["evidence_text"]
    assert ev["suggested_status"] == 6
    assert "已从设备 SN1 下载 1 个日志文件" in ev["log_summary"]
    assert ev["log_source"] == "device"
    assert len(ev["log_files"]) == 1
    assert "Trigger Fault" in ev["evidence_text"]
    assert ev["log_excerpt_chars"] > 0
    assert ev["log_root"] == "/opt/xzrobot/logs"
    assert "取证路径：/opt/xzrobot/logs" in ev["evidence_text"]


async def _publish_draft(client, publisher_headers, workflow):
    r = await client.post(
        "/api/workflows",
        headers=publisher_headers,
        json={
            "name": workflow["name"],
            "description": workflow["description"],
            "version": workflow["version"],
            "category": "能力编排",
            "tags": [],
            "visibility": "internal",
            "workflow": workflow,
        },
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.asyncio
async def test_full_dag_skywalker50_read_only(client, publisher_headers, monkeypatch):
    import app.services.workflows as wfmod

    wf = _workflow()
    cap_id = await _publish_draft(client, publisher_headers, wf)
    calls = []

    class _Cap:
        name = "rosiwit-cloud-ticket"
        type = "mcp"
        status = "published"
        id = "cap-mcp"

    async def _resolve(db, user, name, version=None):
        return _Cap()

    async def _allow(db, user, cap):
        return None

    async def _mcp(db, user, cap, params):
        tool = params["tool"]
        args = params.get("args") or {}
        calls.append((tool, args))
        if tool == "get_ticket":
            return {
                "server": "rosiwit-cloud-ticket",
                "tool": tool,
                "result": {
                    "success": True,
                    "id": int(args["ticket_id"]),
                    "status": 1,
                    "deviceId": "SN100",
                    "productId": "XZ-SC50",
                    "name": "Skywalker 50 扫地机",
                    "faultList": [],
                    "description": "无法建图",
                },
            }
        if tool == "list_ticket_comments":
            return {"server": "rosiwit-cloud-ticket", "tool": tool, "result": {"success": True, "comments": []}}
        raise AssertionError(f"unexpected tool {tool}")

    llm_calls = []
    llm_systems = []

    async def _llm(params, ctx):
        llm_calls.append(ctx)
        llm_systems.append(params.get("system") or "")
        return json.dumps(
            {
                "comment": "【AI工单预检】已查看日志，暂未证明恢复。",
                "status": 6,
                "evidence": ["日志未显示恢复"],
                "next_steps": ["补充建图日志"],
            },
            ensure_ascii=False,
        )

    async def _rag_search(user, *, query, top_k=5, conversation_id="", execution_id=""):
        return {
            "hits": [{"title": "Skywalker 50 回充排查手册", "content": "检查充电桩与对接状态", "score": 0.9}],
            "query": query,
            "ok": True,
        }

    monkeypatch.setattr(wfmod, "resolve_capability", _resolve)
    monkeypatch.setattr(wfmod, "require_runtime_access", _allow)
    monkeypatch.setattr(wfmod, "_call_mcp", _mcp)
    monkeypatch.setattr(wfmod, "_llm_chat", _llm)
    monkeypatch.setattr("app.services.rag_auth.call_rag_search", _rag_search)

    r = await client.post(
        f"/api/workflows/{cap_id}/test",
        headers=publisher_headers,
        json={"input": {"ticket_id": "215261", "logs": "log line", "dry_run": True}},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "succeeded", body
    out = body["outputs"]["end"]
    assert out["ticket_id"] == "215261"
    assert out["family"] == "50"
    assert out["can_process"] is True
    assert out["suggested_status"] == 6
    assert out["conclusion"].startswith("【AI工单预检】")
    assert "只读预检" in out["evidence"]
    assert out["llm_evidence"] == ["日志未显示恢复"]
    assert out["next_steps"] == ["补充建图日志"]
    assert out["read_only"] is True and out["write_back"] is False
    assert out["log_source"] == "caller"
    assert "未重复远程下载" in out["log_summary"]
    assert out["log_root"] == "/opt/xzrobot/logs"
    assert "xzrobot_app2" in out["log_modules"]
    assert len(llm_calls) == 1
    assert "xzrobot-log-diagnosis" in llm_systems[0]
    assert "Skywalker 50" in llm_systems[0]
    assert llm_calls[0]["fetch_logs"]["result"]["source"] == "caller"
    assert "log line" in llm_calls[0]["fetch_logs"]["result"]["excerpt"]
    assert [c[0] for c in calls] == ["get_ticket", "list_ticket_comments"]


@pytest.mark.asyncio
async def test_full_dag_titan810_and_handoff_skip(client, publisher_headers, monkeypatch):
    import app.services.workflows as wfmod

    wf = _workflow()
    cap_id = await _publish_draft(client, publisher_headers, wf)
    calls = []

    class _Cap:
        name = "rosiwit-cloud-ticket"
        type = "mcp"
        status = "published"
        id = "cap-mcp"

    async def _resolve(db, user, name, version=None):
        return _Cap()

    async def _allow(db, user, cap):
        return None

    state = {"status": 1, "comments": [], "productId": "XZ-TITAN810"}

    async def _mcp(db, user, cap, params):
        tool = params["tool"]
        args = params.get("args") or {}
        calls.append((tool, args))
        if tool == "get_ticket":
            product_id = state["productId"]
            return {
                "result": {
                    "success": True,
                    "id": int(args["ticket_id"]),
                    "status": state["status"],
                    "deviceId": "SN200",
                    "productId": product_id,
                    "name": "机器 " + product_id,
                    "faultList": [],
                    "description": "",
                }
            }
        if tool == "list_ticket_comments":
            return {"result": {"success": True, "comments": state["comments"]}}
        raise AssertionError(f"unexpected tool {tool}")

    async def _rag_search(user, *, query, top_k=5, conversation_id="", execution_id=""):
        return {"hits": [{"title": "Titan810 对桩排查", "content": "核对 supplyState 与 dock 日志", "score": 0.8}], "query": query, "ok": True}

    llm_calls = []
    llm_systems = []

    async def _llm(params, ctx):
        llm_calls.append(ctx)
        llm_systems.append(params.get("system") or "")
        return json.dumps(
            {
                "comment": "【AI工单预检】Titan810 日志显示未完成对桩，建议人工核对。",
                "status": 6,
                "evidence": ["dock 日志未出现对桩完成"],
                "next_steps": ["检查充电桩供电"],
            },
            ensure_ascii=False,
        )

    monkeypatch.setattr(wfmod, "resolve_capability", _resolve)
    monkeypatch.setattr(wfmod, "require_runtime_access", _allow)
    monkeypatch.setattr(wfmod, "_call_mcp", _mcp)
    monkeypatch.setattr(wfmod, "_llm_chat", _llm)
    monkeypatch.setattr("app.services.rag_auth.call_rag_search", _rag_search)

    r = await client.post(
        f"/api/workflows/{cap_id}/test",
        headers=publisher_headers,
        json={"input": {"ticket_id": "215262", "logs": "titan log line", "dry_run": True}},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "succeeded", body
    out = body["outputs"]["end"]
    assert out["ticket_id"] == "215262"
    assert out["family"] == "810"
    assert out["label"] == "Titan810"
    assert out["can_process"] is True
    assert out["conclusion"].startswith("【AI工单预检】")
    assert "只读预检" in out["evidence"]
    assert out["suggested_status"] == 6
    assert out["write_back"] is False and out["read_only"] is True
    assert out["log_source"] == "caller"
    assert out["log_root"] == "/userdata/xzrobot/logs"
    assert "titan_app" in out["log_modules"]
    assert out["kb_hit_count"] == 1
    assert "Titan810 对桩排查" in out["evidence"]
    assert len(llm_calls) == 1
    assert "Titan810" in llm_systems[0] and "supplyState" in llm_systems[0]
    assert "/userdata/xzrobot/logs" in llm_systems[0]
    assert llm_calls[0]["fetch_logs"]["result"]["family"] == "810"
    assert llm_calls[0]["fetch_logs"]["result"]["log_root"] == "/userdata/xzrobot/logs"
    assert "titan log line" in llm_calls[0]["fetch_logs"]["result"]["excerpt"]
    assert [c[0] for c in calls] == ["get_ticket", "list_ticket_comments"]

    # 未识别机型 → handoff 模板，不调用 LLM、不下载日志
    state["productId"] = "XZ-UNKNOWN"
    calls.clear()
    llm_calls.clear()
    r = await client.post(
        f"/api/workflows/{cap_id}/test",
        headers=publisher_headers,
        json={"input": {"ticket_id": "215263", "dry_run": True}},
    )
    body = r.json()
    assert body["state"] == "succeeded", body
    out = body["outputs"]["end"]
    assert out["family"] == "other"
    assert "未识别为 Skywalker 50 或 Titan810" in out["conclusion"]
    assert out["suggested_status"] == 6
    assert out["write_back"] is False
    assert out["log_source"] in ("", None)
    assert llm_calls == []
    assert [c[0] for c in calls] == ["get_ticket", "list_ticket_comments"]

    # existing AI comment → skip, still no writes
    state["productId"] = "XZ-TITAN810"
    state["comments"] = [{"content": "【AI工单预检】" + "已有结论" * 10}]
    calls.clear()
    llm_calls.clear()
    r = await client.post(
        f"/api/workflows/{cap_id}/test",
        headers=publisher_headers,
        json={"input": {"ticket_id": "215262"}},
    )
    body = r.json()
    assert body["state"] == "succeeded", body
    assert body["outputs"]["end"]["can_process"] is False
    assert "已有 AI 评论" in body["outputs"]["end"]["skip_reason"]
    assert llm_calls == []
    assert [c[0] for c in calls] == ["get_ticket", "list_ticket_comments"]

    # no ticket_id → clean skip, no mcp calls
    calls.clear()
    r = await client.post(
        f"/api/workflows/{cap_id}/test",
        headers=publisher_headers,
        json={"input": {}},
    )
    body = r.json()
    assert body["state"] == "succeeded", body
    assert body["outputs"]["end"]["selected"] is False
    assert "ticket_id_missing" in body["outputs"]["end"]["poll_reason"]
    assert calls == []


@pytest.mark.asyncio
async def test_webhook_trigger_read_only(client, publisher_headers, admin_headers, monkeypatch):
    import app.services.workflows as wfmod

    wf = _workflow()
    cap_id = await _publish_draft(client, publisher_headers, wf)

    class _Cap:
        name = "rosiwit-cloud-ticket"
        type = "mcp"
        status = "published"
        id = "cap-mcp"

    async def _resolve(db, user, name, version=None):
        return _Cap()

    async def _allow(db, user, cap):
        return None

    async def _mcp(db, user, cap, params):
        tool = params["tool"]
        assert tool in ("get_ticket", "list_ticket_comments")
        return {
            "result": {
                "success": True,
                "id": 215261,
                "status": 2,
                "deviceId": "SN1",
                "productId": "XZ-SC50",
                "name": "Skywalker 50",
                "faultList": [],
                "comments": [],
            }
        }

    async def _llm(params, ctx):
        return '{"comment":"【AI工单预检】webhook 预检完成","status":6}'

    monkeypatch.setattr(wfmod, "resolve_capability", _resolve)
    monkeypatch.setattr(wfmod, "require_runtime_access", _allow)
    monkeypatch.setattr(wfmod, "_call_mcp", _mcp)
    monkeypatch.setattr(wfmod, "_llm_chat", _llm)

    # publish so trigger endpoint accepts it
    r = await client.post(f"/api/publish/capabilities/{cap_id}/submit", headers=publisher_headers)
    assert r.status_code == 200, r.text
    r = await client.post(
        f"/api/admin/capabilities/{cap_id}/review",
        headers=admin_headers,
        json={"action": "approve", "comment": "ok"},
    )
    assert r.status_code == 200, r.text

    r = await client.post(
        "/api/runtime/workflows/bms-ticket-auto/trigger",
        headers={"X-Workflow-Token": wf["trigger"]["token"]},
        json={"input": {"ticket_id": "215261", "source": "rosiwit_cloud_event"}},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "succeeded", body
    out = body["outputs"]["end"]
    assert out["family"] == "50"
    assert out["conclusion"].startswith("【AI工单预检】")
    assert out["write_back"] is False

    # wrong token rejected
    r = await client.post(
        "/api/runtime/workflows/bms-ticket-auto/trigger",
        headers={"X-Workflow-Token": "wrong"},
        json={"input": {"ticket_id": "215261"}},
    )
    assert r.status_code == 401

"""工作流引擎（Dify 式编排器 MVP）：DAG 并行调度 + 条件分支 + 迭代 + 变量传递。

节点类型：
    start          起始节点(声明可用输入字段)；输出 = 执行入参
    end            结束节点(声明输出映射)；作为工作流最终结果
    llm            调用市场配置的 LLM（system/prompt 模板）
    http           发起 HTTP 请求
    if_else        条件判断，向下游按 true/false 分支（边 condition）
    iteration      对数组逐项执行 body 子节点
    template       模板渲染（纯文本/JSON 变换）
    tool/agent/skill/mcp  复用市场能力（沙箱执行 / A2A 委派 / 技能激活 / MCP 下发）

变量模板：${input.key} 引用入参；${nodeId.field} 引用前序节点输出；
单值形如 ${nodeId.field} 时保留原始类型（数组/对象），否则内插为字符串。
边 condition：仅 if_else 源节点使用，取 'true'/'false'；未标注的边恒激活。
"""

import asyncio
import contextlib
import contextvars
import io
import json
import re
import time
import zipfile
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.a2a.protocol import extract_text
from app.a2a.service import send_task
from app.config import get_settings
from app.models import Capability, User, WorkflowConversation, WorkflowExecution
from app.permissions import require_runtime_access, require_workflow_run
from app.services.marketplace import (
    activate_skill,
    install_mcp,
    invoke_tool,
    record_usage,
    resolve_capability,
)
from app.services import workflow_cancel, workflow_obs
from app.services.workflow_obs import ProgressSink
from app.storage import get_storage

_TEMPLATE_RE = re.compile(r"\$\{([^}]+)\}")
# Dify 变量语法 {{#node.field#}}：统一转成内部 ${node.field}
_DIFY_RE = re.compile(r"\{\{#([^#]+)#\}\}")
_MARKET_TYPES = {"tool", "agent", "skill", "mcp"}
# 需要 node["capability"] 的节点类型（含工作流互调节点）
_REQUIRE_CAPABILITY = _MARKET_TYPES | {"workflow"}
_NODE_TYPES = _MARKET_TYPES | {
    "start", "end", "llm", "http", "if_else", "iteration", "template",
    "question_classifier", "parameter_extractor", "list_operator", "doc_extractor",
    "variable_aggregator", "variable_assigner", "loop", "answer", "knowledge_retrieval", "code",
    "approval", "workflow",
}
# Dify 节点名(连字符) → 内部名(下划线)；对齐 Dify 同时不改内部实现
_TYPE_ALIASES = {
    "if-else": "if_else",
    "http-request": "http",
    "template-transform": "template",
    "question-classifier": "question_classifier",
    "parameter-extractor": "parameter_extractor",
    "list-operator": "list_operator",
    "doc-extractor": "doc_extractor",
    "variable-aggregator": "variable_aggregator",
    "variable-assigner": "variable_assigner",
    "knowledge-retrieval": "knowledge_retrieval",
    "human-approval": "approval",
}
_MAX_PARALLEL = 4
# 工作流嵌套调用（workflow 节点 / workflow-as-tool）的调用栈与深度上限
_MAX_WORKFLOW_DEPTH = 5
_WF_STACK: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "wf_call_stack", default=()
)


def _canon_type(t: Any) -> str:
    return _TYPE_ALIASES.get(str(t or ""), str(t or ""))


# 与 frontend format.js 的节点名一致，提交失败时写给作者看
_TYPE_LABELS = {
    "start": "开始",
    "end": "结束",
    "answer": "回复",
    "llm": "LLM",
    "agent": "Agent",
    "tool": "编排函数",
    "skill": "技能",
    "mcp": "连接器",
    "workflow": "编排",
    "approval": "审批",
    "http": "HTTP",
    "code": "代码",
    "if_else": "条件",
    "knowledge_retrieval": "知识检索",
}


def _node_label(node: dict[str, Any]) -> str:
    return _TYPE_LABELS.get(_canon_type(node.get("type")), str(node.get("id") or "节点"))


def workflow_publish_issues(definition: dict[str, Any] | None) -> list[str]:
    """提交审核前的画布检查。保存草稿不调用。

    单个节点可以没有连线（直接执行）。两个及以上节点必须落在同一条无向连通分量里，
    否则「开始」和「结束」会各自跑完、流程并没有串起来。文案与 format.js 保持一致。
    """
    nodes = definition.get("nodes") if isinstance(definition, dict) else None
    if not isinstance(nodes, list):
        nodes = []
    listed = [n for n in nodes if isinstance(n, dict) and n.get("id")]
    if not listed:
        return ["画布还没有节点。加上节点并连线后再提交审核。"]
    if len(listed) < 2:
        return []
    parent = {str(n["id"]): str(n["id"]) for n in listed}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: str, b: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    edges = definition.get("edges") if isinstance(definition, dict) else None
    for edge in edges or []:
        if not isinstance(edge, dict):
            continue
        src, dst = str(edge.get("from") or ""), str(edge.get("to") or "")
        if src in parent and dst in parent:
            union(src, dst)
    groups: dict[str, list[dict[str, Any]]] = {}
    for node in listed:
        groups.setdefault(find(str(node["id"])), []).append(node)
    if len(groups) <= 1:
        return []
    sizes = list(groups.values())
    largest = max(len(group) for group in sizes)
    leaders = [group for group in sizes if len(group) == largest]
    loose = listed if len(leaders) > 1 else [node for group in sizes if len(group) < largest for node in group]
    loose_ids = {str(node["id"]) for node in loose}
    labels: list[str] = []
    for node in listed:
        if str(node["id"]) not in loose_ids:
            continue
        label = _node_label(node)
        if label not in labels:
            labels.append(label)
    shown = "、".join(labels) or "节点"
    return [f"这些节点还没有连成一条流程：{shown}。连好后再提交审核。"]


def workflow_validation_report(definition: dict[str, Any] | None) -> dict[str, Any]:
    """写入 capabilities.validation_report，供审核清单自动勾上结构项。"""
    errors = workflow_publish_issues(definition)
    return {
        "ok": not errors,
        "errors": errors,
        "warnings": [],
        "files": ["workflow.json", "README.md"],
    }


def load_workflow_definition(cap: Capability, require_nodes: bool = True) -> dict[str, Any]:
    if not cap.artifacts:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"工作流 {cap.name} 未上传能力包")
    content = get_storage().open(cap.artifacts[-1].uri).read()
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as zf:
            raw = zf.read("workflow.json")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "工作流包缺少 workflow.json") from exc
    try:
        definition = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "workflow.json 不是合法 JSON") from exc
    validate_definition(definition, require_nodes=require_nodes)
    return definition


def _validate_nodes(nodes: list, require_capability: bool = True) -> list[str]:
    node_ids: list[str] = []
    for node in nodes:
        if not isinstance(node, dict) or not node.get("id") or not node.get("type"):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "每个节点必须包含 id 与 type")
        ntype = _canon_type(node["type"])
        if ntype not in _NODE_TYPES:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"节点 {node['id']} 类型未知：{ntype}（可选 {sorted(_NODE_TYPES)}）",
            )
        if ntype in _REQUIRE_CAPABILITY and not node.get("capability"):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, f"节点 {node['id']}（{ntype}）缺少 capability"
            )
        # iteration 的 body 递归校验
        if ntype == "iteration":
            body = node.get("body") or (node.get("params") or {}).get("body")
            if isinstance(body, list):
                _validate_nodes(body, require_capability=require_capability)
        node_ids.append(node["id"])
    if len(set(node_ids)) != len(node_ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "节点 id 不能重复")
    return node_ids


def validate_definition(definition: dict[str, Any], require_nodes: bool = True) -> list[str]:
    """校验节点/边并返回拓扑顺序；非法或存在环时抛 422。"""
    nodes = definition.get("nodes")
    if not isinstance(nodes, list):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "workflow.json 必须包含非空 nodes")
    if not nodes and require_nodes:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "workflow.json 必须包含非空 nodes")

    node_ids = _validate_nodes(nodes)

    edges = definition.get("edges") or []
    if not isinstance(edges, list):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "edges 必须是列表")
    id_set = set(node_ids)
    adjacency: dict[str, list[str]] = {nid: [] for nid in node_ids}
    indegree: dict[str, int] = {nid: 0 for nid in node_ids}
    for edge in edges:
        src, dst = edge.get("from"), edge.get("to")
        if src not in id_set or dst not in id_set:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, f"边 {src} -> {dst} 引用了不存在的节点"
            )
        adjacency[src].append(dst)
        indegree[dst] += 1

    # Kahn 拓扑排序，检测环
    queue = [nid for nid, deg in indegree.items() if deg == 0]
    order: list[str] = []
    while queue:
        nid = queue.pop(0)
        order.append(nid)
        for nxt in adjacency[nid]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if len(order) != len(node_ids):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "工作流存在环，无法执行")
    return order


def _resolve_path(ctx: dict[str, Any], path: str) -> Any:
    cur: Any = ctx
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            return None
    return cur


def render_value(value: Any, ctx: dict[str, Any]) -> Any:
    """递归渲染 ${path} 模板；整串恰为一个 ${path} 时保留原始类型。"""
    if isinstance(value, dict):
        return {k: render_value(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render_value(v, ctx) for v in value]
    if isinstance(value, str):
        if "{{#" in value:
            value = _DIFY_RE.sub(lambda m: "${" + m.group(1).strip() + "}", value)
        exact = _TEMPLATE_RE.fullmatch(value)
        if exact:
            return _resolve_path(ctx, exact.group(1).strip())
        return _TEMPLATE_RE.sub(lambda m: _stringify(_resolve_path(ctx, m.group(1).strip())), value)
    return value


def _extract_json(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[-1].rsplit("```", 1)[0]
    return t.strip()


def _mcp_tool_prefix(name: str) -> str:
    return re.sub(r"[^0-9A-Za-z_]", "_", name)[:32] or "mcp"


def _stringify(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (str, int, float, bool)):
        return str(v)
    return json.dumps(v, ensure_ascii=False)


_AGENT_EXTRA_TYPES = (("skills", "skill"), ("tools", "tool"), ("mcps", "mcp"))


def _agent_extra_deps(params: dict[str, Any]) -> list[dict[str, str]]:
    """agent 节点内联绑定的额外能力 → 依赖清单（供 run_agent 合并到专家包依赖）。"""
    deps: list[dict[str, str]] = []
    for bucket, typ in _AGENT_EXTRA_TYPES:
        for item in params.get(bucket) or []:
            name = item if isinstance(item, str) else (item or {}).get("name")
            if name:
                deps.append({"name": str(name), "type": typ})
    return deps


def normalize_start_fields(fields: Any) -> list[dict[str, Any]]:
    """把 start 节点 fields 统一成富字段列表（兼容纯字符串与对象混用）。"""
    out: list[dict[str, Any]] = []
    if not isinstance(fields, list):
        return out
    for f in fields:
        if isinstance(f, str):
            key = f.strip()
            if key:
                out.append(
                    {"key": key, "label": key, "type": "text", "required": False, "default": ""}
                )
        elif isinstance(f, dict):
            key = str(f.get("key") or f.get("name") or "").strip()
            if not key:
                continue
            out.append(
                {
                    "key": key,
                    "label": str(f.get("label") or key),
                    "type": str(f.get("type") or "text"),
                    "required": bool(f.get("required", False)),
                    "default": f.get("default", ""),
                    "options": f.get("options") if isinstance(f.get("options"), list) else [],
                    "placeholder": str(f.get("placeholder") or ""),
                }
            )
    return out


def extract_display_config(definition: dict[str, Any]) -> dict[str, Any]:
    """提取 workflow.json 顶层的展示声明（运行列表/详情如何展示 end 输出）。

    结构（全部可选）::

        "display": {
          "title": "工单 {ticket_id} · {label}",
          "fields": [
            {"key": "conclusion", "label": "结论"},
            {"key": "evidence", "label": "取证", "format": "pre"}
          ]
        }

    未声明时返回空 dict，由消费方回退到原始 JSON 展示。
    """
    raw = definition.get("display") if isinstance(definition, dict) else None
    if not isinstance(raw, dict):
        return {}
    fields: list[dict[str, str]] = []
    for item in raw.get("fields") or []:
        if isinstance(item, str) and item.strip():
            key = item.strip()
            fields.append({"key": key, "label": key, "format": "auto"})
        elif isinstance(item, dict) and str(item.get("key") or "").strip():
            key = str(item["key"]).strip()
            fmt = str(item.get("format") or "auto").strip().lower() or "auto"
            fields.append(
                {
                    "key": key,
                    "label": str(item.get("label") or key),
                    "format": fmt,
                }
            )
    title = str(raw.get("title") or "").strip()
    if not title and not fields:
        return {}
    return {"title": title, "fields": fields}


def load_workflow_display(cap: Capability) -> dict[str, Any]:
    """读取工作流能力包内的 display 声明；读不到/解析失败按空配置处理。"""
    try:
        return extract_display_config(load_workflow_definition(cap))
    except Exception:  # noqa: BLE001
        return {}


def public_trigger_config(trigger: Any) -> dict[str, Any]:
    """对外返回的 trigger 配置：Webhook 令牌由后端保管，不再随定义下发。"""
    if not isinstance(trigger, dict):
        return {}
    out = dict(trigger)
    if str(out.get("type") or "") == "webhook":
        out.pop("token", None)
    return out


def extract_run_meta(definition: dict[str, Any]) -> dict[str, Any]:
    """从 workflow 定义提取"对外运行"元信息：形态 / 输入字段 / 输出 / 触发。"""
    nodes = definition.get("nodes") or []
    start = next((n for n in nodes if _canon_type(n.get("type")) == "start"), None)
    fields = (
        normalize_start_fields((start.get("params") or {}).get("fields")) if start else []
    )
    outputs: dict[str, str] = {}
    for n in nodes:
        if _canon_type(n.get("type")) == "end":
            outs = (n.get("params") or {}).get("outputs")
            if isinstance(outs, dict):
                outputs = {str(k): _stringify(v) for k, v in outs.items()}
            break
    presentation = definition.get("presentation")
    explicit = (
        str((presentation or {}).get("mode") or "auto").lower()
        if isinstance(presentation, dict)
        else "auto"
    )
    engine_mode = str(definition.get("mode") or "").lower()
    if explicit in ("chat", "form", "automation"):
        shape = explicit
    elif engine_mode == "chat":
        shape = "chat"
    elif fields:
        shape = "form"
    elif definition.get("trigger"):
        shape = "automation"
    else:
        shape = "form"
    return {
        "shape": shape,
        "engine_mode": engine_mode,
        "input_fields": fields,
        "outputs": outputs,
        "trigger": public_trigger_config(definition.get("trigger")),
    }


def collect_answers(nodes: dict[str, Any], outputs: dict[str, Any]) -> str:
    """汇总 answer 节点输出为会话回复（按节点声明顺序）。"""
    parts: list[str] = []
    for nid, node in nodes.items():
        if _canon_type(node.get("type")) != "answer":
            continue
        out = outputs.get(nid)
        val = out.get("answer") if isinstance(out, dict) else out
        if val not in (None, ""):
            parts.append(_stringify(val))
    return "\n".join(parts)


def _eval_condition(cond: dict[str, Any], ctx: dict[str, Any]) -> bool:
    op = str(cond.get("operator") or "eq")
    left = render_value(cond.get("left"), ctx)
    right = render_value(cond.get("right"), ctx)

    def _num(v: Any) -> float | None:
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    if op == "eq":
        return str(left) == str(right)
    if op == "ne":
        return str(left) != str(right)
    if op == "contains":
        return str(right) in str(left or "")
    if op == "not_empty":
        return left not in (None, "", [], {})
    if op == "empty":
        return left in (None, "", [], {})
    if op == "regex":
        try:
            return re.search(str(right), str(left or "")) is not None
        except re.error:
            return False
    ln, rn = _num(left), _num(right)
    if ln is None or rn is None:
        return False
    if op == "gt":
        return ln > rn
    if op == "lt":
        return ln < rn
    if op == "ge":
        return ln >= rn
    if op == "le":
        return ln <= rn
    return False


async def _llm_chat(params: dict[str, Any], ctx: dict[str, Any]) -> str:
    from app.services.agent_runtime.llm import LLMCapabilityExecutor
    from app.services.capability_secrets import is_service_identity
    from app.services.router_key import personal_gateway_credentials

    s = get_settings()
    runtime = ctx.get("__runtime") if isinstance(ctx.get("__runtime"), dict) else {}
    db = runtime.get("db")
    user = runtime.get("user")
    system = str(render_value(params.get("system") or "", ctx) or "")
    prompt = str(render_value(params.get("prompt") or params.get("text") or "", ctx) or "")
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    temperature = params.get("temperature")
    temperature = float(temperature) if isinstance(temperature, (int, float)) else None
    if db is not None and user is not None:
        if is_service_identity(user):
            if not (s.llm_base_url and s.llm_api_key and s.llm_model):
                raise HTTPException(
                    status.HTTP_502_BAD_GATEWAY,
                    "LLM 节点未配置：请设置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL",
                )
            credentials = (
                s.llm_base_url,
                s.llm_api_key,
                str(params.get("model") or s.llm_model),
            )
        else:
            personal = personal_gateway_credentials(user)
            if not personal:
                raise HTTPException(
                    status.HTTP_503_SERVICE_UNAVAILABLE,
                    "LLM 节点缺少个人 Gateway 密钥，请先完成企业登录或个人网关密钥配置",
                )
            credentials = (
                personal[0],
                personal[1],
                str(params.get("model") or personal[2]),
            )
        executor = LLMCapabilityExecutor(
            db, user, credentials=credentials, temperature=temperature
        )
    else:
        if not (s.llm_base_url and s.llm_api_key and s.llm_model):
            raise HTTPException(
                status.HTTP_502_BAD_GATEWAY,
                "LLM 节点未配置：请设置 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL",
            )
        executor = LLMCapabilityExecutor(
            None,
            None,
            credentials=(
                s.llm_base_url,
                s.llm_api_key,
                str(params.get("model") or s.llm_model),
            ),
            temperature=temperature,
        )
    return await executor.chat_text(messages)


async def _http_request(params: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    method = str(params.get("method") or "GET").upper()
    url = str(render_value(params.get("url") or "", ctx) or "")
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"http 节点 url 非法：{url!r}")
    headers = render_value(params.get("headers") or {}, ctx)
    timeout = float(params.get("timeout_seconds") or 60)
    kwargs: dict[str, Any] = {}
    # 空 body/params 不下发（编辑器默认会生成空对象/空串）
    if params.get("body") not in (None, {}, "", []):
        kwargs["json"] = render_value(params["body"], ctx)
    if params.get("params") not in (None, {}, "", []):
        kwargs["params"] = render_value(params["params"], ctx)
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.request(method, url, headers=headers or None, **kwargs)
    try:
        body: Any = resp.json()
    except ValueError:
        body = resp.text[:100000]
    return {"status": resp.status_code, "body": body}


async def _knowledge_retrieval(
    params: dict[str, Any],
    ctx: dict[str, Any],
    user: User | None = None,
) -> dict[str, Any]:
    """知识库检索：按调用者用户身份 OBO 调 RAG /api/search（与 agent knowledge_search 对齐）。

    不再使用共享 MARKET_RAG_TOKEN；无用户 token / 服务身份 → fail-closed 提示登录。
    """
    from app.services.rag_auth import call_rag_search

    query = str(
        render_value(params.get("query") or (ctx.get("input") or {}).get("query") or "", ctx) or ""
    )
    top_k = int(params.get("top_k") or 5)
    sys = ctx.get("sys") if isinstance(ctx.get("sys"), dict) else {}
    return await call_rag_search(
        user,
        query=query,
        top_k=top_k,
        conversation_id=str(sys.get("conversation_id") or ""),
        execution_id=str(sys.get("execution_id") or ""),
    )


async def _call_mcp(db: AsyncSession, user: User, cap: Capability, params: dict[str, Any]) -> dict[str, Any]:
    """调用市场 MCP 能力的工具（复用 MCPBridge 连接 + call）。

    必须与 /api/runtime/mcp/* 同口径：先做运行时准入，再按 binding 解析个人凭据；
    否则工作流会成为普通用户使用平台凭据的旁路。
    """
    from app.services.capability_secrets import (
        is_user_bound,
        require_user_bound_env,
        resolve_capability_env,
    )
    from app.services.mcp_bridge import MCPBridge
    from app.services.mcp_gateway import load_gateway_config_by_name

    tool = str(params.get("tool") or "").strip()
    if not tool:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "mcp 节点 op=call 需要 tool")
    args = params.get("args") or {}
    if not isinstance(args, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "mcp 节点 args 必须是对象")

    async def _gw(name: str):
        try:
            return await load_gateway_config_by_name(db, name)
        except Exception:  # noqa: BLE001
            return None

    await require_runtime_access(user, cap, db)
    try:
        env = await resolve_capability_env(db, cap.name)
    except Exception:  # noqa: BLE001
        env = {}
    user_env: dict[str, str] = {}
    if is_user_bound(cap):
        # 个人凭据优先；market 管理员平台兜底；普通用户缺凭据 403。
        # 这里不能让异常被上面的 broad except 吞掉。
        user_env = await require_user_bound_env(db, cap, user, platform_env=env)

    owner = f"user:{getattr(user, 'id', '') or ''}"
    bridge = MCPBridge(gateway_loader=_gw, owner_key=owner)
    try:
        info = await bridge.connect_capability(cap.name, cap, env=env, user_env=user_env)
        if not info.get("connected"):
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"MCP {cap.name} 连接失败：{info.get('error')}")
        exposed = f"mcp_{_mcp_tool_prefix(cap.name)}_{tool}"
        if not bridge.has_tool(exposed):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"MCP {cap.name} 无工具 {tool}（可用：{', '.join(bridge.tool_names)}）",
            )
        text = await bridge.call(exposed, args)
    finally:
        await bridge.close()
    try:
        parsed: Any = json.loads(text)
    except Exception:  # noqa: BLE001
        parsed = text
    return {"server": cap.name, "tool": tool, "result": parsed}


async def _execute_node(
    db: AsyncSession,
    user: User,
    node: dict[str, Any],
    ctx: dict[str, Any],
) -> dict[str, Any]:
    """执行单个节点，返回 {output, branch?}。"""
    ntype = _canon_type(node["type"])
    params = render_value(node.get("params") or {}, ctx)

    if ntype in _MARKET_TYPES:
        cap = await resolve_capability(db, user, node["capability"], node.get("version") or None)
        # 节点能力与 /api/runtime/* 同口径：作者/已加入/管理员才可执行。
        await require_runtime_access(user, cap, db)
        if ntype == "tool":
            result = await invoke_tool(db, user, cap, params)
            if result.get("status") == "error":
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"工具 {cap.name} 执行失败：{result.get('error')}")
            return {"output": result}
        if ntype == "agent":
            task_text = str(params.get("task") or params.get("text") or "")
            task = await send_task(
                db, user, cap,
                client_task_id=f"wf-{node['id']}",
                message={"role": "user", "parts": [{"type": "text", "text": task_text}]},
                metadata={"source": "workflow", "node": node["id"]},
                extra_deps=_agent_extra_deps(params),
            )
            text = extract_text(task.output_message or {}) if task.output_message else ""
            return {"output": {"task_id": task.id, "state": task.state, "text": text, "agent": cap.name}}
        if ntype == "skill":
            return {"output": await activate_skill(db, user, cap, str(params.get("context") or ""))}
        if ntype == "mcp":
            p = node.get("params") or {}
            if str(p.get("op") or "").lower() == "call" or p.get("tool"):
                return {"output": await _call_mcp(db, user, cap, params)}
            return {"output": await install_mcp(db, user, cap, params.get("config") or {})}

    if ntype == "workflow":
        sub_cap = await resolve_capability(
            db, user, node["capability"], node.get("version") or None
        )
        await require_workflow_run(user, sub_cap, db)
        if sub_cap.type != "workflow":
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, f"{node['capability']} 不是工作流"
            )
        sub_input = render_value((node.get("params") or {}).get("input") or {}, ctx)
        if not isinstance(sub_input, dict):
            sub_input = {"input": sub_input}
        parent_id = ""
        sys = ctx.get("sys") if isinstance(ctx.get("sys"), dict) else {}
        parent_id = str(sys.get("execution_id") or "")
        sub = await execute_workflow(
            db, user, sub_cap, sub_input, parent_execution_id=parent_id
        )
        return {
            "output": {
                "execution_id": sub.id,
                "child_execution_id": sub.id,
                "state": sub.state,
                "outputs": sub.outputs,
                "error": sub.error or "",
            }
        }

    if ntype == "start":
        fields = (node.get("params") or {}).get("fields")
        data = ctx.get("input") or {}
        keys = [f["key"] for f in normalize_start_fields(fields)]
        if keys:
            return {"output": {k: data.get(k) for k in keys}}
        return {"output": data}
    if ntype == "end":
        mapping = (node.get("params") or {}).get("outputs") or {}
        return {"output": render_value(mapping, ctx)}
    if ntype == "llm":
        text = await _llm_chat(node.get("params") or {}, ctx)
        return {"output": {"text": text}}
    if ntype == "http":
        return {"output": await _http_request(node.get("params") or {}, ctx)}
    if ntype == "template":
        raw = (node.get("params") or {}).get("template")
        if raw is None:
            raw = (node.get("params") or {}).get("output")
        rendered = render_value(raw, ctx)
        return {"output": {"text": _stringify(rendered), "value": rendered}}
    if ntype == "if_else":
        p = node.get("params") or {}
        conds = p.get("conditions") if isinstance(p.get("conditions"), list) else []
        if not conds and (p.get("left") is not None or p.get("operator")):
            conds = [{k: p.get(k) for k in ("left", "operator", "right")}]
        results = [_eval_condition(c, ctx) for c in conds if isinstance(c, dict)]
        logic = str(p.get("logic") or "and").lower()
        result = (all(results) if logic == "and" else any(results)) if results else False
        return {"output": {"result": result}, "branch": "true" if result else "false"}
    if ntype == "iteration":
        body = node.get("body") or (node.get("params") or {}).get("body") or []
        items = render_value((node.get("params") or {}).get("items"), ctx)
        if items is None:
            items = []
        if not isinstance(items, list):
            items = [items]
        results: list[Any] = []
        for idx, item in enumerate(items):
            subctx: dict[str, Any] = {**ctx, "item": item, "index": idx}
            last: Any = None
            for bn in body if isinstance(body, list) else []:
                sub = await _execute_node(db, user, bn, subctx)
                last = sub.get("output")
                subctx[bn["id"]] = last
            results.append(last)
        return {"output": {"items": results, "count": len(results)}}
    if ntype == "question_classifier":
        p = node.get("params") or {}
        classes = p.get("classes") if isinstance(p.get("classes"), list) else []
        query = str(render_value(p.get("query") or (ctx.get("input") or {}).get("query") or "", ctx) or "")
        roster = "\n".join(
            f'- {c.get("id")}: {c.get("name", "")} — {c.get("description", "")}'
            for c in classes if isinstance(c, dict)
        )
        prompt = (
            "根据用户输入，从下列类别中选择最合适的一个。只返回 JSON {\"id\": \"<类别id>\"}。\n\n"
            f"类别：\n{roster}\n\n用户输入：\n{query}"
        )
        cid = None
        try:
            cid = json.loads(_extract_json(await _llm_chat({"prompt": prompt}, ctx))).get("id")
        except Exception:  # noqa: BLE001
            cid = None
        valid = {str(c.get("id")) for c in classes if isinstance(c, dict)}
        if str(cid) not in valid:
            cid = next(iter(valid)) if valid else "default"
        cname = next((c.get("name") for c in classes if isinstance(c, dict) and str(c.get("id")) == str(cid)), "")
        return {"output": {"class_id": cid, "class_name": cname}, "branch": str(cid)}
    if ntype == "parameter_extractor":
        p = node.get("params") or {}
        defs = p.get("parameters") if isinstance(p.get("parameters"), list) else []
        query = str(render_value(p.get("query") or (ctx.get("input") or {}).get("query") or "", ctx) or "")
        prompt = (
            "从用户输入中抽取下列参数，只返回 JSON 对象（键为参数名）。\n"
            f"参数定义：{json.dumps(defs, ensure_ascii=False)}\n用户输入：{query}"
        )
        extracted = {}
        try:
            parsed = json.loads(_extract_json(await _llm_chat({"prompt": prompt}, ctx)))
            if isinstance(parsed, dict):
                extracted = parsed
        except Exception:  # noqa: BLE001
            extracted = {}
        return {"output": {"params": extracted}}
    if ntype == "list_operator":
        p = node.get("params") or {}
        data = render_value(p.get("list"), ctx)
        if not isinstance(data, list):
            data = [] if data is None else [data]
        op = str(p.get("operation") or "head").lower()
        count = int(p.get("count") or 1)
        key = p.get("key")
        if op == "length":
            result: Any = len(data)
        elif op == "head":
            result = data[:count]
        elif op == "tail":
            result = data[-count:] if count > 0 else []
        elif op == "unique":
            uniq: list[Any] = []
            for item in data:
                if item not in uniq:
                    uniq.append(item)
            result = uniq
        elif op == "filter":
            want = str(render_value(p.get("value"), ctx))
            result = [x for x in data if isinstance(x, dict) and str(x.get(key)) == want]
        elif op == "sort":
            rev = str(p.get("order") or "asc").lower() == "desc"
            try:
                result = sorted(data, key=lambda x: (x.get(key) if isinstance(x, dict) and key else x), reverse=rev)
            except Exception:  # noqa: BLE001
                result = data
        else:
            result = data
        return {"output": {"result": result, "count": len(result) if isinstance(result, list) else 1}}
    if ntype == "doc_extractor":
        p = node.get("params") or {}
        raw = render_value(p.get("text") if p.get("text") is not None else p.get("content"), ctx)
        text = raw if isinstance(raw, str) else _stringify(raw)
        out: dict[str, Any] = {"text": text}
        try:
            out["json"] = json.loads(text)
        except Exception:  # noqa: BLE001
            pass
        return {"output": out}
    if ntype == "variable_aggregator":
        p = node.get("params") or {}
        var_list = p.get("variables") if isinstance(p.get("variables"), list) else []
        vals = [render_value(v, ctx) for v in var_list]
        mode = str(p.get("mode") or "first").lower()
        if mode == "append":
            agg: Any = vals
        elif mode == "concat":
            agg = "".join(_stringify(x) for x in vals if x not in (None, ""))
        else:
            agg = next((x for x in vals if x not in (None, "", [], {})), (vals[0] if vals else None))
        return {"output": {"result": agg}}
    if ntype == "variable_assigner":
        p = node.get("params") or {}
        assigns = p.get("assignments") if isinstance(p.get("assignments"), dict) else {}
        rendered = {k: render_value(v, ctx) for k, v in assigns.items()}
        conv = ctx.setdefault("conversation", {})
        if isinstance(conv, dict):
            conv.update(rendered)
        return {"output": {"assigned": rendered}}
    if ntype == "loop":
        p = node.get("params") or {}
        body = node.get("body") or p.get("body") or []
        max_it = int(p.get("max_iterations") or 10)
        times = p.get("times")
        while_cond = p.get("while")
        loop_results: list[Any] = []
        for i in range(max_it):
            if isinstance(times, int) and i >= times:
                break
            if isinstance(while_cond, dict) and not _eval_condition(while_cond, {**ctx, "results": loop_results}):
                break
            subctx: dict[str, Any] = {**ctx, "index": i, "results": loop_results}
            last: Any = None
            for bn in body if isinstance(body, list) else []:
                sub = await _execute_node(db, user, bn, subctx)
                last = sub.get("output")
                subctx[bn["id"]] = last
            loop_results.append(last)
        return {"output": {"results": loop_results, "count": len(loop_results)}}
    if ntype == "answer":
        p = node.get("params") or {}
        val = render_value(p.get("answer") if p.get("answer") is not None else p.get("template"), ctx)
        return {"output": {"answer": val}}
    if ntype == "knowledge_retrieval":
        return {"output": await _knowledge_retrieval(node.get("params") or {}, ctx, user)}
    if ntype == "code":
        from app.services.sandbox import run_code

        p = node.get("params") or {}
        code = str(p.get("code") or "")
        inputs = render_value(p.get("inputs") or {}, ctx)
        if not isinstance(inputs, dict):
            inputs = {"inputs": inputs}
        try:
            res = await run_code(
                str(p.get("language") or "python"), code, inputs, int(p.get("timeout_seconds") or 30)
            )
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, f"code 执行失败: {exc}")
        return {"output": res}
    if ntype == "approval":
        p = node.get("params") or {}
        return {
            "wait": {
                "node_id": node["id"],
                "title": str(render_value(p.get("title") or "待审批", ctx) or "待审批"),
                "description": str(render_value(p.get("description") or "", ctx) or ""),
                "assignee": str(p.get("assignee") or ""),
                "timeout_seconds": int(p.get("timeout_seconds") or 0),
            }
        }

    raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"未知节点类型 {ntype}")


async def _load_conversation_history(
    db: AsyncSession, conversation: WorkflowConversation, limit: int
) -> list[dict[str, str]]:
    """按会话载入最近 history（user 提问 + assistant 回复），从旧到新。"""
    if limit <= 0:
        return []
    rows = list(
        (
            await db.scalars(
                select(WorkflowExecution)
                .where(
                    WorkflowExecution.conversation_id == conversation.id,
                    WorkflowExecution.workflow_id == conversation.workflow_id,
                )
                .order_by(WorkflowExecution.created_at.desc())
                .limit(limit)
            )
        ).all()
    )
    turns: list[dict[str, str]] = []
    for ex in reversed(rows):
        query = ""
        if isinstance(ex.input_data, dict):
            query = str(ex.input_data.get("query") or "")
        answer = ""
        if isinstance(ex.outputs, dict):
            answer = str(ex.outputs.get("_answer") or "")
        if query:
            turns.append({"role": "user", "content": query})
        if answer:
            turns.append({"role": "assistant", "content": answer})
    return turns


def _index_edges(
    nodes: dict[str, Any], edges: list[dict[str, Any]]
) -> tuple[dict[str, list[int]], dict[str, list[int]]]:
    incoming: dict[str, list[int]] = {nid: [] for nid in nodes}
    outgoing: dict[str, list[int]] = {nid: [] for nid in nodes}
    for i, e in enumerate(edges):
        incoming[e["to"]].append(i)
        outgoing[e["from"]].append(i)
    return incoming, outgoing


def _build_ctx(
    input_data: dict[str, Any],
    history: list[dict[str, str]],
    conv_vars: dict[str, Any],
    conversation_id: str = "",
    execution_id: str = "",
) -> dict[str, Any]:
    return {
        "input": input_data,
        "sys": {
            "query": input_data.get("query") if isinstance(input_data, dict) else "",
            "now": time.strftime("%Y-%m-%d %H:%M:%S"),
            "history": history,
            "conversation_id": conversation_id,
            "execution_id": execution_id,
        },
        "history": history,
        "conversation": dict(conv_vars or {}),
    }


async def _run_schedule(
    db: AsyncSession,
    user: User,
    nodes: dict[str, Any],
    edges: list[dict[str, Any]],
    incoming: dict[str, list[int]],
    outgoing: dict[str, list[int]],
    ctx: dict[str, Any],
    state: dict[str, Any],
    execution: WorkflowExecution,
    overall_timeout: int = 0,
    on_error: str = "fail",
    *,
    on_progress: ProgressSink | None = None,
    t0_mono: float | None = None,
) -> None:
    """推进 DAG 直到完成 / 失败 / 出现审批等待；就地更新 state。

    出现审批等待时把对应节点置 'waiting' 并记录 pending、execution.state='waiting'，
    之后可经 resume_workflow 续跑。
    """
    node_states = state["node_states"]
    edge_active = state["edge_active"]
    outputs = state["outputs"]
    pending: list[dict[str, Any]] = state.setdefault("pending", [])
    t0 = t0_mono if t0_mono is not None else time.monotonic()
    wave_tasks: list[asyncio.Task] = []

    def _skip_downstream() -> None:
        for nid, st in node_states.items():
            if st in ("pending", "running"):
                node_states[nid] = "skipped"

    def _canceled() -> bool:
        return (
            execution.state == "canceled"
            or workflow_cancel.is_canceled(execution.id)
        )

    async def _run_one(nid: str) -> dict[str, Any]:
        node = nodes[nid]
        ntype = _canon_type(node["type"])
        node_timeout = int(node.get("timeout_seconds") or 120)
        retries = int(node.get("retries") or 0)
        attempt = 0
        started = time.monotonic()
        params_preview = workflow_obs.preview_value(node.get("params") or {})
        result: dict[str, Any] = {}
        while True:
            if _canceled():
                node_states[nid] = "canceled"
                workflow_obs.mark_node_end(
                    execution, node_id=nid, status="canceled", started_mono=started
                )
                return {"nid": nid, "wait": None, "exc": None, "canceled": True}
            attempt += 1
            workflow_obs.mark_node_start(
                execution,
                node_id=nid,
                node_type=ntype,
                input_preview=params_preview,
                attempt=attempt,
            )
            await workflow_obs.emit(
                on_progress,
                {"type": "node_start", "node_id": nid, "attempt": attempt, "node_type": ntype},
            )
            try:
                result = await asyncio.wait_for(
                    _execute_node(db, user, node, ctx), timeout=node_timeout
                )
                break
            except asyncio.CancelledError:
                node_states[nid] = "canceled"
                workflow_obs.mark_node_end(
                    execution, node_id=nid, status="canceled", started_mono=started
                )
                raise
            except asyncio.TimeoutError:
                node_states[nid] = "timeout"
                if attempt > retries:
                    workflow_obs.mark_node_end(
                        execution,
                        node_id=nid,
                        status="timeout",
                        started_mono=started,
                        error=f"超时>{node_timeout}s",
                    )
                    raise HTTPException(
                        status.HTTP_504_GATEWAY_TIMEOUT,
                        f"节点 {nid} 执行超时（>{node_timeout}s）",
                    )
            except HTTPException as exc:
                node_states[nid] = "failed"
                if attempt > retries:
                    detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
                    workflow_obs.mark_node_end(
                        execution,
                        node_id=nid,
                        status="failed",
                        started_mono=started,
                        error=detail,
                    )
                    raise
            except Exception as exc:  # noqa: BLE001
                node_states[nid] = "failed"
                if attempt > retries:
                    workflow_obs.mark_node_end(
                        execution,
                        node_id=nid,
                        status="failed",
                        started_mono=started,
                        error=f"{type(exc).__name__}: {exc}",
                    )
                    raise
        if isinstance(result, dict) and result.get("wait"):
            node_states[nid] = "waiting"
            workflow_obs.mark_node_end(
                execution, node_id=nid, status="waiting", started_mono=started
            )
            await db.commit()
            await workflow_obs.emit(
                on_progress, {"type": "node_end", "node_id": nid, "status": "waiting"}
            )
            return {"nid": nid, "wait": result["wait"], "exc": None}
        node_output = result.get("output") or {}
        outputs[nid] = node_output
        ctx[nid] = node_output
        node_states[nid] = "succeeded"
        detail: dict[str, Any] = {}
        if isinstance(node_output, dict):
            if node_output.get("child_execution_id") or node_output.get("execution_id"):
                detail["child_execution_id"] = (
                    node_output.get("child_execution_id")
                    or node_output.get("execution_id")
                )
            if node_output.get("task_id"):
                detail["a2a_task_id"] = node_output.get("task_id")
        workflow_obs.mark_node_end(
            execution,
            node_id=nid,
            status="succeeded",
            started_mono=started,
            output_preview=workflow_obs.preview_value(node_output),
            detail=detail or None,
        )
        await workflow_obs.emit(
            on_progress,
            {
                "type": "node_end",
                "node_id": nid,
                "status": "succeeded",
                "detail": detail,
            },
        )
        if ntype in ("if_else", "question_classifier"):
            branch = str(
                result.get("branch")
                or ("true" if ntype == "if_else" else "")
            ).strip().lower()
            for ei in outgoing[nid]:
                cond = str(edges[ei].get("condition") or "").strip().lower()
                edge_active[ei] = (cond == "") or (cond == branch)
        return {"nid": nid, "wait": None, "exc": None}

    try:
        while True:
            if _canceled():
                execution.state = "canceled"
                rt = workflow_obs.ensure_runtime(execution)
                rt["cancel_requested"] = True
                _skip_downstream()
                workflow_obs.append_timeline(
                    execution, {"type": "canceled", "status": "canceled"}
                )
                await workflow_obs.emit(on_progress, {"type": "canceled"})
                break
            if overall_timeout:
                if (time.monotonic() - t0) >= overall_timeout:
                    execution.state = "failed"
                    execution.error = f"工作流超时（>{overall_timeout}s）"
                    _skip_downstream()
                    break

            progressed = False
            ready: list[str] = []
            for nid, st in node_states.items():
                if st != "pending":
                    continue
                inc = incoming[nid]
                active_inc = [ei for ei in inc if edge_active[ei]]
                if inc and not active_inc:
                    node_states[nid] = "skipped"
                    for ei in outgoing[nid]:
                        edge_active[ei] = False
                    progressed = True
                    continue
                srcs = [edges[ei]["from"] for ei in active_inc]
                if any(
                    node_states[s] in ("failed", "skipped", "timeout", "canceled")
                    for s in srcs
                ):
                    node_states[nid] = "skipped"
                    for ei in outgoing[nid]:
                        edge_active[ei] = False
                    progressed = True
                    continue
                if all(node_states[s] == "succeeded" for s in srcs):
                    ready.append(nid)
            if not ready:
                if progressed:
                    continue
                break

            for nid in ready:
                node_states[nid] = "running"
            await db.commit()
            workflow_obs.append_timeline(
                execution,
                {"type": "wave_commit", "detail": {"ready": list(ready)}},
            )
            await workflow_obs.emit(
                on_progress, {"type": "wave", "ready": list(ready), "node_states": dict(node_states)}
            )

            sem = asyncio.Semaphore(_MAX_PARALLEL)

            async def _guarded(nid: str) -> dict[str, Any]:
                async with sem:
                    try:
                        return await _run_one(nid)
                    except asyncio.CancelledError:
                        return {"nid": nid, "wait": None, "exc": None, "canceled": True}
                    except Exception as exc:  # noqa: BLE001
                        return {"nid": nid, "wait": None, "exc": exc}

            wave_tasks = [asyncio.create_task(_guarded(nid)) for nid in ready]
            # 取消协作：Event 置位时取消本波 tasks
            cancel_ev = workflow_cancel.register(execution.id)

            async def _watch_cancel() -> None:
                await cancel_ev.wait()
                for t in wave_tasks:
                    if not t.done():
                        t.cancel()

            watcher = asyncio.create_task(_watch_cancel())
            try:
                results = await asyncio.gather(*wave_tasks)
            finally:
                watcher.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await watcher
                wave_tasks = []

            fatal = False
            for res in results:
                nid = res["nid"]
                if res.get("canceled"):
                    node_states[nid] = "canceled"
                    continue
                if res.get("wait"):
                    info = dict(res["wait"])
                    info.setdefault("execution_id", execution.id)
                    info.setdefault("created_at", time.strftime("%Y-%m-%d %H:%M:%S"))
                    pending.append(info)
                    continue
                exc = res.get("exc")
                if exc is None:
                    continue
                if node_states.get(nid) not in ("failed", "timeout", "canceled"):
                    node_states[nid] = "failed"
                for ei in outgoing[nid]:
                    edge_active[ei] = False
                msg = (
                    exc.detail
                    if isinstance(exc, HTTPException)
                    else f"{type(exc).__name__}: {exc}"
                )
                if not execution.failed_node_id:
                    execution.failed_node_id = nid
                if on_error != "continue":
                    execution.error = f"节点 {nid} 失败：{msg}"
                    fatal = True
            execution.node_states = node_states
            await db.commit()
            if _canceled():
                execution.state = "canceled"
                _skip_downstream()
                break
            if fatal:
                execution.state = "failed"
                _skip_downstream()
                break

        waiting = [nid for nid, st in node_states.items() if st == "waiting"]
        if waiting:
            execution.state = "waiting"
            await workflow_obs.emit(
                on_progress, {"type": "waiting", "nodes": waiting, "pending": pending}
            )
        elif execution.state == "running":
            execution.state = "succeeded"
    except Exception as exc:  # noqa: BLE001
        execution.state = "failed"
        execution.error = f"{type(exc).__name__}: {exc}"
        _skip_downstream()


def _finalize_execution(
    execution: WorkflowExecution,
    nodes: dict[str, Any],
    state: dict[str, Any],
    conversation: WorkflowConversation | None,
    ctx: dict[str, Any],
    *,
    t0_mono: float | None = None,
) -> None:
    outputs = state["outputs"]
    end_outputs = {
        nid: outputs[nid]
        for nid in nodes
        if _canon_type(nodes[nid]["type"]) == "end" and nid in outputs
    }
    final_outputs: dict[str, Any] = dict(end_outputs) if end_outputs else dict(outputs)
    answer = collect_answers(nodes, outputs)
    if answer:
        final_outputs["_answer"] = answer
    execution.outputs = final_outputs
    execution.node_states = state["node_states"]
    rt = workflow_obs.ensure_runtime(execution)
    prior_metrics = dict(rt.get("node_metrics") or {})
    prior_timeline = list(rt.get("timeline") or [])
    prior_elapsed = int(rt.get("elapsed_ms") or 0)
    segment_ms = (
        max(0, int((time.monotonic() - t0_mono) * 1000)) if t0_mono is not None else 0
    )
    elapsed = prior_elapsed + segment_ms
    execution.runtime = {
        "edge_active": state["edge_active"],
        "pending": state.get("pending") or [],
        "conversation": dict(ctx.get("conversation") or {}),
        "node_outputs": dict(outputs),
        "node_metrics": prior_metrics,
        "timeline": prior_timeline,
        "elapsed_ms": elapsed,
        "cancel_requested": bool(rt.get("cancel_requested")),
    }
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if execution.started_at is None:
        execution.started_at = now
    # waiting 不算终态 finished；succeeded/failed/canceled 落 finished
    if execution.state in ("succeeded", "failed", "canceled"):
        execution.finished_at = now
        execution.duration_ms = elapsed
        workflow_obs.append_timeline(
            execution,
            {
                "type": "execution_end",
                "status": execution.state,
                "duration_ms": elapsed,
                "error": execution.error or "",
            },
        )
    elif execution.state == "waiting":
        execution.duration_ms = elapsed
    if not execution.failed_node_id and execution.state == "failed":
        for nid, st in (execution.node_states or {}).items():
            if st in ("failed", "timeout"):
                execution.failed_node_id = nid
                break
    if conversation is not None:
        conversation.variables = dict(ctx.get("conversation") or {})


async def execute_workflow(
    db: AsyncSession,
    user: User,
    cap: Capability,
    input_data: dict[str, Any],
    conversation: WorkflowConversation | None = None,
    *,
    parent_execution_id: str = "",
    on_progress: ProgressSink | None = None,
    run_mode: str = "sync",
) -> WorkflowExecution:
    """执行工作流（含嵌套调用的递归/深度防护）。"""
    stack = _WF_STACK.get()
    if cap.name in stack:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"检测到工作流递归调用：{cap.name}"
        )
    if len(stack) >= _MAX_WORKFLOW_DEPTH:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"工作流嵌套层级过深（>{_MAX_WORKFLOW_DEPTH}）",
        )
    await require_workflow_run(user, cap, db)
    token = _WF_STACK.set(stack + (cap.name,))
    try:
        return await _execute_workflow_body(
            db,
            user,
            cap,
            input_data,
            conversation,
            parent_execution_id=parent_execution_id,
            on_progress=on_progress,
            run_mode=run_mode,
        )
    finally:
        _WF_STACK.reset(token)


async def _record_usage_end(
    db: AsyncSession,
    user: User,
    cap: Capability,
    execution: WorkflowExecution,
    *,
    run_mode: str,
) -> None:
    if cap.status not in ("published", "deprecated", "reviewing"):
        return
    status_map = {
        "succeeded": "ok",
        "failed": "error",
        "canceled": "canceled",
        "waiting": "waiting",
    }
    try:
        await record_usage(
            db,
            user,
            cap,
            "workflow_execute",
            {
                "execution_id": execution.id,
                "phase": "end",
                "run_mode": run_mode,
                "failed_node_id": execution.failed_node_id or "",
            },
            result_status=status_map.get(execution.state, execution.state or "error"),
            duration_ms=int(execution.duration_ms or 0),
            conversation_id=execution.conversation_id or "",
            bump_count=False,
        )
    except Exception:  # noqa: BLE001
        pass


async def _execute_workflow_body(
    db: AsyncSession,
    user: User,
    cap: Capability,
    input_data: dict[str, Any],
    conversation: WorkflowConversation | None = None,
    *,
    parent_execution_id: str = "",
    on_progress: ProgressSink | None = None,
    run_mode: str = "sync",
) -> WorkflowExecution:
    definition = load_workflow_definition(cap)
    validate_definition(definition)
    nodes = {n["id"]: n for n in definition["nodes"]}
    edges = definition.get("edges") or []
    incoming, outgoing = _index_edges(nodes, edges)

    history: list[dict[str, str]] = []
    conv_vars: dict[str, Any] = {}
    if conversation is not None:
        conv_cfg = definition.get("conversation") or {}
        history = await _load_conversation_history(
            db, conversation, int(conv_cfg.get("history_turns") or 10) * 2
        )
        conv_vars = dict(conversation.variables or {})

    state: dict[str, Any] = {
        "outputs": {},
        "node_states": {nid: "pending" for nid in nodes},
        "edge_active": [True] * len(edges),
        "pending": [],
    }
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    execution = WorkflowExecution(
        workflow_id=cap.id,
        state="running",
        input_data=input_data,
        node_states=state["node_states"],
        conversation_id=conversation.id if conversation is not None else "",
        parent_execution_id=(parent_execution_id or "")[:36],
        started_at=now,
        created_by=user.id,
        runtime={"node_metrics": {}, "timeline": [], "elapsed_ms": 0},
    )
    db.add(execution)
    await db.flush()
    workflow_cancel.register(execution.id)
    t0 = time.monotonic()
    ctx = _build_ctx(
        input_data,
        history,
        conv_vars,
        conversation.id if conversation is not None else "",
        execution_id=execution.id,
    )
    ctx["__runtime"] = {"db": db, "user": user}
    workflow_obs.append_timeline(
        execution, {"type": "execution_start", "status": "running"}
    )
    if cap.status in ("published", "deprecated", "reviewing"):
        await record_usage(
            db,
            user,
            cap,
            "workflow_execute",
            {
                "input": input_data,
                "execution_id": execution.id,
                "phase": "start",
                "run_mode": run_mode,
            },
            conversation_id=execution.conversation_id or "",
        )
    await db.commit()
    await workflow_obs.emit(
        on_progress,
        {"type": "execution_start", "execution_id": execution.id, "run_mode": run_mode},
    )

    try:
        start_node = next(
            (n for n in nodes.values() if _canon_type(n.get("type")) == "start"), None
        )
        if start_node is not None:
            for f in normalize_start_fields((start_node.get("params") or {}).get("fields")):
                key = f["key"]
                cur = input_data.get(key) if isinstance(input_data, dict) else None
                if cur in (None, "") and f.get("default") not in (None, ""):
                    input_data[key] = f["default"]
                    cur = input_data[key]
                if cur in (None, "") and f.get("required"):
                    execution.state = "failed"
                    execution.error = f"缺少必填输入：{f.get('label') or key}"
                    _finalize_execution(
                        execution, nodes, state, conversation, ctx, t0_mono=t0
                    )
                    await _record_usage_end(db, user, cap, execution, run_mode=run_mode)
                    await db.commit()
                    await db.refresh(execution)
                    await workflow_obs.emit(
                        on_progress,
                        {"type": "error", "error": execution.error, "execution_id": execution.id},
                    )
                    return execution

        await _run_schedule(
            db,
            user,
            nodes,
            edges,
            incoming,
            outgoing,
            ctx,
            state,
            execution,
            overall_timeout=int(definition.get("timeout_seconds") or 0),
            on_error=definition.get("on_error", "fail"),
            on_progress=on_progress,
            t0_mono=t0,
        )
        _finalize_execution(execution, nodes, state, conversation, ctx, t0_mono=t0)
        await _record_usage_end(db, user, cap, execution, run_mode=run_mode)
        await db.commit()
        await db.refresh(execution)
        await workflow_obs.emit(
            on_progress,
            {
                "type": "done" if execution.state != "failed" else "error",
                "execution_id": execution.id,
                "state": execution.state,
                "error": execution.error or "",
            },
        )
        return execution
    finally:
        workflow_cancel.unregister(execution.id)


async def resume_workflow(
    db: AsyncSession,
    user: User,
    cap: Capability,
    execution: WorkflowExecution,
    node_id: str,
    approved: bool,
    comment: str = "",
    approver: str = "",
) -> WorkflowExecution:
    """审批决定后续跑被暂停的工作流（durable resume）。"""
    definition = load_workflow_definition(cap)
    validate_definition(definition)
    nodes = {n["id"]: n for n in definition["nodes"]}
    edges = definition.get("edges") or []
    incoming, outgoing = _index_edges(nodes, edges)

    rt = dict(execution.runtime or {})
    edge_active = list(rt.get("edge_active") or [])
    if len(edge_active) != len(edges):
        edge_active = [True] * len(edges)
    node_states: dict[str, Any] = dict(
        execution.node_states or {nid: "pending" for nid in nodes}
    )
    outputs: dict[str, Any] = dict(execution.outputs or {})
    outputs.pop("_answer", None)
    if node_states.get(node_id) != "waiting":
        raise HTTPException(status.HTTP_409_CONFLICT, f"节点 {node_id} 不在等待审批")

    branch = "true" if approved else "false"
    outputs[node_id] = {
        "approved": bool(approved),
        "comment": comment,
        "approver": approver,
        "decision_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    node_states[node_id] = "succeeded"
    for ei in outgoing[node_id]:
        cond = str(edges[ei].get("condition") or "").strip().lower()
        edge_active[ei] = (cond == "") or (cond == branch)
    pending = [p for p in (rt.get("pending") or []) if p.get("node_id") != node_id]

    conversation = None
    if execution.conversation_id:
        conversation = await db.get(WorkflowConversation, execution.conversation_id)
    input_data = execution.input_data or {}
    history: list[dict[str, str]] = []
    if conversation is not None:
        conv_cfg = definition.get("conversation") or {}
        history = await _load_conversation_history(
            db, conversation, int(conv_cfg.get("history_turns") or 10) * 2
        )
    conv_vars = dict(
        rt.get("conversation") or (conversation.variables if conversation else {}) or {}
    )
    ctx = _build_ctx(
        input_data,
        history,
        conv_vars,
        execution.conversation_id or "",
        execution_id=execution.id,
    )
    ctx["__runtime"] = {"db": db, "user": user}
    for nid, out in outputs.items():
        ctx[nid] = out

    state: dict[str, Any] = {
        "outputs": outputs,
        "node_states": node_states,
        "edge_active": edge_active,
        "pending": pending,
    }
    execution.state = "running"
    execution.error = ""
    workflow_cancel.register(execution.id)
    t0 = time.monotonic()
    await db.commit()

    try:
        await _run_schedule(
            db,
            user,
            nodes,
            edges,
            incoming,
            outgoing,
            ctx,
            state,
            execution,
            overall_timeout=0,
            on_error=definition.get("on_error", "fail"),
            t0_mono=t0,
        )
        _finalize_execution(execution, nodes, state, conversation, ctx, t0_mono=t0)
        await db.commit()
        await db.refresh(execution)
        return execution
    finally:
        workflow_cancel.unregister(execution.id)

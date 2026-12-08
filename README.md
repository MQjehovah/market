# 企业AI能力平台（公司内部）

**定位：内部 AI 资产的系统记录与治理控制面**——注册、版本、审核、发现、分发、授权、计量。  
**不是**对话产品、不是编排 PaaS、不是 IDE。零号员工 / IDE / Dify 等是消费者。

产品叙事对齐 [飞书 aily SkillHub](https://www.feishu.cn/content/article/7646699294103292898)：  
**员工发现安装**（目录精选/热门 → 加入我的能力 → `cap install`）· **开发者发布**（上传/校验 → 提交审核）· **管理员治理**（人工审核、可见性、上下架）。  
控制面在本仓库；对话内唤起技能仍由零号员工等执行面完成。

对标思路：Backstage Catalog（实体分 kind）+ 私有制品库（SemVer）+ Agent Registry / MCP Gateway（治理与入口）+ 飞书 SkillHub（企业技能分发/治理闭环）。

## 三货架（type = kind；逛店 Tab ≠ 货架一一对应）

| 货架 key | 中文 | kind | 含义 | 装到哪 / 谁执行 |
| --- | --- | --- | --- | --- |
| **组件** `brick` | 组件 | `skill` | SOP（SKILL.md） | `config/.../skills/`；Agent 的 `skill` 工具激活 |
| **组件** | 组件 | `mcp` | 连接器 | `mcp_servers.json`；MCPManager / 网关 / IDE |
| **组件** | 组件 | `tool` | 沙箱函数，主要给能力编排节点 | 仅云端 invoke；**不是** `src/tools` |
| **组件** | 组件 | `rule` | 持久指导（RULE.mdc） | `config/rules/<name>/` |
| **组件** | 组件 | `command` | `/` 斜杠命令（COMMAND.md） | `config/commands/<name>/` |
| **组件** | 组件 | `hook` | 生命周期脚本（hooks.json） | `config/hooks/<name>/` |
| **专家** `recipe` | 专家 | `agent` | 人设 + 依赖；可选 **TEAM.md 团队流水线** | `cap install` → `config/agents/<name>/` |
| **专家** | 专家 | `workflow` | **能力编排**（已上架能力的静态 DAG） | 只云端执行，**不进** Agent 目录 |
| **能力包** `install` | 能力包 | `plugin` | 一键分发 skill/mcp/rule/command/hook（可选专家） | 拆子能力；兼容 Cursor Plugin |

逛店顶栏：**推荐 | 技能 | 能力包 | 专家 | 更多**。  
推荐默认浏览：`skill + plugin + agent`。连接器 / 规则 / 命令 / Hooks / 能力编排 / 编排函数进「更多」。`plugin-component` 默认隐藏。

元数据：`GET /api/meta/taxonomy`。空模板：`GET /api/meta/package-templates/{kind}`。

## kind 关系

这些 kind **不是同一层东西**。市场 `tool`、MCP 发现出的 tools、零号员工 `src/tools` **不是同一种**。

| kind | 是什么 | 自己干活吗 | 主消费路径 |
| --- | --- | --- | --- |
| **skill** | SOP（`SKILL.md`） | 否；装进 Agent 后由名为 `skill` 的元工具读进上下文 | `cap install` → `skills/` |
| **mcp** | 连接器（`connection.json`） | 否；连上后 **发现出的 tools** 才可调 | `cap install` → `mcp_servers.json` |
| **tool** | 云端沙箱 `tool.py` | 是（仅市场沙箱 / workflow 节点） | `POST /api/runtime/tools/{name}/invoke`；**无**本地安装 |
| **rule** | 持久指导（`RULE.mdc`） | 否；按 alwaysApply / globs 读进上下文 | `cap install --type rule` → `config/rules/` |
| **command** | 斜杠命令（`COMMAND.md`） | 否；对话里 `/` 唤起 | `cap install --type command` → `config/commands/` |
| **hook** | 生命周期脚本（`hooks.json`） | 宿主按事件执行 scripts | `cap install --type hook` → `config/hooks/` |
| **agent** | 人设（`PROMPT.md`）+ 依赖清单 | 对话在零号员工 / A2A | `cap install` → `config/agents/<name>/` |

Agent 日常主路：**skill 当说明书** + **MCP 发现出的 tools 当手**。市场 `tool` 若出现在 `dependencies.json` 里，本地只生成 HTTP 桥，真正执行仍打回市场沙箱。

Agent 拿到 skill / mcp 的三种来源：

1. **ref**：`dependencies.json` 指向已上架商品；`cap install` 时再下载装入该 Agent 目录  
2. **内嵌**：zip 自带 `skills/`、`mcp/`；不单独逛店；同名上架时详情 `used_by`  
3. **plugin 拆包**：上传后拆子草稿（`plugin-component`），默认不出现在目录列表  

`cap install` 只支持 `agent / skill / mcp / plugin / rule / command / hook`。**workflow / tool 不进本地目录。**

- **plugin**：分发袋，可带 skill / mcp / rule / command / hook / 可选 agent / 可选 tool  
- **workflow**：云端 DAG，节点 `tool|agent|skill|mcp`；与 `TEAM.md`（角色流水线）平行、禁止互转  

## 双编排（平行，禁止互转）

| | 团队流水线 TEAM.md | 能力编排 Workflow |
| --- | --- | --- |
| 节点 | 角色 `assignee` | 能力 `tool\|agent\|skill\|mcp` |
| 引擎 | 零号员工 `TeamOrchestrator` | 市场 `workflows.py` |
| 落地 | `config/agents/<name>/` | 云端 `/api/runtime/workflows/...` |

唯一组合：workflow 的 **agent 节点** 可调用带 TEAM.md 的 Agent。

## 项目结构

```
market/
├── backend/                 # FastAPI：Catalog / Governance / Consume
│   ├── app/services/taxonomy.py   # 货架与语义
│   ├── marketplace_mcp/           # 市场 MCP 桥（IDE / Agent 客户端，本机开发用）
│   └── ...
├── packages/                # 待发布的能力包源（如 codegraph），由发布脚本打包上传
├── frontend/                # Vue 3：能力平台 / 我的能力 / 治理后台
└── consumer/                # cap CLI：sync / install / run
```

## 快速开始

```bash
cd backend && pip install -r requirements.txt && python run.py
cd frontend && npm install && npm run dev
```

或 `start-dev.bat` / `start-dev.ps1`。开发态未配置 `SEED_ADMIN_PASSWORD` / `SEED_PUBLISHER_PASSWORD` / `SEED_USER_PASSWORD` 时，启动日志会为 `admin` / `publisher` / `user` 各打印一次随机初始口令；生产环境必须先经环境变量配置强口令，否则拒绝启动。

## 小白发布可安装场景（推荐：能力包）

1. 登录 → 侧栏「发布能力」或首页「发布能力」  
2. 选 **发能力包** → 填名称/版本 → 创建草稿  
3. 详情「管理」→ **下载空模板 zip** → 按需改内容 → 上传 zip  
4. **提交审核**（无包时按钮为「去上传能力包」，不会空提交）  
5. 管理员在治理后台通过  
6. 发现页 **加入**（仅授权；加入≠安装）→ 复制 `cap install name@version --type plugin` 装到零号员工  

进阶：技能 / 连接器 / 编排函数 / 专家创建后会进入**在线编辑**（保存即生成能力包），再提交审核；也可先上架组件再发专家并在依赖里引用（依赖须已上架）。能力包仍以上传 zip 为主。

MCP 注意：市场包必须是 `mcp.json` + `connection.json` + `tools.json` + `security.json`；不能直接上传 agent 仓里的 `mcp-server.json`。  

### 连接器用「包目录」发布（不进任何后端源码）

连接器的源码属于**被分发的产物**，不属于市场后端：放在 `packages/<name>/`（`mcp.json` + `connection.json` + `README.md` + `implementation/*.py`），由发布脚本现算 `tools.json` / `security.json` 再上传：

```bash
python scripts/publish_mcp_capability.py --market http://127.0.0.1:8093 \
    --admin-password-file .admin-password \
    --package-dir packages/codegraph --binding user --distribution local
```

- `--package-dir` 模式下 `--name/--version/--description` 可省略（读包内 `mcp.json`）；
- `tools.json` 由实现自带 `--dump-tools` 输出，避免 schema 手抄过期（跑不通才回退源码扫描）；
- 示例包见 `packages/codegraph/`（代码图谱只读工具：连接器只调市场 `/api/runtime/code/*`，由市场按调用者身份换票去问 RAG 并写 OBO 审计）。

连接器若声明 `env`（如 `ERP_*` / `DB_*`），请在工作台 **业务密钥**（`/my/secrets`）托管；能力详情只显示是否已齐。本地轨仍可用 `cap install … --type mcp` 或本机 `mcp_servers.json`。

## 消费矩阵（两条主路径）

**员工装机（本地）**：发现 → 加入 → 宿主同步 / `cap install` → 零号员工或桌面本地执行。  
**模型线上网关（不下载 zip）**：客户端只连 `marketplace_mcp`（或直调 `/api/runtime/*` / `/api/mcp-gateway/relay/{name}/*`），按授权在线调能力。

| 方式 | 接口 | 说明 |
| --- | --- | --- |
| 目录同步 | `GET /api/capabilities/sync`（`?since=` 增量） | 引擎 / CI |
| 宿主同步 | `GET /api/my/host-sync` | 零号员工 / 桌面：已加入且启用 |
| 下载制品 | `GET /api/capabilities/{name}/download` | SHA-256 校验 |
| 本地组装 | `cap install`（MCP 会提示填写 env；`--env KEY=VAL` / `--no-interactive`） | 员工装机主路径；日常优先宿主同步 |
| 本地运行 | `cap run --mode local` | 市场不执行 |
| **模型线上网关** | `marketplace_mcp` → `/api/runtime/*` | **推荐**：模型/IDE 不装包，搜目录并线上调 |
| 云端 runtime | `POST /api/runtime/*`（支持 `name@version`） | tool 沙箱 invoke、agent 任务、skill 返回 SKILL.md、mcp call |
| A2A | Agent Card + `tasks/send` | Agent 协议委派 |
| MCP HTTP 网关 | `/api/mcp-gateway/{name}` | 管理员登记的平台连接器（服务级） |
| 能力 MCP 网关 | `/api/mcp-gateway/relay/{name}/sse`（可 `name@version`；`/cap/{name}/…` 过渡别名） | 商品 MCP 代理（桌面 `gateway-sse`）；限流/熔断/审计 |
| 服务令牌 | `POST /api/admin/service-tokens` | M2M Bearer（`mkt_svc_…`），替代交互式登录 |
| 加入我的能力 | `/api/my/capabilities` | 调用授权前提之一 |
| 业务密钥托管 | 工作台 `/my/secrets` → `/api/my/secrets` | 用户 env 加密存库；网关/runtime 按用户注入 |

线上可调边界：

| kind | 线上（无本地 zip） | 说明 |
| --- | --- | --- |
| **tool** | 是 | `POST /api/runtime/tools/{name}/invoke` |
| **mcp** | 是 | 能力网关或 `POST /api/runtime/mcp/{name}/call` |
| **agent** | 是 | 跑任务：`/api/runtime/agents/.../tasks` 或 A2A；**人设文本**：`GET /api/runtime/agents/{name}/persona`（PROMPT.md，对齐 skill activate） |
| **workflow** | 是 | 仅云端 DAG |
| **skill** | 按需文本 | `POST /api/runtime/skills/{name}/activate` 返回 `SKILL.md`，**不是**远程执行 |
| rule / command / hook | 否 | 仍须本地安装 |

授权：`RUNTIME_ACCESS_ROLES` ∪ 作者 ∪ 已加入者 ∪ `access_policy`（open / admin_only / restricted）。Bearer 支持市场 JWT 或 SSO access_token。

## MCP 网关治理（鉴权 / 审计 / 限流熔断 / 超时）

- **鉴权**：能力级 `/api/mcp-gateway/relay/{name}/{sse|messages|stream}` 必须 Bearer（市场 JWT / SSO / 服务令牌，`name` 支持 `name@version`），再走运行时准入与 `distribution=local` 拦截；**服务令牌须带对应 scope（relay=`gateway`、sync=`sync`，存量无 scope 令牌放行并告警）**，身份即令牌绑定用户；服务级 `/api/mcp-gateway/{name}/…` 用 `X-Gateway-Token`/Bearer 精确匹配登记令牌，未配置令牌时按 `MCP_GATEWAY_REQUIRE_TOKEN` 决定是否放行（匿名仅出现在此轨）。
- **审计**：`persist_gateway_usage` 写 `UsageEvent`（mcp_connect / gateway_call，含 capability_version/耗时/conversation_id/source=platform）并累计 `usage_count`；另按每条入站 JSON-RPC 消息写 `mcp_gateway_calls` 一行（服务名、绑定能力与版本、用户/来源 `jwt|sso|service_token|server_token|anonymous`、`initialize|tools_list|tools_call|other`、工具名、`X-Conversation-Id`（截断 64）、耗时、成功/错误（截断 300）），匿名与未绑定能力也记录；审计写失败只告警，不影响调用。
- **限流 / 熔断**：`gateway_governance` 以 `user:{id}` 限流（`MCP_GATEWAY_RATE_LIMIT_PER_MINUTE`，默认 120，超限 429）、以 `mcp:{name}` 熔断（连续失败阈值 / 冷却秒 `MCP_GATEWAY_CIRCUIT_*`，熔断 503）。
- **超时**：`/stream` 的单条 JSON-RPC 转发受 `MCP_GATEWAY_REQUEST_TIMEOUT`（默认 60s，≤0 关闭）约束，超时返回 JSON-RPC error(-32001) 并审计 ok=False；`/sse` 长连接不设总超时。

新表 `mcp_gateway_calls` 与 `mcp_gateway_servers.capability_id` 由 `create_all` / `init_db` 轻量迁移自动处理，存量库无需手工 ALTER。

## 部门 / 角色权限与加入门禁

- **用户部门**：`users.department` 由 SSO 登录按 `dept` claim 回写（非空才覆盖），管理员也可在「用户管理」编辑；权限按「部门 + 角色」两维管理，另有用户白名单。
- **能力权限**：`allowed_departments` / `allowed_roles` / `allowed_users` 三门，**每个非空维度必须全部命中（AND）**；`open` 全空放行、`restricted` 全空仅管理员/作者。作者或管理员在能力详情页「调用权限」配置（`POST /api/capabilities/{id}/access`，字段三态：未传=保持、`[]`=清空）。
- **加入门禁**：`POST /api/my/capabilities` 需「可见 + 权限谓词通过」，否则 403（文案含原因）；`default_on` 自动加入同样尊重权限；连带组件（plugin 组件 / agent 依赖）逐条过滤。
- **运行时门禁**：`require_runtime_access` 对已加入调用方应用同一谓词（调岗即时生效），网关 `/relay` 同样。
- **身份语义**：所有端点一律按 Bearer 用户本人鉴权（服务令牌按绑定用户身份，无「代表用户」旁路）；**`/api/runtime/*` 仅接受用户令牌**（市场 JWT / SSO），服务令牌调用返回 403，无 token 返回 401。A2A 例外：`POST /api/a2a/agents/{id}/a2a` 暂保留服务令牌可用（M2M 待决策，见 Phase 6 记录）。
- **分发语义**：`distribution=remote` 云端加入即用（不提供本地安装）；`local/both` 才提供安装。

## 生命周期与审核

`draft → reviewing → published → deprecated → archived`（另有 rejected / returned）。

审核关注：包结构、`${VAR}` 密钥占位、MCP 地址、Tool AST 审计、依赖可解析、能力包组件命名、可见性。

## 与零号员工边界

- 市场：Asset 记录、zip、审核、网关、试用 API  
- 零号员工：`PROMPT` / `TEAM` / `skills` / `mcp_servers.json` + 宿主 `src/tools` + 通道 `src/plugins`  
- IDE / 客户端：装能力包（含 rules / commands / hooks）或连市场 MCP；rule / command / hook 也可单独上架  
- **不要**把宿主 BuiltinTool、钉钉/飞书通道插件登记成市场商品  

「我的能力」分两栏：**自定义**（已加入，可启用/停用）与 **我发布的**（草稿/审核）。

`cap install` 目标：

```text
config/agents/<name>/
  PROMPT.md
  TEAM.md?
  agents/<member>/
  skills/<skill>/SKILL.md
  mcp_servers.json
  dependencies.json / installed.json
config/rules/<name>/
config/commands/<name>/
config/hooks/<name>/
```

业务函数经 MCP（发现出的 tools）；市场 `tool` 仅云端沙箱 / Workflow。本地 Agent 依赖里的市场 tool 若有，也只是 HTTP 桥，不是宿主 BuiltinTool。

## 发布路径

1. **引用**：积木先独立上架，Agent/Plugin `ref` + version；详情 `used_by`。  
2. **内嵌/组件**：仅服务本包。Agent `embedded_*` 不拆行；Plugin component 带 `parent_plugin_id`，浏览隐藏。

标准源可对齐 `agent/packages/{skills,mcp,agents,plugins}`。

## 核心 API（分组）

**Catalog**：`GET /api/capabilities`（`shelf` / `include_bricks`）、详情、版本、同步、下载、`GET /api/meta/taxonomy`  
**Governance**：发布/审核、调用权限、安装策略、用户、MCP 网关 CRUD  
**Consume**：模型线上网关 `marketplace_mcp` → `/api/runtime/*`、A2A、`/api/mcp-gateway/relay/{name}/*`；员工装机 `host-sync` / `cap install`

## 测试

```bash
cd backend && python -m pytest tests -q
```

## Docker

```bash
cp .env.example .env   # 至少 JWT_SECRET 与各 SEED_*_PASSWORD
docker compose build market && docker compose up -d
```

端口默认 `8093`。详见 `README` 设计原稿与 `.env.example`。

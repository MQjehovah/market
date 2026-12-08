# codegraph 连接器

把知识库（RAG）里的代码图谱以**只读**方式暴露给 Agent / IDE：仓库清单、符号搜索与
定位、类型化边邻居、变更影响面、按预算组装的上下文包。

## 为什么连接器只连市场

代码图谱的可见域是「谁能看哪些仓库」，必须按**提问者本人**判定（RAG 侧
`code.read` + `code_repos` + `resource_acl`）。连接器自己拿不到这个身份：

- 市场签的票受众是 `market`，RAG 只认 `aud=gateway`；
- 换票需要客户端凭据，不能下发到连接器进程里。

所以连接器只调市场 `/api/runtime/code/*`，由市场用调用者身份换票去问 RAG，
并写一条 OBO 审计（`target=rag:/api/code/tools/<tool>`）。用户不需要在「我的密钥」
里存任何 RAG 令牌。

## 环境变量

| 变量 | 说明 |
| --- | --- |
| `MARKET_URL` | 市场地址；桌面内核自动托管注入 |
| `MARKET_TOKEN` | 市场 JWT 或 SSO access_token；桌面内核托管，市场侧执行时按调用者注入 |
| `CODEGRAPH_ACT_AS` | 可选，OBO 客户端标识前缀，默认 `codegraph-mcp` |

## 工具

| 工具 | 说明 |
| --- | --- |
| `code_list_repos` | 可见仓库清单（repo_id、默认分支、索引状态） |
| `code_repo_status` | 单仓库索引状态 |
| `code_search` | 符号名 / 语义搜索 |
| `code_symbol` | 按符号名定位定义（后缀匹配） |
| `code_neighbors` | 类型化边邻居（调用/引用/继承…），depth ≤ 2 |
| `code_impact` | 变更文件 → 受影响符号与文件 |
| `code_context` | 按 token 预算组装上下文包 |

全部为只读（`readOnlyHint`），失败也走 RAG 的同一个信封（`ok=false` +
`error_code`），Agent 不需要解包 `detail`。

## 打包与发布

包内只有 `mcp.json`、`connection.json`、`implementation/`，`tools.json` 与
`security.json` 由发布脚本按实现现算（避免 schema 手抄过期）：

```bash
python scripts/publish_mcp_capability.py \
    --market http://127.0.0.1:8093 \
    --admin-password-file /path/to/.admin-password \
    --package-dir packages/codegraph \
    --binding user \
    --distribution local
```

`binding=user`：按提问者身份执行（个人凭据优先，平台身份兜底）；`distribution=local`
表示连接器在客户端拉起（市场网关的 relay 端点对用户级能力一律 403，这是刻意的
安全边界，见 `backend/app/services/mcp_gateway.py`）。

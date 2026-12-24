# 工单自动预检（bms-ticket-auto）

由 `rosiwit-cloud` 自动生成运维工单时通过 webhook 触发一次；工作流只读取证并给出 LLM 预检结论，**不改工单状态、不写评论、不下发任何控制命令**，取证与结论全部落在这条工作流运行记录里，可在 Market 前端查看。

当前同时支持两类设备：

| 机型 | family | 日志根目录 | 自动下载模块 | 诊断规则 |
| --- | --- | --- | --- | --- |
| Skywalker 50（XZ-SC50 / XZ-SW50） | `50` | `/opt/xzrobot/logs` | `xzrobot_app2`、`xzrobot_driver2`、`xzrobot_gateway2` | 内置 `xzrobot-log-diagnosis` 核心规则（日志完整度自检、优先级、Nav Result/Trigger Fault、回桩窗口分型等） |
| Titan810（XZ-TITAN810 / T810） | `810` | `/userdata/xzrobot/logs` | `titan_app`、`driver`、`dock`、`perception`、`navigation` | 内置设备运维取证规范（titan_app 优先、`supplyState`/`supplyEngaged` 对桩语义、`robotMode`、多模块交叉验证与时间锚定） |

## 触发方式

- 工作流名：`bms-ticket-auto`（显示名：工单自动预检）
- 触发类型：`webhook`
- 端点：`POST /api/runtime/workflows/bms-ticket-auto/trigger`
- 请求头：`X-Workflow-Token: bms-ticket-auto-webhook-token`（可在发布前修改 `workflow.json` 的 `trigger.token`）
- 请求体：

```json
{
  "input": {
    "ticket_id": "215261",
    "source": "rosiwit_cloud_event",
    "dry_run": true,
    "cloud_base_url": "https://test.rosiwit.com/rosiwit-cloud"
  }
}
```

可选 `cloud_base_url`（目标云环境地址或区域别名 `cn` / `na` / `eu` / `sg` / `test` / `bigox`；不传时按能力包环境变量 `CLOUD_API_BASE_URL` 或默认国内云）、`logs`（调用方已有日志文本；留空时由工作流按机型远程登录设备下载日志文件）、`force`（已有 AI 评论时也强制预检）。

同一条工作流即可服务 `cn` / `na` / `eu` / `sg` / `test` 等多套云环境，不需要为每个环境复制工作流：`rosiwit-cloud` 触发时把自身 `rosiwit.swagger.host` 作为 `cloud_base_url` 传入，`ticket` 与 `comments_before` 节点再把它透传给 `rosiwit-cloud-ticket` 能力包的 `base_url` 参数。能力包支持以下配置：

```bash
# 本进程默认云地址（不配则用国内云）
CLOUD_API_BASE_URL=https://bms-cn.rosiwit.com
# 可选：允许按单次请求动态指定的额外云地址；内置已放行 cn/na/eu/sg/test/bigox
CLOUD_API_ALLOWED_BASE_URLS=https://custom-cloud.example.com
# 可选：按云地址/区域配置不同账号密码
CLOUD_API_CREDENTIALS={"test":{"username":"u","password":"p"}}
```

`rosiwit-cloud-ticket` 侧配置以下项即可在新建运维工单时自动触发（`cloud-base-url` 不配置时默认取当前环境的 `rosiwit.swagger.host`）：

```yaml
rosiwit:
  ticket:
    market-trigger-url: http://<market-host>:8093/api/runtime/workflows/bms-ticket-auto/trigger
    market-trigger-token: bms-ticket-auto-webhook-token
    cloud-base-url: https://test.rosiwit.com/rosiwit-cloud
```

留空时不触发，不影响正常建单。

## 设备日志远程取证能力

`fetch_logs` 节点不是让 LLM 在交互终端里逐条 grep，而是**直接下载日志文件并在本地解压切片后交给 LLM**：

1. 从工单的 `deviceId` 取设备号，从 `faultList` / 工单的 `happenTime`（回退 `createTime`）取故障日期与时间窗，最多取 3 个日期。
2. 通过设备终端 WebSocket（默认 `wss://dev.xzrobot.com:10000/connect/{deviceId}`，默认账号 `xzrobot`）登录设备；按机型选择默认口令（50 用 `xzyz2022!`，810 用 `titan@810`）。
3. 一条非交互命令批量读取当天各模块日志：
   - 50：`/opt/xzrobot/logs/{xzrobot_app2,xzrobot_driver2,xzrobot_gateway2}/_{YYYY-MM-DD}`
   - 810：`/userdata/xzrobot/logs/{titan_app,driver,dock,perception,navigation}/_{YYYY-MM-DD}`
   设备侧用 `gzip -c | base64` 输出，Python 侧 base64 解码 + gzip 解压；缺失文件返回 `@@LOGFILE_MISSING` 标记。
4. 解析每行日志时间戳，截取故障发生时间前后 `[-10 分钟, +5 分钟]` 的窗口；窗口未命中时退化为保留文件尾部；按机型/模块设置摘录字符上限，总摘录上限 30K 字符，避免撑爆 LLM 上下文。
5. 返回 `summary`（下载了哪些文件、大小、字节数/行数、缺失项）、`files`（逐文件元数据）、`excerpt`（带模块标题的日志摘录）、`log_root`/`modules` 与 `missing`。任一阶段失败都返回 `ok=false` 与 `note`，不会让整条工作流异常退出。

设备终端连接可用环境变量覆盖（不配置时使用内置默认值）：

- `DEVICE_TERMINAL_WS_BASE`（或 `WS_BASE_URL`）默认 `wss://dev.xzrobot.com:10000`
- `TERM_USERNAME`（或 `DEVICE_TERM_USERNAME`）默认 `xzrobot`；按机型覆盖 `TERM_USERNAME_50` / `TERM_USERNAME_810`
- `TERM_PASSWORD`（或 `DEVICE_TERM_PASSWORD`）；按机型覆盖 `TERM_PASSWORD_50` / `TERM_PASSWORD_810`

若触发请求里直接带了 `logs` 文本，`fetch_logs` 会跳过远程下载直接使用调用方日志。

## 流程

```
start → poll（取触发传入的 ticket_id）
      → ticket（get_ticket，只读）
      → comments_before（list_ticket_comments，只读）
      → assess（机型分流：810 / 50 / 其他；判断工单状态与是否已有 AI 评论）
      → can_process
          ├─ 否 → assess_skip_note（已有 AI 评论/状态不处理等）
          └─ 是 → is_target（50 或 810）
               ├─ 否 → handoff（模板说明未识别机型）
               └─ 是 → fetch_logs（按机型远程登录设备：下载/解压当天日志 → 按故障时间窗切片） ┐
                        kb（知识库检索，带机型/故障描述）                              ├→ is810
                                                                                      │     ├─ 是 → conclude_810（Titan810 诊断提示词）
                                                                                      │     └─ 否 → conclude_50（Skywalker 50 诊断提示词）
                                                                                      └→ diagnosis_text → parse
      → evidence（汇总日志摘要/摘录、知识库命中、取证文本与结论）
      → end（输出 ticket_id / family / label / conclusion / evidence / evidence_lines / suggested_status /
             log_source / log_summary / log_root / log_modules / log_files / log_excerpt_chars /
             kb_hit_count / skip_reason / poll_reason）
```

- `kb` 与 `fetch_logs` 并行执行，`is810` 等待两者完成后才进入对应机型的 LLM 节点。
- 全程没有任何改状态或写评论的 MCP 调用；只有 `get_ticket` 与 `list_ticket_comments` 两个只读工具。
- 结论中的 `suggested_status` 仅为建议值（3=已完成 / 6=问题分析），**不会**调用 `change_ticket_status` 或 `create_ticket_comment`。

## 前端查看

- 治理后台 → 工作流运行：打开任意一次运行，「取证与结论」区域展示 `conclusion`、`evidence` 原文及完整输出 JSON，可展开各节点输出（`ticket` / `comments_before` / `assess` / `fetch_logs` / `kb` / `conclude_50` / `conclude_810` / `parse` / `evidence`）。
- 能力详情页 → 使用：最近运行列表每条附带结论首行或跳过原因。

## 安装 / 更新

上传本 zip（`bms-ticket-auto-0.6.0.zip`）到 Market 能力管理，发布为工作流能力即可；发布后 `trigger.token` 以 `workflow.json` 中为准。

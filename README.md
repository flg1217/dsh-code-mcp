# @flg1217/dsh-code-mcp

把 `code-mcp` 代码桥作为 DSH 插件运行：在插件设置页配置服务、多个访问密钥和每个密钥可访问的文件夹；code-mcp 的 `spawn_agent` / `wait_agent` / `send_message` / `followup_task` / `interrupt_agent` 直接调度 **DSH 自己的 Agent 会话**，不再走 Codex 子代理。

## 功能

- **内置服务托管**：启动/停止/重启插件自己的 `server.py`（默认 `127.0.0.1:8932`）与 `host_runner.py`（保留 npm / 截图 / Docker 等宿主机工具）；状态目录默认 `~/.dsh/code-mcp`，与旧 code-mcp 完全隔离。
- **多 Key + 文件夹权限**：每个 key 可绑定一个或多个存在的文件夹路径；密钥配置中默认勾选“允许访问同级的 Git worktree”，会自动允许访问绑定目录同父目录下按规范命名（`<目录名>_<Name>`）且 `.git` 为指向 Git worktree 管理目录的有效文件/引用（含回指校验）的 linked Git worktree（可取消勾选）。普通目录、`.git` 目录、断链引用或非规范名字不会被识别。允许根在每次 `list_roots`、root 别名/路径解析以及文件、`apply_patch`、命令、宿主机任务等工具访问时按当前磁盘和配置实时重算：进程启动后新增的规范 worktree 立即出现，删除后立即消失，无需重载插件；`allowWorktrees=false` 的 key 始终看不到也访问不了同级 worktree。`server.py` 在请求入口按 Bearer Token 解析允许的 root，`list_roots` 只返回该 key 的目录，越界路径和未授权 root 一律拒绝。未绑定任何存在文件夹的 key 不可用，`/mcp` 返回 401。
- **DSH 子代理**：插件在 DSH 宿主进程内启动一个仅监听 loopback 的私有桥（随机端口 + 随机 token），`server.py` 的 agent 工具全部转发到这里。每次 `spawn_agent` 都会创建一个真实的 DSH Agent 会话（挂到对应工作区，标题 `Code MCP · 任务名`），模型与工具由 DSH 运行；子代理没有审批界面，因此每次启动/续跑前会自动切到 `danger-full-access` 完全访问预设（审批 `never`），避免卡在权限审批。`send_message` 通过 DSH 的 `Agent.steer()` 向运行中的子代理实时插入指令，在当前轮的下一个 step 边界生效；`followup_task` 负责空闲续聊，忙时按顺序排队下一轮。
- **直接向用户反馈与按 key 的调度主代理会话**：`tool_call_feedback` 是给 dot / GPT 主会话（总监）**直接向用户反馈**的工具——把工具调用的进度、结果、问题或需要用户确认的事项，经当前 key 绑定的 DSH 调度主代理会话（即与用户对话的会话）直接发给用户。**内部子代理不要调用本工具**：子代理使用自身内置的父代理通知机制，由总监汇总后再调用本工具反馈用户。每个 key 可在「编辑密钥」里选择一个 DSH 调度主代理会话（可按会话标题或 SessionId 搜索、手动刷新）。候选列表来自官方 `sessionController.list`，只保留工作目录位于该 key 允许目录（含按其 `allowWorktrees` 允许的规范同级 worktree）内的主会话，并排除归档、空白、子代理、旁支与迁移中会话；冷会话标题缺失时用官方 `sessionQuery.readTitle` 补齐，失败才回退「未命名会话」。投递通过 DSH `Agent.steer()` 进入该用户会话；未配置时返回「没有主代理在接收…」。来源 key 与目录范围在每次投递时都会重新校验，OAuth 令牌继承对应 key 的调度配置。
- **全局子代理开关**：`subagentEnabled` 是全局开关（默认启用），禁用后所有 key 调用 `spawn_agent` / `list_agents` / `wait_agent` / `send_message` / `followup_task` / `interrupt_agent` / `notify_parent` / 消息收发等子代理工具都会直接返回错误；已在运行的子代理不强制中断，文件工具、`get_current_session_info` 与用于直接向用户反馈的 `tool_call_feedback` 仍然可用。
- **模型选择**：设置页的供应商、模型和推理强度都是动态下拉，实时读取 DSH 当前注册的供应商 / 模型 / 推理强度（`llm.listProviders` / `listModels` / `resolveModelInfo`），并标记 DSH 当前默认项；切换供应商会自动刷新模型与强度选项，只显示该模型实际支持的强度。留空跟随 DSH 当前默认模型，配置只影响新建子代理，不改动全局默认模型。
- **远程访问**：参考 `@wenbin_wb/dsh-bridge` 的做法，在插件内提供统一入口反向代理（默认 `0.0.0.0:8942` → `127.0.0.1:8932`）和插件内 Cloudflare 临时 / 固定 Token 隧道。统一入口转发 `/healthz`、`/mcp`、`/shots/*.png` 以及 OAuth 2.1 发现 / 授权端点（`/.well-known/oauth-*`、`/authorize`、`/register`、`/token`）；`/mcp` 与 `/shots` 必须带访问密钥或 OAuth 令牌。OAuth 授权页需要输入一个已绑定存在文件夹的访问密钥，签发的 OAuth 令牌沿用该密钥的目录与 worktree 权限；根页面与内部 API 不对外。没有可用访问密钥时拒绝启动远程访问。插件不负责下载 cloudflared，只探测已填路径和系统 PATH，并提供两个一键复制的引导提示词（Windows 安装包 / Docker 容器，均为不含本机信息的通用模板）。
- **会话管理**：子代理会话直接出现在 DSH 会话列表与工作区下，侧边栏行尾有 Code MCP 图标和状态提示；打开即可看到完整对话，支持续聊、取消、排队和重启后恢复。
- **设置页卡片**：插件管理 → Code MCP，可编辑基础配置、全局子代理开关、DSH 子代理模型配置、远程访问配置、启停/重启服务、新增/编辑/删除 key、绑定多个目录、选择接收直接用户反馈的调度主代理会话、查看子代理与日志。密钥列表默认只显示末四位，点击密钥旁的复制图标可按需从同源接口复制完整密钥。

## Cloudflare 隧道与引导提示词

插件不会自动下载 `cloudflared`。在「插件 → Code MCP → 远程访问」按需要点击「复制 Windows 安装包提示词」或「复制 Docker 容器提示词」，粘贴给自己的 Agent 工具即可：

- **Windows 安装包 / 可执行文件**：安装官方 Windows 版 `cloudflared` 后，把绝对路径填入「cloudflared.exe 路径」（或加入 PATH），在「插件内 Cloudflare 隧道」选临时 / 固定 Token 隧道；不需要 Docker。不需要局域网访问统一入口时关闭「开放局域网/容器入口」，统一入口只监听本机。
- **Docker 容器**：开启「开放局域网/容器入口」并在面板读取「统一入口端口」；关闭「插件内 Cloudflare 隧道」以避免插件重复启动 cloudflared。由用户自己的 Agent 启动官方 `cloudflare/cloudflared:latest` 容器连接统一入口并管理隧道。该开关用于让容器访问统一入口，本身不建立公网隧道。

**界面字段含义**

- **开放局域网/容器入口**：开启后统一入口监听 `0.0.0.0:<统一入口端口>`，局域网设备或 Docker 容器可访问；关闭后统一入口只监听 `127.0.0.1`（仅在插件内隧道启动时需要）。
- **统一入口端口**：本机反向代理端口。统一入口只负责把请求转给 `127.0.0.1:8932` 的 MCP 服务，不负责公网隧道。
- **插件内 Cloudflare 隧道**：由插件启动本机 `cloudflared` 建立公网隧道；Docker 方式必须保持关闭。
- **访问密钥**：必须绑定至少一个存在的文件夹后才可使用；未绑定文件夹的密钥会被 `/mcp` 和 `/shots` 拒绝。

## 同 profile 的 dsh-bridge

同一 `web` profile 已安装并启用 `@wenbin_wb/dsh-bridge`（`2.17.13`），用于远程访问 DSH 本身（手机 / 公网控制台、IM 机器人等）；本插件只把 code-mcp 的 `/mcp` 端点按同样的局域网反代 + Cloudflare 隧道思路暴露出去。两者相互独立，可在 插件 → DSH Bridge / Code MCP 中分别配置。

## 通用扩展命令

核心代码只提供通用的 `list_commands` / `run_command`，不包含任何项目专用命令。项目专用的发布、Toy、后台反馈等操作放在独立的 `commands.json` 扩展配置中：

- 设置页「扩展命令配置（可选）」填写 JSON 文件路径；留空默认读取 `<状态目录>/commands.json`（默认 `~/.dsh/code-mcp/commands.json`）。
- 服务端和宿主机执行器读取同一份文件，MCP 端只暴露命令 ID、说明和参数，不暴露本机程序路径。
- 命令使用固定的 `program + args` 数组执行，不经过 shell；参数类型、必填、枚举、正则和上下界由服务端与执行器双重校验。
- `cwd` 和相对 `program` 必须落在当前授权 root 内。命令可以固定 `root` 别名；否则使用调用方 key 允许的默认 root。
- 长命令会返回 `queued` / `running`，用 `get_host_task` 查询结果。需要串行的命令可设置 `maxConcurrency: 1`。
- 修改 `commands.json` 后，在设置页点一次「重启服务」让两个 Python 进程重新加载注册表。

最小示例见 [`examples/commands.example.json`](examples/commands.example.json)。常用的文件、命令、git、npm、Docker、截图和 DSH 子代理能力仍由核心工具提供，不需要写进扩展命令。

命令配置结构：

```json
{
  "commands": [
    {
      "id": "publish_toy",
      "title": "发布 Toy link-only 预览",
      "description": "项目专用命令，脚本放在项目仓库里",
      "root": "AgentSLG",
      "timeoutSeconds": 900,
      "maxConcurrency": 1,
      "parameters": {
        "channel": {"type": "string", "required": true, "enum": ["link-only"]}
      },
      "steps": [
        {
          "name": "publish",
          "program": "${python}",
          "args": ["tools/project/publish_toy.py", "--channel", "${channel}"],
          "cwd": ".",
          "timeoutSeconds": 900
        }
      ]
    }
  ]
}
```

命令行里的 `${参数名}` 会替换为已校验的参数；内置 `${python}` 是该插件的 Python 解释器，`${root}` 是当前授权根目录。缺少可选参数时，包含该占位符的整个 argv 项会被省略，对应的 env 变量也会省略。不要在参数中写 `&&`、管道或 PowerShell 片段来指望 shell 解析——它们会作为普通字符串传给程序。

## 数据与接口

- 运行时配置：`<stateDir>/code-mcp-config.json`（含监听地址、key 权限表、私有 DSH 桥地址与 token）。
- 子代理元数据：`<stateDir>/dsh-agents.json`（DSH 会话映射与运行记录；DSH 重启后保留）。
- 新 key 的 MCP 连接：

```http
POST http://127.0.0.1:8932/mcp
Authorization: Bearer <key>
Content-Type: application/json
```

- 远程访问（开启“开放局域网/容器入口”后，以面板推荐的网卡地址或公网地址为准）：

```http
POST http://<LAN-IP>:8942/mcp
Authorization: Bearer <key>
Content-Type: application/json
```

- 面板内部模型目录接口（同源会话访问）：`GET /api/code-mcp/models`、`?provider=<id>`、`?provider=<id>&model=<id>`。
- 面板内部调度会话接口（同源会话访问）：`POST /api/code-mcp/sessions`，请求体 `{ "paths": ["<绝对路径>"], "allowWorktrees": true }`，返回该范围内可选的 DSH 主会话摘要；非 JSON 响应（如旧后端返回的 404 纯文本）会在设置页显示为带 HTTP 状态的可读错误。

- `spawn_agent` / `followup_task` 等返回的 `agent_id` / `run_id` 与 `wait_agent`、`get_runs` 兼容；最终回复取 DSH 会话对应轮次的最后一条 `assistant/message`。
- `tool_call_feedback`：仅供 dot / GPT 主会话或总监直接向用户反馈（消息经当前 key 的 DSH 调度主代理用户会话投递）；内部子代理不要调用，改用自身的父代理通知机制。

## 开发与验证

```powershell
pnpm install
pnpm typecheck
pnpm test
pnpm build

python tests/test_runtime.py       # 隔离端口验证多 key 目录权限
node tests/smoke-service.mjs       # 隔离端口验证 Node 服务管理
pnpm test                          # 含 config / model-catalog / remote-access 单元测试
```

DSH 子代理链路通过实际 `spawn_agent` / `wait_agent` / `send_message` / `followup_task` 调用验证：会话会出现在 DSH 会话列表，并记录所选 `provider` / `model` / `reasoningEffort`；运行中调用 `send_message` 会进入当前轮的下一步并由模型直接处理。

## 远程测试服务配置（插件扩展：通过本地反向代理映射开发端口供远程浏览器访问）

可将任意域名映射到本机任意本地端口（静态站点或前端开发端口），供远程浏览器直接访问本机测试页面：

- **DSH 设置面板配置**：在插件卡片「Code MCP」的「远程测试服务」区可直接编辑每条服务的名称、`hostname`（本机隧道的域名）、`localPort`（本机页面/前端端口）与 `apiPort`（`/api` 后端端口，默认 `10961`），保存到 `remoteTestServices` 后写入运行时快照 `code-mcp-config.json`，代理按 mtime 热加载，改本地端口无需重启代理。
- **通用纯反向代理（各实例独立配置隧道）**：`runtime/remote_test_proxy.py` 是一个普通的 HTTP 反向代理。每台主机按自身配置启动它（示例：`python runtime/remote_test_proxy.py --config <stateDir>/code-mcp-config.json --host 127.0.0.1 --port 8935`），并把对应隧道的 Public Hostname 指向 `http://host.docker.internal:8935`（或本机 IP 的 `8935`），远程客户端即可访问该主机的本地页面进行测试。
- **插件自动托管代理进程**：插件启动服务时（配置了非空 `remoteTestServices`）会自动启动 `remote_test_proxy.py` 监听 `remoteTestProxyPort`（默认 `8935`），停止或重启插件服务时一并结束该子进程，无需手工另开脚本。
- **免密钥、正常登录**：代理只服务已配置的 `hostname`（未登记域名返回 404），按请求 Host 把页面流量转到 `http://127.0.0.1:<localPort>`、`/api` 与 `/socket.io` 转到 `http://127.0.0.1:<apiPort>`；**不使用也不校验 MCP 密钥 / `access_key`**，打开干净网址直接进平台正常登录页，用测试账号正常登录，应用自身的 Cookie 原样透传。

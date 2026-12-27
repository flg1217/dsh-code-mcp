# @flg1217/dsh-code-mcp

把 `code-mcp` 代码桥作为 DSH 插件运行：在插件设置页配置服务、多个访问密钥和每个密钥可访问的文件夹；code-mcp 的 `spawn_agent` / `wait_agent` / `send_message` / `followup_task` / `interrupt_agent` 直接调度 **DSH 自己的 Agent 会话**，不再走 Codex 子代理。

## 功能

- **内置服务托管**：启动/停止/重启插件自己的 `server.py`（默认 `127.0.0.1:8932`）与 `host_runner.py`（保留 npm / 截图 / Docker 等宿主机工具）；状态目录默认 `~/.dsh/code-mcp`，与旧 code-mcp 完全隔离。
- **多 Key + 文件夹权限**：每个 key 可绑定一个或多个存在的文件夹路径；密钥配置中默认勾选“允许访问同级的 Git worktree”，会自动允许访问绑定目录同父目录下命名形如 `<目录名>_*` 且包含 `.git` 的 Git worktree（可取消勾选）。`server.py` 在请求入口按 Bearer Token 解析允许的 root，`list_roots` 只返回该 key 的目录，越界路径和未授权 root 一律拒绝。未绑定任何存在文件夹的 key 不可用，`/mcp` 返回 401。
- **DSH 子代理**：插件在 DSH 宿主进程内启动一个仅监听 loopback 的私有桥（随机端口 + 随机 token），`server.py` 的 agent 工具全部转发到这里。每次 `spawn_agent` 都会创建一个真实的 DSH Agent 会话（挂到对应工作区，标题 `Code MCP · 任务名`），模型与工具由 DSH 运行；子代理没有审批界面，因此每次启动/续跑前会自动切到 `danger-full-access` 完全访问预设（审批 `never`），避免卡在权限审批。`send_message` 通过 DSH 的 `Agent.steer()` 向运行中的子代理实时插入指令，在当前轮的下一个 step 边界生效；`followup_task` 负责空闲续聊，忙时按顺序排队下一轮。
- **模型选择**：设置页的供应商、模型和推理强度都是动态下拉，实时读取 DSH 当前注册的供应商 / 模型 / 推理强度（`llm.listProviders` / `listModels` / `resolveModelInfo`），并标记 DSH 当前默认项；切换供应商会自动刷新模型与强度选项，只显示该模型实际支持的强度。留空跟随 DSH 当前默认模型，配置只影响新建子代理，不改动全局默认模型。
- **远程访问**：参考 `@wenbin_wb/dsh-bridge` 的做法，在插件内提供统一入口反向代理（默认 `0.0.0.0:8942` → `127.0.0.1:8932`）和插件内 Cloudflare 临时 / 固定 Token 隧道。统一入口转发 `/healthz`、`/mcp`、`/shots/*.png` 以及 OAuth 2.1 发现 / 授权端点（`/.well-known/oauth-*`、`/authorize`、`/register`、`/token`）；`/mcp` 与 `/shots` 必须带访问密钥或 OAuth 令牌。OAuth 授权页需要输入一个已绑定存在文件夹的访问密钥，签发的 OAuth 令牌沿用该密钥的目录与 worktree 权限；根页面与内部 API 不对外。没有可用访问密钥时拒绝启动远程访问。插件不负责下载 cloudflared，只探测已填路径和系统 PATH，并提供两个一键复制的引导提示词（Windows 安装包 / Docker 容器，均为不含本机信息的通用模板）。
- **会话管理**：子代理会话直接出现在 DSH 会话列表与工作区下，侧边栏行尾有 Code MCP 图标和状态提示；打开即可看到完整对话，支持续聊、取消、排队和重启后恢复。
- **设置页卡片**：插件管理 → Code MCP，可编辑基础配置、DSH 子代理模型配置、远程访问配置、启停/重启服务、新增/编辑/删除 key、绑定多个目录、查看子代理与日志。密钥列表默认只显示末四位，点击密钥旁的复制图标可按需从同源接口复制完整密钥。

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

- `spawn_agent` / `followup_task` 等返回的 `agent_id` / `run_id` 与 `wait_agent`、`get_runs` 兼容；最终回复取 DSH 会话对应轮次的最后一条 `assistant/message`。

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

## 远程测试服务配置（插件扩展：在 DSH 面板映射本地端口供 dot 云电脑并行访问）

为避免占用本机 GPU/CPU 或并发浏览器撞车，可将任意公网域名映射到本机任意本地端口（静态站点或前端开发端口），供远端 dot 云电脑浏览器直接访问：

- **DSH 设置面板配置（推荐）**：在插件卡片「Code MCP」的「远程测试服务」区可直接编辑每条服务的名称、公网域名、`本地端口`（页面/前端实例端口）与`接口端口`（`/api` 和 `/socket.io` 转发目标端口，默认 `10961`），点「保存测试服务」即持久化到 `remoteTestServices`。
- **热生效机制**：`service-manager` 把 `remoteTestServices` 写入运行时快照 `code-mcp-config.json`；扩展代理热读该文件（按 mtime 检查），所以面板改本地端口保存后代理**无需重启**即可生效。
- 扩展代理组件：`runtime/remote_test_proxy.py`（纯 Python 标准库，独立进程默认监听 `127.0.0.1:8935`，不在局域网直接暴露；本地未热加载到面板配置时也可读取同目录 `remote-test-services.json` 作为后备）。启动方式示例：`python runtime/remote_test_proxy.py --config <stateDir>/code-mcp-config.json --port 8935`。
- 每个公网 `hostname` 需对应的 Cloudflare 隧道 Public Hostname 指向 `http://host.docker.internal:8935`（绕过 8942 远程反代的 `/mcp` 路径白名单）。代理按请求 `Host` 头把页面流量转发到 `http://127.0.0.1:<localPort>`，把 `/api`、`/socket.io` 请求转发到 `http://127.0.0.1:<apiPort>`。
- 鉴权复用插件 `code-mcp-config.json` 的 `keys` 静态访问密钥：支持 `Authorization: Bearer`，或浏览器首次以 `?access_key=<key>` 打开换取 HttpOnly 会话 Cookie 并 302 到干净 URL（Cookie host-only 且只存随机 sid，不同测试子域名互不透传；代理重启后重开带参 URL 一次即可换新会话）。无有效密钥一律 401；代理会话 Cookie 不转发给后端应用。
- 若隧道后端是开发页面，建议先 `vite build` 出静态快照并用轻量静态 HTTP 服务（SPA 回退到 `index.html`）承载本地端口，避免 Vite dev 数千个零散模块经隧道慢加载；打包后的 hash 资源可正常走浏览器缓存。

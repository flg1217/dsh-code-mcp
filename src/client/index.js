/**
 * Browser half of @flg1217/dsh-code-mcp.
 *
 * 1. plugins.item 设置卡：服务控制、连接地址、每个 key 绑定一个或多个文件夹。
 * 2. sidebar.session.row.leading：给镜像到 dsh 的 code-mcp 子代理会话加图标。
 */
window.__ModuleLoader__.load({
  id: '@flg1217/dsh-code-mcp',
  factory: (require) => {
    const module = { exports: {} }
    const exports = module.exports
    const react = require('react')
    const P = require('@deepseek-ai/dsh-client-ui-primitives')
    const { Button, Modal } = P
    const h = react.createElement

    const CSS = [
      '.dshCM_page{display:grid;gap:14px;min-width:0;padding:4px 0 16px;color:var(--dsw-alias-label-primary,#182230);container-type:inline-size;font-family:inherit}',
      '.dshCM_section{display:grid;gap:12px;min-width:0;padding:16px;border:1px solid var(--dsw-alias-border-l2,#d9e0ea);border-radius:16px;background:var(--dsw-alias-bg-layer-2,var(--dsw-alias-bg-layer-3,#fff))}',
      '.dshCM_hero{border-color:color-mix(in srgb,var(--dsw-alias-brand-primary,#496ccb) 28%,var(--dsw-alias-border-l2,#d9e0ea));background:linear-gradient(135deg,color-mix(in srgb,var(--dsw-alias-brand-primary,#496ccb) 9%,var(--dsw-alias-bg-layer-2,#fff)),var(--dsw-alias-bg-layer-2,#fff))}',
      '.dshCM_title{margin:0;font-size:16px;line-height:1.4;font-weight:650;letter-spacing:.01em}',
      '.dshCM_hero .dshCM_title{font-size:21px}',
      '.dshCM_caption{margin:3px 0 0;color:var(--dsw-alias-label-secondary,#475569);font-size:12px;line-height:1.6}',
      '.dshCM_head{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}',
      '.dshCM_headText{flex:1 1 12rem;min-width:0}',
      '.dshCM_actions{display:flex;align-items:center;flex-wrap:wrap;gap:6px;min-width:0}',
      '.dshCM_status{display:flex;align-items:center;gap:7px;width:max-content;margin:0;max-width:100%}',
      '.dshCM_status::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor;flex:none}',
      '.dshCM_endpoint{display:grid;gap:5px;min-width:0}',
      '.dshCM_endpointRow{display:flex;align-items:center;gap:8px;flex-wrap:wrap}',
      '.dshCM_endpointRow .dshCM_code{flex:1 1 15rem;min-width:0}',
      '.dshCM_metrics{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:0}',
      '.dshCM_metric{display:grid;gap:3px;min-width:0;padding:9px 10px;border-radius:10px;background:var(--dsw-alias-bg-layer-3,#f2f5fa);border:1px solid var(--dsw-alias-border-l2,#d9e0ea)}',
      '.dshCM_metric dt{color:var(--dsw-alias-label-secondary,#475569);font-size:11px}',
      '.dshCM_metric dd{margin:0;font-size:16px;font-weight:650;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}',
      '.dshCM_details{min-width:0;border-top:1px solid var(--dsw-alias-border-l2,#d9e0ea);padding-top:9px}',
      '.dshCM_details summary{cursor:pointer;color:var(--dsw-alias-label-secondary,#475569);font-size:12px;line-height:1.6}',
      '.dshCM_feedback:empty{display:none}',
      '.dshCM_feedback:not(:empty){position:sticky;bottom:0;z-index:1;border:1px solid var(--dsw-alias-border-l2,#d9e0ea);border-radius:10px;padding:9px 12px;background:var(--dsw-alias-bg-layer-2,#fff);box-shadow:0 -2px 8px #0001;font-size:12px;overflow-wrap:anywhere}',
      '.dshCM_empty{margin:0;border:1px dashed var(--dsw-alias-border-l2,#d9e0ea);border-radius:10px;padding:14px;color:var(--dsw-alias-label-secondary,#475569);font-size:12px;line-height:1.6}',
      '.dshCM_intro{margin:0;color:var(--dsw-alias-label-secondary,#475569);font-size:12px;line-height:1.6}',
      '.dshCM_options{display:grid;gap:8px;margin:0;padding:8px 0 0 1.25rem;font-size:12px;line-height:1.6}',
      '@container (max-width:480px){.dshCM_section{padding:12px}.dshCM_page .dshCM_grid{grid-template-columns:minmax(0,1fr)}.dshCM_headText{flex-basis:100%}.dshCM_metrics{gap:5px}.dshCM_metric{padding:7px}}',
      '.dshCM_field{display:flex;flex-direction:column;gap:6px;padding:12px 0;border-top:1px solid var(--dsw-alias-border-l2)}',
      '.dshCM_field:first-child{border-top:0}',
      '.dshCM_fieldHead{display:flex;align-items:center;gap:8px}',
      '.dshCM_label{flex:1;min-width:0;color:var(--dsw-alias-label-primary);font-size:13px;font-weight:500;line-height:1.5}',
      '.dshCM_hint{margin:0;color:var(--dsw-alias-label-secondary,#475569);font-size:12px;line-height:1.5}',
      '.dshCM_row{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:6px 0}',
      '.dshCM_grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px 14px}',
      '.dshCM_grid > label{display:grid;gap:5px;align-content:start;min-width:0;font-weight:500}',
      '.dshCM_input{width:100%;min-width:0;min-height:36px;box-sizing:border-box;border:1px solid var(--dsw-alias-border-l2);background:var(--dsw-alias-bg-layer-3);border-radius:8px;padding:7px 10px;color:var(--dsw-alias-label-primary);font-size:13px;line-height:1.5;font-family:inherit}',
      '.dshCM_input:disabled{opacity:.65;cursor:not-allowed}',
      '.dshCM_input:focus-visible,.dshCM_textarea:focus-visible,.dshCM_details summary:focus-visible{outline:2px solid var(--dsw-alias-brand-primary,#496ccb);outline-offset:2px}',
      '.dshCM_textarea{width:100%;box-sizing:border-box;min-height:84px;resize:vertical;border:1px solid var(--dsw-alias-border-l2);background:var(--dsw-alias-bg-layer-3);border-radius:8px;padding:8px 10px;color:var(--dsw-alias-label-primary);font-size:13px;line-height:1.55;font-family:inherit}',
      '.dshCM_badge{white-space:nowrap;border-radius:999px;padding:1px 8px;font-size:11px;font-weight:500;line-height:18px;background:var(--dsw-alias-bg-module-platform);color:var(--dsw-alias-label-secondary)}',
      '.dshCM_ok{background:rgba(48,154,100,.14);color:var(--dsw-alias-label-primary,#276749)}',
      '.dshCM_warn{background:rgba(205,140,40,.16);color:var(--dsw-alias-label-primary,#78350f)}',
      '.dshCM_err{background:rgba(205,72,72,.12);color:var(--dsw-alias-label-primary,#9b362d)}',
      '.dshCM_banner{border-radius:8px;padding:8px 10px;font-size:12px;line-height:1.5;overflow-wrap:anywhere}',
      '.dshCM_key{border:1px solid var(--dsw-alias-border-l2);border-radius:10px;padding:10px 12px;display:flex;flex-direction:column;gap:8px;background:var(--dsw-alias-bg-layer-3,#f5f7fa)}',
      '.dshCM_keyHead{display:flex;align-items:center;flex-wrap:wrap;gap:8px}',
      '.dshCM_keyName{flex:1 1 8rem;min-width:0;overflow-wrap:anywhere;font-size:13px;font-weight:600;color:var(--dsw-alias-label-primary)}',
      '.dshCM_paths{display:flex;flex-direction:column;gap:2px;margin:0;padding:0;list-style:none}',
      '.dshCM_path{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px;color:var(--dsw-alias-label-secondary);word-break:break-all}',
      '.dshCM_code{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px;background:var(--dsw-alias-bg-layer-3);border:1px solid var(--dsw-alias-border-l2);border-radius:8px;padding:8px 10px;overflow-wrap:anywhere;color:var(--dsw-alias-label-primary)}',
      '.dshCM_agents{display:flex;flex-direction:column;gap:4px}',
      '.dshCM_agent{display:flex;gap:8px;align-items:center;font-size:12px;padding:5px 8px;border-radius:6px;background:var(--dsw-alias-bg-layer-3)}',
      '.dshCM_agentName{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--dsw-alias-label-primary)}',
      '.dshCM_logs{margin:6px 0 0;max-height:180px;overflow:auto;white-space:pre-wrap;word-break:break-all;font-size:11px;line-height:1.45;background:var(--dsw-alias-bg-layer-3);border:1px solid var(--dsw-alias-border-l2);border-radius:8px;padding:8px}',
      '.dshCM_wide{width:min(620px,100%)}',
      '.dshCM_modalFooter{display:flex;align-items:center;flex-wrap:wrap;gap:10px 12px;width:100%;min-width:0}',
      '.dshCM_modalActions{display:flex;align-items:center;gap:8px;flex:0 0 auto;flex-wrap:nowrap}',
      '.dshCM_modalActions>*{flex:0 0 auto;white-space:nowrap}',
      '.dshCM_modalNote{flex:1 1 14rem;min-width:0;overflow-wrap:anywhere}',
      '.dshCM_mark{display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;flex:none;color:var(--dsw-alias-label-tertiary);position:relative}',
      '.dshCM_mark[data-state="running"]{color:var(--dsw-alias-brand-primary,#4b7bec)}',
      '.dshCM_markDot{position:absolute;right:0;bottom:1px;width:5px;height:5px;border-radius:50%;background:#39a56b}',
      '.dshCM_markDot[data-occupied="user"]{background:#d2902c}',
    ].join('')
    const tagId = '@flg1217/dsh-code-mcp/card.css'
    if (typeof document !== 'undefined' && document.querySelector('style[data-plugin-css=' + JSON.stringify(tagId) + ']') === null) {
      const tag = document.createElement('style')
      tag.dataset.plugin = '@flg1217/dsh-code-mcp'
      tag.dataset.pluginCss = tagId
      tag.textContent = CSS
      document.head.appendChild(tag)
    }

    const S = {
      value: s => s === null || s === undefined || typeof s === 'object' ? '' : String(s),
      bool: (s, fallback) => typeof s === 'boolean' ? s : fallback,
      num: (s, fallback) => Number.isFinite(Number(s)) ? Number(s) : fallback,
      stateLabel: state => ({ running: '运行中', queued: '排队中', idle: '空闲', ended: '已结束' }[state] ?? state ?? '未知'),
      looksAbsolute: p => /^([A-Za-z]:[\\/]|\\\\|\/|~|%[^%]+%)/.test(p),
      randomToken: () => {
        const bytes = new Uint8Array(24)
        if (typeof crypto !== 'undefined' && crypto.getRandomValues) crypto.getRandomValues(bytes)
        else for (let i = 0; i < bytes.length; i += 1) bytes[i] = Math.floor(Math.random() * 256)
        let binary = ''
        for (const b of bytes) binary += String.fromCharCode(b)
        return 'cmk_' + btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/g, '')
      },
      randomId: () => 'k_' + Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4),
      copy: async (text) => {
        try { await navigator.clipboard.writeText(text); return true } catch { return false }
      },
      jsonResponse: async (res, label) => {
        const text = await res.text()
        try {
          return JSON.parse(text)
        } catch {
          const clean = text.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim()
          const preview = clean.length > 120 ? clean.slice(0, 117) + '…' : clean
          const detail = preview ? `：${preview}` : ''
          throw new Error(`${label}接口返回了非 JSON 响应（HTTP ${res.status}）${detail}；可能是 DSH 插件后端尚未重载或接口暂不可用`)
        }
      },
    }

    const SCALARS = [
      { key: 'enabled', type: 'bool' },
      { key: 'autoStart', type: 'bool' },
      { key: 'subagentEnabled', type: 'bool' },
      { key: 'host', type: 'string' },
      { key: 'port', type: 'number' },
      { key: 'pythonPath', type: 'string' },
      { key: 'stateDir', type: 'string' },
      { key: 'commandConfigPath', type: 'string' },
      { key: 'subagentProvider', type: 'string' },
      { key: 'subagentModel', type: 'string' },
      { key: 'subagentReasoningEffort', type: 'string' },
      { key: 'remoteLanEnabled', type: 'bool' },
      { key: 'remotePort', type: 'number' },
      { key: 'remoteTunnelMode', type: 'string' },
      { key: 'cloudflaredPath', type: 'string' },
    ]

    function draftFromValue(v) {
      const src = v && typeof v === 'object' ? v : {}
      return {
        enabled: src.enabled !== false,
        autoStart: src.autoStart !== false,
        subagentEnabled: src.subagentEnabled !== false,
        host: typeof src.host === 'string' && src.host ? src.host : '127.0.0.1',
        port: String(src.port ?? 8932),
        pythonPath: S.value(src.pythonPath),
        stateDir: S.value(src.stateDir),
        commandConfigPath: S.value(src.commandConfigPath),
        subagentProvider: S.value(src.subagentProvider),
        subagentModel: S.value(src.subagentModel),
        subagentReasoningEffort: S.value(src.subagentReasoningEffort),
        remoteLanEnabled: src.remoteLanEnabled === true,
        remotePort: String(src.remotePort ?? 8942),
        remoteTunnelMode: ['quick', 'token'].includes(src.remoteTunnelMode) ? src.remoteTunnelMode : 'off',
        remoteTunnelToken: '',
        cloudflaredPath: S.value(src.cloudflaredPath),
        remoteTests: (Array.isArray(src.remoteTestServices) ? src.remoteTestServices : []).map(s => ({
          name: S.value(s && s.name),
          hostname: S.value(s && s.hostname),
          localPort: String((s && s.localPort) ?? 5181),
          apiPort: String((s && s.apiPort) ?? 10961),
        })),
      }
    }

    function buildCloudflaredWindowsPrompt() {
      return [
        '请在我的 Windows 机器上，用 Windows 安装包 / 可执行文件方式，为 DSH 的 Code MCP 插件配置 cloudflared 公网隧道。',
        '',
        '背景：',
        '- 要配置的插件是 @flg1217/dsh-code-mcp，设置入口：DSH → 插件 → Code MCP → 远程访问。',
        '- 插件不负责下载 cloudflared，需要你安装并配置。',
        '- 不要修改其他正在运行的服务或无关配置；先读取当前插件配置，再决定需要修改哪些字段。',
        '',
        '请按以下步骤执行：',
        '1. 优先使用官方安装方式（例如 winget install --id Cloudflare.cloudflared）；如果不可用，再用 Cloudflare 官方 release 的 Windows amd64/arm64 安装包或可执行文件，按本机架构选择。不要使用来源不明的二进制。',
        '2. 安装后运行 `cloudflared --version` 验证可执行，并找到绝对路径。',
        '3. 读取当前插件设置：在“cloudflared.exe 路径”填入该绝对路径（或确认已加入 PATH 可被探测）。确认至少有一个访问密钥绑定了存在且可访问的文件夹；未绑定文件夹的密钥不能访问任何文件或命令。',
        '4. 在“插件内 Cloudflare 隧道”选择“Cloudflare 临时隧道”或“Cloudflare 固定隧道 Token”。Windows 方式不需要 Docker，也不需要开启“开放局域网/容器入口”；如果不需要局域网访问统一入口，保持该项关闭，插件会让统一入口只监听本机。',
        '5. 验证隧道启动：公网 /healthz 返回 200；未带 key 访问 /mcp 和 /shots/*.png 返回 401。',
        '6. 完成后汇报：安装路径、`cloudflared --version` 输出、隧道类型与公网地址，以及还需要我在面板里点哪些开关。',
      ].join('\n')
    }

    function buildCloudflaredDockerPrompt() {
      return [
        '请在我的机器上，用 Docker 容器方式，为 DSH 的 Code MCP 插件配置 cloudflared 公网隧道。',
        '',
        '背景：',
        '- 要配置的插件是 @flg1217/dsh-code-mcp，设置入口：DSH → 插件 → Code MCP → 远程访问。',
        '- 插件不负责下载或启动 cloudflared，Docker 容器需要由你配置。',
        '- 不要修改其他正在运行的服务或无关配置；先读取当前插件配置，再决定需要修改哪些字段。',
        '',
        '请按以下步骤执行：',
        '1. 使用官方镜像 cloudflare/cloudflared:latest，不要使用第三方镜像；先确认本机 Docker 可用。',
        '2. 在插件“Code MCP → 远程访问”中开启“开放局域网/容器入口”，并读取面板显示的“统一入口端口”。这个开关的作用是让插件在 0.0.0.0:<端口> 启动统一入口，供 Docker 容器连接；它不是公网隧道，也不会暴露 DSH 页面。把“插件内 Cloudflare 隧道”设为“关闭”，避免插件和容器同时启动 cloudflared。',
        '3. 确认至少有一个访问密钥绑定了存在且可访问的文件夹；未绑定文件夹的密钥不能访问任何文件或命令。',
        '4. 临时隧道示例（Windows Docker Desktop）：docker run -d --name dsh-code-mcp-tunnel --restart unless-stopped cloudflare/cloudflared:latest tunnel --no-autoupdate --url http://host.docker.internal:<统一入口端口>',
        '   固定域名使用 Cloudflare 控制台生成/提供的 Tunnel Token：docker run -d --name dsh-code-mcp-tunnel --restart unless-stopped cloudflare/cloudflared:latest tunnel --no-autoupdate run --token <TUNNEL_TOKEN>（不要把真实 token 写进日志或聊天记录）。',
        '   如果 host.docker.internal 无法解析，尝试 --add-host=host.docker.internal:host-gateway 或改用宿主机局域网 IP；Linux 环境中用 --network host 并访问 127.0.0.1:<统一入口端口>。',
        '5. 用 docker logs dsh-code-mcp-tunnel 获取公网地址（临时隧道为 trycloudflare.com），验证公网 /healthz 返回 200；未带 key 访问 /mcp 和 /shots/*.png 返回 401。把公网地址告诉我。',
        '',
        '6. 完成后请汇报：容器名、docker ps 的验证结果、公网入口地址，以及还需要我在面板里点哪些开关。',
      ].join('\n')
    }

    function KeyModal({ open, mode, initial, onClose, onSave }) {
      const [name, setName] = react.useState('')
      const [token, setToken] = react.useState('')
      const [pathsText, setPathsText] = react.useState('')
      const [allowWorktrees, setAllowWorktrees] = react.useState(true)
      const [schedulerSessionId, setSchedulerSessionId] = react.useState('')
      const [sessions, setSessions] = react.useState([])
      const [sessionsLoading, setSessionsLoading] = react.useState(false)
      const [sessionsError, setSessionsError] = react.useState('')
      const [sessionQuery, setSessionQuery] = react.useState('')
      const [sessionsReload, setSessionsReload] = react.useState(0)
      const [generated, setGenerated] = react.useState(false)
      const [note, setNote] = react.useState('')
      react.useEffect(() => {
        if (!open) return
        setName(initial?.name ?? '')
        setToken('')
        setPathsText((initial?.paths ?? []).join('\n'))
        setAllowWorktrees(initial?.allowWorktrees !== false)
        setSchedulerSessionId(initial?.schedulerSessionId ?? '')
        setSessions([])
        setSessionsLoading(true)
        setSessionsError('')
        setSessionQuery('')
        setGenerated(false)
        setNote('')
      }, [open, initial])

      react.useEffect(() => {
        if (!open) return undefined
        const paths = pathsText.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
        let cancelled = false
        setSessionsLoading(true)
        setSessionsError('')
        const timer = setTimeout(() => {
          void (async () => {
            try {
              const res = await fetch('/api/code-mcp/sessions', {
                method: 'POST', credentials: 'same-origin', headers: { 'content-type': 'application/json' },
                body: JSON.stringify({ paths, allowWorktrees }),
              })
              const data = await S.jsonResponse(res, '会话列表')
              if (cancelled) return
              if (!data.ok) {
                const message = data.error || ('HTTP ' + res.status)
                setSessions([])
                setSchedulerSessionId('')
                setSessionsError(message)
                setNote('DSH 会话列表加载失败，已清空调度主代理选择：' + message)
                return
              }
              setSessions(Array.isArray(data.sessions) ? data.sessions : [])
              setNote(prev => prev.startsWith('DSH 会话列表加载失败') || prev.startsWith('原选择的 DSH 调度主代理会话') ? '' : prev)
            } catch (error) {
              if (cancelled) return
              const message = error instanceof Error ? error.message : String(error)
              setSessions([])
              setSchedulerSessionId('')
              setSessionsError(message)
              setNote('DSH 会话列表加载失败，已清空调度主代理选择：' + message)
            } finally {
              if (!cancelled) setSessionsLoading(false)
            }
          })()
        }, 250)
        return () => { cancelled = true; clearTimeout(timer) }
      }, [open, pathsText, allowWorktrees, sessionsReload])

      react.useEffect(() => {
        if (!open || sessionsLoading || sessionsError !== '' || schedulerSessionId === '') return
        if (!sessions.some(item => item.sessionId === schedulerSessionId)) {
          setSchedulerSessionId('')
          setNote('原选择的 DSH 调度主代理会话不在当前密钥的目录范围内，已清空，请重新选择')
        }
      }, [open, sessions, sessionsLoading, sessionsError, schedulerSessionId])

      const generate = () => {
        setToken(S.randomToken())
        setGenerated(true)
        setNote('已生成新密钥，保存后才会生效；请先复制保存。')
      }
      const submit = async () => {
        const trimmedName = name.trim()
        const paths = pathsText.split(/\r?\n/).map(line => line.trim()).filter(Boolean)
        if (trimmedName === '') { setNote('请填写密钥名称'); return }
        if (paths.length === 0) { setNote('至少绑定一个文件夹路径'); return }
        if (mode === 'new' && token.trim() === '') { setNote('请填写或生成访问密钥'); return }
        const nonAbsolute = paths.filter(p => !S.looksAbsolute(p))
        if (nonAbsolute.length > 0) { setNote('请使用绝对路径（或 ~ / %VAR% 开头）：' + nonAbsolute[0]); return }
        const schedulerId = schedulerSessionId.trim()
        if (schedulerId !== '') {
          if (sessionsLoading) { setNote('正在加载 DSH 会话列表，请稍候'); return }
          if (sessionsError !== '') { setNote('会话列表加载失败，无法校验已选会话，请重试或清空选择'); return }
          if (!sessions.some(item => item.sessionId === schedulerId)) {
            setNote('已选 DSH 调度主代理会话不在当前密钥的目录范围内，请重新选择')
            return
          }
          try {
            const res = await fetch('/api/code-mcp/sessions', {
              method: 'POST', credentials: 'same-origin', headers: { 'content-type': 'application/json' },
              body: JSON.stringify({ paths, allowWorktrees }),
            })
            const data = await S.jsonResponse(res, '会话列表')
            if (!data.ok) { setNote('保存前校验会话列表失败：' + (data.error || ('HTTP ' + res.status))); return }
            const latest = Array.isArray(data.sessions) ? data.sessions : []
            setSessions(latest)
            if (!latest.some(item => item.sessionId === schedulerId)) {
              setSchedulerSessionId('')
              setNote('已选 DSH 调度主代理会话已不在当前目录范围内，已清空，请重新选择后再保存')
              return
            }
          } catch (error) {
            setNote('保存前校验会话列表失败：' + (error instanceof Error ? error.message : String(error)))
            return
          }
        }
        onSave({ name: trimmedName, token: token.trim(), paths, allowWorktrees, schedulerSessionId: schedulerId })
      }

      const sessionSearch = sessionQuery.trim().toLowerCase()
      const matchingSessions = sessions.filter(item => sessionSearch === ''
        || String(item.title || '').toLowerCase().includes(sessionSearch)
        || String(item.sessionId || '').toLowerCase().includes(sessionSearch))
      const selectedSession = sessions.find(item => item.sessionId === schedulerSessionId)
      const sessionChoices = selectedSession !== undefined && !matchingSessions.some(item => item.sessionId === selectedSession.sessionId)
        ? [selectedSession, ...matchingSessions] : matchingSessions

      return h(Modal, {
        open, onClose, title: mode === 'new' ? '新增 Code MCP 密钥' : '编辑 Code MCP 密钥',
        closeLabel: '关闭', className: 'dshCM_wide',
        footer: h('div', { className: 'dshCM_modalFooter' },
          h('div', { className: 'dshCM_modalActions' },
            h(Button, { size: 'md', onClick: () => { void submit() } }, '保存'),
            h(Button, { size: 'md', variant: 'ghost', onClick: onClose }, '取消'),
          ),
          h('span', { className: 'dshCM_hint dshCM_modalNote', role: 'status' }, note),
        ),
      }, h('div', { style: { display: 'flex', flexDirection: 'column', gap: 10 } },
        h('div', { className: 'dshCM_field' },
          h('label', { className: 'dshCM_label', htmlFor: 'dshCM_keyName' }, '名称'),
          h('input', { id: 'dshCM_keyName', className: 'dshCM_input', value: name, placeholder: '例如：主开发机', onChange: e => setName(e.target.value) }),
        ),
        h('div', { className: 'dshCM_field' },
          h('div', { className: 'dshCM_fieldHead' },
            h('label', { className: 'dshCM_label', htmlFor: 'dshCM_keyToken' }, '访问密钥（Bearer Token）'),
            h(Button, { size: 'sm', variant: 'ghost', onClick: generate }, generated ? '重新生成' : '生成密钥'),
            token ? h(Button, { size: 'sm', variant: 'ghost', onClick: async () => { const ok = await S.copy(token); setNote(ok ? '已复制到剪贴板' : '复制失败，请手动复制') } }, '复制') : null,
          ),
          h('input', {
            id: 'dshCM_keyToken', className: 'dshCM_input', type: 'text', autoComplete: 'off', spellCheck: false,
            value: token, onChange: e => { setToken(e.target.value); setGenerated(false) },
            placeholder: mode === 'new' ? '生成或粘贴一个密钥' : '留空表示不修改现有密钥',
          }),
          h('p', { className: 'dshCM_hint' }, '保存后列表默认只显示末四位；点击密钥旁的复制图标可复制完整密钥。'),
        ),
        h('div', { className: 'dshCM_field' },
          h('label', { className: 'dshCM_label', htmlFor: 'dshCM_keyFolders' }, '可访问文件夹（每行一个，可填多个）'),
          h('textarea', {
            id: 'dshCM_keyFolders', className: 'dshCM_textarea', value: pathsText, spellCheck: false,
            placeholder: 'D:\\Projects\\project-a\nD:\\Projects\\project-b',
            onChange: e => setPathsText(e.target.value),
          }),
          h('p', { className: 'dshCM_hint' }, '该密钥只能读取/修改这些目录（含子目录）；目录不存在会被忽略并提示。'),
          h('label', { className: 'dshCM_row', style: { cursor: 'pointer' } },
            h('input', { type: 'checkbox', checked: allowWorktrees, onChange: e => setAllowWorktrees(e.target.checked) }),
            h('span', { className: 'dshCM_hint' }, '允许访问同级的 Git worktree（默认勾选）'),
          ),
          h('p', { className: 'dshCM_hint' }, '勾选后，会自动允许访问每个绑定目录同父目录下按规范命名（<目录名>_<Name>）且 .git 引用有效的 linked Git worktree；取消勾选则只允许上面列出的目录。'),
        ),
        h('div', { className: 'dshCM_field' },
          h('div', { className: 'dshCM_fieldHead' },
            h('label', { className: 'dshCM_label', htmlFor: 'dshCM_keyScheduler' }, 'DSH 调度主代理会话（直接向用户反馈的接收会话，可选）'),
            h(Button, { size: 'sm', variant: 'ghost', disabled: sessionsLoading, onClick: () => setSessionsReload(value => value + 1) }, sessionsLoading ? '加载中…' : '刷新会话'),
          ),
          h('input', {
            className: 'dshCM_input', value: sessionQuery, placeholder: '搜索会话名称或 SessionId', 'aria-label': '搜索 DSH 会话',
            spellCheck: false, disabled: sessions.length === 0, onChange: e => setSessionQuery(e.target.value),
          }),
          h('select', {
            id: 'dshCM_keyScheduler', className: 'dshCM_input', value: schedulerSessionId,
            onChange: e => setSchedulerSessionId(e.target.value),
          },
            h('option', { value: '' }, sessionsLoading ? '正在加载会话…' : '不指定（没有主代理在接收）'),
            sessionChoices.map(item => h('option', { key: item.sessionId, value: item.sessionId },
              String(item.title || '未命名会话') + (item.running ? ' · 运行中' : '') + ' · ' + String(item.sessionId).slice(0, 8))),
          ),
          h('p', { className: 'dshCM_hint' }, sessionsLoading
            ? '正在按当前密钥目录加载 DSH 会话列表…'
            : sessionsError ? 'DSH 会话列表加载失败：' + sessionsError
              : sessions.length === 0 ? '当前密钥目录范围内没有可选会话；调整目录或同级 Git worktree 选项后会自动重新加载。'
                : '仅列出工作目录位于该密钥允许目录（含已允许的同级 Git worktree）内的 DSH 会话，选择结果保存为 DSH SessionId。tool_call_feedback 用于让 dot / GPT 主会话或总监直接向用户反馈进度、结果、问题或需确认事项，消息经这里选择的用户会话投递；留空时调用会返回「没有主代理在接收」。内部子代理不要调用该工具，改用自身内置的父代理通知机制，由总监汇总后再反馈用户。'),
        ),
      ))
    }

    function RowMark({ sessionId, useSessions }) {
      const mark = useSessions(state => state?.byId?.[sessionId]?.projectionValues?.codeMcp
        ?? state?.projectionsBySession?.[sessionId]?.values?.codeMcp ?? null)
      if (!mark) return null
      const running = mark.state === 'running' || mark.state === 'queued'
      const label = 'Code MCP · ' + (mark.taskName || '子代理') + ' · ' + S.stateLabel(mark.state)
      const Icon = P.IconCodeOutlineRegular
      return h('span', {
        className: 'dshCM_mark', title: label, role: 'img', 'aria-label': label, 'data-state': mark.state,
      },
        Icon ? h(Icon, { size: 14 }) : h('span', null, 'C'),
        running ? h('span', { className: 'dshCM_markDot', 'data-occupied': mark.occupiedBy ?? '' }) : null,
      )
    }

    function CodeMcpCard(props) {
      if (props.view === 'summary') return 'Code MCP 桥：多密钥目录权限、内置服务托管与子代理会话管理'
      const scope = props.scope
      const [snap, setSnap] = react.useState(() => scope.getSnapshot())
      const [draft, setDraft] = react.useState(() => draftFromValue(scope.getSnapshot().value))
      const [status, setStatus] = react.useState(null)
      const [statusError, setStatusError] = react.useState('')
      const [note, setNote] = react.useState('')
      const [busy, setBusy] = react.useState('')
      const [modal, setModal] = react.useState(null)
      const [providerCatalog, setProviderCatalog] = react.useState({ providers: [], default: null, error: '', loading: true })
      const [modelOptions, setModelOptions] = react.useState([])
      const [modelLoading, setModelLoading] = react.useState(false)
      const [modelError, setModelError] = react.useState('')
      const [effortOptions, setEffortOptions] = react.useState([])
      const [effortDefault, setEffortDefault] = react.useState(null)
      const [effortLoading, setEffortLoading] = react.useState(false)
      const [effortError, setEffortError] = react.useState('')

      react.useEffect(() => {
        setSnap(scope.getSnapshot())
        return scope.subscribe(() => setSnap(scope.getSnapshot()))
      }, [scope])
      react.useEffect(() => {
        if (snap.value !== undefined) setDraft(draftFromValue(snap.value))
      }, [snap.value])

      const loadStatus = react.useCallback(async () => {
        try {
          const res = await fetch('/api/code-mcp/status', { credentials: 'same-origin' })
          const data = await S.jsonResponse(res, '服务状态')
          if (data.status) { setStatus(data.status); setStatusError('') }
          else setStatusError(data.error || ('HTTP ' + res.status))
        } catch (error) {
          setStatusError(error instanceof Error ? error.message : String(error))
        }
      }, [])
      react.useEffect(() => {
        void loadStatus()
        const timer = setInterval(() => { void loadStatus() }, 2500)
        return () => clearInterval(timer)
      }, [loadStatus])

      const loadProviders = react.useCallback(async () => {
        setProviderCatalog(prev => ({ ...prev, loading: true }))
        try {
          const res = await fetch('/api/code-mcp/models', { credentials: 'same-origin' })
          const data = await S.jsonResponse(res, '模型目录')
          if (data.ok) setProviderCatalog({ providers: Array.isArray(data.providers) ? data.providers : [], default: data.default ?? null, error: '', loading: false })
          else setProviderCatalog(prev => ({ ...prev, error: data.error || ('HTTP ' + res.status), loading: false }))
        } catch (error) {
          setProviderCatalog(prev => ({ ...prev, error: error instanceof Error ? error.message : String(error), loading: false }))
        }
      }, [])
      react.useEffect(() => { void loadProviders() }, [loadProviders])

      react.useEffect(() => {
        const provider = draft.subagentProvider.trim()
        let cancelled = false
        if (provider === '') {
          setModelOptions([]); setModelError(''); setModelLoading(false)
          return undefined
        }
        setModelLoading(true); setModelError('')
        void (async () => {
          try {
            const res = await fetch('/api/code-mcp/models?provider=' + encodeURIComponent(provider), { credentials: 'same-origin' })
            const data = await S.jsonResponse(res, '模型目录')
            if (cancelled) return
            if (!data.ok) { setModelOptions([]); setModelError(data.error || ('HTTP ' + res.status)); return }
            const models = Array.isArray(data.models) ? data.models : []
            setModelOptions(models); setModelError('')
            setDraft(prev => {
              if (prev.subagentProvider.trim() !== provider) return prev
              if (models.length === 0) return prev
              if (prev.subagentModel !== '' && models.some(m => m.id === prev.subagentModel)) return prev
              const preferred = models.find(m => m.default)?.id || models[0]?.id || ''
              return { ...prev, subagentModel: preferred, subagentReasoningEffort: '' }
            })
          } catch (error) {
            if (!cancelled) { setModelOptions([]); setModelError(error instanceof Error ? error.message : String(error)) }
          } finally {
            if (!cancelled) setModelLoading(false)
          }
        })()
        return () => { cancelled = true }
      }, [draft.subagentProvider])

      react.useEffect(() => {
        const provider = draft.subagentProvider.trim()
        const model = draft.subagentModel.trim()
        let cancelled = false
        if (provider === '' || model === '') {
          setEffortOptions([]); setEffortDefault(null); setEffortError(''); setEffortLoading(false)
          return undefined
        }
        setEffortLoading(true); setEffortError('')
        void (async () => {
          try {
            const res = await fetch('/api/code-mcp/models?provider=' + encodeURIComponent(provider) + '&model=' + encodeURIComponent(model), { credentials: 'same-origin' })
            const data = await S.jsonResponse(res, '模型目录')
            if (cancelled) return
            if (!data.ok) { setEffortOptions([]); setEffortDefault(null); setEffortError(data.error || ('HTTP ' + res.status)); return }
            const efforts = Array.isArray(data.efforts) ? data.efforts : []
            setEffortOptions(efforts)
            setEffortDefault(typeof data.defaultEffort === 'string' ? data.defaultEffort : null)
            setEffortError('')
            setDraft(prev => {
              if (prev.subagentProvider.trim() !== provider || prev.subagentModel.trim() !== model) return prev
              if (prev.subagentReasoningEffort === '' || efforts.some(e => e.id === prev.subagentReasoningEffort)) return prev
              return { ...prev, subagentReasoningEffort: '' }
            })
          } catch (error) {
            if (!cancelled) { setEffortOptions([]); setEffortDefault(null); setEffortError(error instanceof Error ? error.message : String(error)) }
          } finally {
            if (!cancelled) setEffortLoading(false)
          }
        })()
        return () => { cancelled = true }
      }, [draft.subagentProvider, draft.subagentModel])

      const act = react.useCallback(async (action) => {
        setBusy(action); setNote('')
        try {
          const res = await fetch('/api/code-mcp/action', {
            method: 'POST', credentials: 'same-origin', headers: { 'content-type': 'application/json' },
            body: JSON.stringify({ action }),
          })
          const data = await S.jsonResponse(res, '服务控制')
          if (data.status) setStatus(data.status)
          if (!data.ok) setNote(data.error || ('操作失败 HTTP ' + res.status))
          else setNote(action === 'stop' ? '服务已停止' : '操作完成')
        } catch (error) { setNote(error instanceof Error ? error.message : String(error)) }
        finally { setBusy(''); void loadStatus() }
      }, [loadStatus])

      const value = snap.value && typeof snap.value === 'object' ? snap.value : {}
      const keys = Array.isArray(value.keys) ? value.keys : []
      const publicBase = (typeof value.publicBase === 'string' ? value.publicBase : '').trim().replace(/\/+$/, '')

      const saveScalars = react.useCallback(async () => {
        const ops = []
        const port = Number(draft.port)
        if (!Number.isInteger(port) || port < 1 || port > 65535) { setNote('端口需为 1-65535 的整数'); return }
        const remotePort = Number(draft.remotePort)
        if (!Number.isInteger(remotePort) || remotePort < 1 || remotePort > 65535) { setNote('远程访问端口需为 1-65535 的整数'); return }
        const provider = draft.subagentProvider.trim()
        const model = draft.subagentModel.trim()
        if ((provider === '') !== (model === '')) { setNote('DSH 子代理供应商与模型需同时填写，或都留空使用默认'); return }
        const remoteEnabled = draft.remoteLanEnabled === true || draft.remoteTunnelMode !== 'off'
        if (remoteEnabled && remotePort === port) { setNote('远程访问端口不能与本地 MCP 端口相同'); return }
        const normalized = {
          ...draft, port, host: draft.host.trim() || '127.0.0.1',
          subagentEnabled: draft.subagentEnabled !== false,
          subagentProvider: provider, subagentModel: model,
          subagentReasoningEffort: provider !== '' && model !== '' ? draft.subagentReasoningEffort.trim() : '',
          remotePort, remoteLanEnabled: draft.remoteLanEnabled === true,
          remoteTunnelMode: ['quick', 'token'].includes(draft.remoteTunnelMode) ? draft.remoteTunnelMode : 'off',
          cloudflaredPath: draft.cloudflaredPath.trim(),
        }
        for (const field of SCALARS) {
          const next = normalized[field.key]
          const prev = value[field.key]
          const prevNorm = field.type === 'string' ? (prev ?? '') : prev
          if (next === prevNorm) continue
          if (next === '' || next === undefined || next === null) ops.push({ op: 'unset', path: [field.key] })
          else ops.push({ op: 'set', path: [field.key], value: next })
        }
        const remoteToken = draft.remoteTunnelToken.trim()
        if (remoteToken !== '') ops.push({ op: 'set', path: ['remoteTunnelToken'], value: remoteToken })
        if (ops.length === 0) { setNote('没有改动'); return }
        setBusy('save')
        try {
          const ok = await scope.mutate(ops)
          setNote(ok ? '已保存，服务配置会自动同步' : '保存失败，请检查配置')
        } catch (error) { setNote(error instanceof Error ? error.message : String(error)) }
        finally { setBusy('') }
      }, [scope, draft, value])

      const saveRemoteTests = react.useCallback(async () => {
        const rows = Array.isArray(draft.remoteTests) ? draft.remoteTests : []
        const cleaned = []
        for (const r of rows) {
          const hostname = String(r.hostname || '').trim().toLowerCase()
          const localPort = Number(r.localPort)
          const apiPort = Number(r.apiPort || 10961)
          if (!hostname) { setNote('测试服务的公网域名不能为空'); return }
          if (!Number.isInteger(localPort) || localPort < 1 || localPort > 65535) { setNote('测试服务的本地端口需为 1-65535 整数'); return }
          if (!Number.isInteger(apiPort) || apiPort < 1 || apiPort > 65535) { setNote('接口端口需为 1-65535 整数'); return }
          cleaned.push({ name: String(r.name || '').trim(), hostname, localPort, apiPort })
        }
        try {
          const ok = await scope.mutate([{ op: 'set', path: ['remoteTestServices'], value: cleaned }])
          setNote(ok ? '远程测试服务已保存，本地端口即时生效' : '保存失败，请检查配置')
        } catch (error) { setNote(error instanceof Error ? error.message : String(error)) }
      }, [scope, draft.remoteTests])

      const clearRemoteToken = react.useCallback(async () => {
        try {
          await scope.mutate([{ op: 'unset', path: ['remoteTunnelToken'] }])
          setNote('已清除 Cloudflare 隧道 Token')
        } catch (error) { setNote(error instanceof Error ? error.message : String(error)) }
      }, [scope])

      const cloudflaredWindowsPrompt = buildCloudflaredWindowsPrompt()
      const cloudflaredDockerPrompt = buildCloudflaredDockerPrompt()

      const copyCloudflaredPrompt = react.useCallback(async (label, prompt) => {
        const ok = await S.copy(prompt)
        setNote(ok ? '已复制 ' + label + '提示词，请粘贴给你的 Agent 工具' : '复制失败，请展开下方提示词手动复制')
      }, [])

      const saveKey = react.useCallback(async (payload) => {
        try {
          if (modal?.mode === 'new') {
            const entry = {
              id: S.randomId(), name: payload.name, token: payload.token, hint: payload.token.slice(-4), paths: payload.paths,
              allowWorktrees: payload.allowWorktrees !== false,
              schedulerSessionId: payload.schedulerSessionId || '',
            }
            await scope.mutate([{ op: 'set', path: ['keys', String(keys.length)], value: entry }])
          } else if (modal?.mode === 'edit') {
            const idx = String(modal.index)
            const ops = [
              { op: 'set', path: ['keys', idx, 'name'], value: payload.name },
              { op: 'set', path: ['keys', idx, 'paths'], value: payload.paths },
              { op: 'set', path: ['keys', idx, 'allowWorktrees'], value: payload.allowWorktrees !== false },
              { op: 'set', path: ['keys', idx, 'schedulerSessionId'], value: payload.schedulerSessionId || '' },
            ]
            if (payload.token !== '') {
              ops.push({ op: 'set', path: ['keys', idx, 'token'], value: payload.token })
              ops.push({ op: 'set', path: ['keys', idx, 'hint'], value: payload.token.slice(-4) })
            }
            await scope.mutate(ops)
          }
          setModal(null); setNote('密钥已保存')
        } catch (error) { setNote(error instanceof Error ? error.message : String(error)) }
      }, [scope, modal, keys.length])

      const deleteKey = react.useCallback(async (index) => {
        try { await scope.mutate([{ op: 'unset', path: ['keys', String(index)] }]); setNote('已删除密钥') }
        catch (error) { setNote(error instanceof Error ? error.message : String(error)) }
      }, [scope])

      const copyKeySecret = react.useCallback(async (key, index) => {
        try {
          const id = typeof key.id === 'string' && key.id.trim() !== '' ? key.id.trim() : 'key-' + (index + 1)
          const params = new URLSearchParams({ id, index: String(index) })
          const res = await fetch('/api/code-mcp/key?' + params.toString(), { credentials: 'same-origin' })
          const data = await S.jsonResponse(res, '密钥')
          if (!data.ok || typeof data.token !== 'string' || data.token === '') {
            setNote(data.error || ('读取密钥失败 HTTP ' + res.status))
            return
          }
          const ok = await S.copy(data.token)
          setNote(ok ? '密钥已复制到剪贴板' : '复制失败，请重试')
        } catch (error) { setNote(error instanceof Error ? error.message : String(error)) }
      }, [])

      const sectionHead = (title, description, ...actions) => h('div', { className: 'dshCM_head' },
        h('div', { className: 'dshCM_headText' },
          h('h2', { className: 'dshCM_title' }, title),
          h('p', { className: 'dshCM_caption' }, description),
        ),
        actions.length ? h('div', { className: 'dshCM_actions' }, ...actions) : null,
      )
      const badge = ([label, tone]) => h('span', { className: 'dshCM_badge dshCM_status ' + tone }, label)
      const metric = (label, count) => h('div', { className: 'dshCM_metric' }, h('dt', null, label), h('dd', null, count ?? '—'))

      const st = status
      const stateBadge = statusError ? [st ? '状态更新失败' : '状态不可用', 'dshCM_err'] : !st ? ['读取中', ''] : st.starting ? ['启动中', 'dshCM_warn']
        : st.running && st.server.healthy && st.runner.online ? ['运行中', 'dshCM_ok']
          : st.running ? ['异常（部分进程未就绪）', 'dshCM_warn'] : ['已停止', '']
      const providerValue = draft.subagentProvider.trim()
      const providerList = providerCatalog.providers || []
      const modelValue = draft.subagentModel.trim()
      const effortValue = draft.subagentReasoningEffort.trim()
      const remote = st?.remote || null
      const tunnelMode = remote?.tunnel?.mode || 'off'
      const publicEndpoint = tunnelMode !== 'off' && remote?.tunnel?.endpoint
        ? remote.tunnel.endpoint
        : (publicBase ? publicBase + '/mcp' : '')
      const displayEndpoint = publicEndpoint || st?.endpoint || ''
      const remoteBadge = statusError ? ['状态不可用', 'dshCM_err'] : !st ? ['读取中', ''] : !remote || (!remote.lanEnabled && tunnelMode === 'off')
        ? ['未启用', '']
        : remote.error || remote.tunnel?.state === 'error'
          ? ['异常', 'dshCM_err']
          : remote.proxyRunning && (tunnelMode === 'off' || remote.tunnel?.running)
            ? ['运行中', 'dshCM_ok']
            : ['启动中', 'dshCM_warn']

      return h('div', { className: 'dshCM_page' },
        h('section', { className: 'dshCM_section dshCM_hero', 'aria-label': '服务概览' },
          sectionHead('服务概览', '在 DSH 中托管 MCP 服务和子代理会话。',
            badge(stateBadge),
            h(Button, { size: 'sm', onClick: () => act('start'), disabled: busy !== '' || !draft.enabled }, busy === 'start' ? '启动中…' : '启动'),
            h(Button, { size: 'sm', variant: 'ghost', onClick: () => act('stop'), disabled: busy !== '' }, busy === 'stop' ? '停止中…' : '停止'),
            h(Button, { size: 'sm', variant: 'ghost', onClick: () => act('restart'), disabled: busy !== '' || !draft.enabled }, busy === 'restart' ? '重启中…' : '重启'),
          ),
          displayEndpoint ? h('div', { className: 'dshCM_endpoint' },
            h('span', { className: 'dshCM_hint' }, publicEndpoint ? '公网 MCP 地址' : '本地 MCP 地址'),
            h('div', { className: 'dshCM_endpointRow' },
              h('code', { className: 'dshCM_code' }, displayEndpoint),
              h(Button, { size: 'sm', variant: 'ghost', onClick: async () => { const ok = await S.copy(displayEndpoint); setNote(ok ? '地址已复制' : '复制失败') } }, '复制地址'),
            ),
            h('p', { className: 'dshCM_hint' }, 'POST · Authorization: Bearer <key>' + (publicEndpoint && st?.endpoint ? ' · 本地：' + st.endpoint : '')),
          ) : null,
          st ? h('dl', { className: 'dshCM_metrics' },
            metric('访问密钥', st.keys), metric('子代理', st.agentCount), metric('本地端口', st.port),
          ) : null,
          st?.warnings?.length ? h('div', { className: 'dshCM_banner dshCM_warn' }, st.warnings.join('；')) : null,
          (st?.error || statusError) ? h('div', { className: 'dshCM_banner dshCM_err' }, st?.error || statusError) : null,
          st?.agents?.length ? h('details', { className: 'dshCM_details' },
            h('summary', null, '子代理会话（' + st.agents.length + '）'),
            h('div', { className: 'dshCM_agents' }, st.agents.map(a => h('div', { className: 'dshCM_agent', key: a.agentId },
              h('span', { className: 'dshCM_agentName', title: a.latestMessage || a.taskName }, a.taskName || a.agentId),
              h('span', { className: 'dshCM_badge' }, S.stateLabel(a.state)),
            ))),
          ) : null,
          st ? h('details', { className: 'dshCM_details' },
            h('summary', null, '查看服务日志'),
            h('p', { className: 'dshCM_hint' }, 'MCP 服务'),
            h('pre', { className: 'dshCM_logs' }, (st.logs?.server || []).join('\n') || '暂无日志'),
            h('p', { className: 'dshCM_hint' }, '宿主机执行器'),
            h('pre', { className: 'dshCM_logs' }, (st.logs?.runner || []).join('\n') || '暂无日志'),
          ) : null,
        ),

        h('section', { className: 'dshCM_section', 'aria-label': '服务与模型' },
          sectionHead('服务与模型', '配置本地监听、全局子代理开关和新建子代理使用的模型。',
            h(Button, { size: 'sm', onClick: saveScalars, disabled: busy !== '' }, busy === 'save' ? '保存中…' : '保存配置'),
          ),
          h('div', { className: 'dshCM_grid' },
            h('label', { className: 'dshCM_hint' }, '启用插件', h('select', { className: 'dshCM_input', value: draft.enabled ? 'on' : 'off', onChange: e => setDraft({ ...draft, enabled: e.target.value === 'on' }) }, h('option', { value: 'on' }, '启用'), h('option', { value: 'off' }, '禁用'))),
            h('label', { className: 'dshCM_hint' }, '自动启动', h('select', { className: 'dshCM_input', value: draft.autoStart ? 'on' : 'off', onChange: e => setDraft({ ...draft, autoStart: e.target.value === 'on' }) }, h('option', { value: 'on' }, '是'), h('option', { value: 'off' }, '否'))),
            h('label', { className: 'dshCM_hint' }, '子代理功能（全局开关）', h('select', { className: 'dshCM_input', value: draft.subagentEnabled ? 'on' : 'off', onChange: e => setDraft({ ...draft, subagentEnabled: e.target.value === 'on' }) }, h('option', { value: 'on' }, '启用'), h('option', { value: 'off' }, '禁用'))),
            h('label', { className: 'dshCM_hint' }, '监听地址', h('input', { className: 'dshCM_input', value: draft.host, onChange: e => setDraft({ ...draft, host: e.target.value }), placeholder: '127.0.0.1' })),
            h('label', { className: 'dshCM_hint' }, '端口', h('input', { className: 'dshCM_input', value: draft.port, inputMode: 'numeric', onChange: e => setDraft({ ...draft, port: e.target.value }), placeholder: '8932' })),
            h('label', { className: 'dshCM_hint' }, 'Python 路径（可选）', h('input', { className: 'dshCM_input', value: draft.pythonPath, onChange: e => setDraft({ ...draft, pythonPath: e.target.value }), placeholder: '留空自动探测' })),
            h('label', { className: 'dshCM_hint' }, '状态目录（可选）', h('input', { className: 'dshCM_input', value: draft.stateDir, onChange: e => setDraft({ ...draft, stateDir: e.target.value }), placeholder: '~/.dsh/code-mcp' })),
            h('label', { className: 'dshCM_hint' }, '扩展命令配置（可选）', h('input', { className: 'dshCM_input', value: draft.commandConfigPath, onChange: e => setDraft({ ...draft, commandConfigPath: e.target.value }), placeholder: '<状态目录>/commands.json' })),
          ),
          h('p', { className: 'dshCM_hint' }, '全局禁用子代理后，所有密钥调用子代理相关工具都会直接返回「已全局禁用子代理功能」错误；已在运行的子代理不强制中断，文件工具、get_current_session_info 与直接向用户反馈的 tool_call_feedback 仍可用。'),
          h('details', { className: 'dshCM_details' },
            h('summary', null, '子代理模型与推理强度'),
            h('div', { className: 'dshCM_grid' },
              h('label', { className: 'dshCM_hint' }, 'DSH 子代理供应商', h('select', {
                className: 'dshCM_input', value: providerValue,
                onChange: e => {
                  const nextProvider = e.target.value
                  setModelOptions([]); setModelError(''); setEffortOptions([]); setEffortDefault(null); setEffortError('')
                  setDraft(prev => ({ ...prev, subagentProvider: nextProvider, subagentModel: '', subagentReasoningEffort: '' }))
                },
              },
                h('option', { value: '' }, '跟随 DSH 默认' + (providerCatalog.default ? ` (${providerCatalog.default.provider}/${providerCatalog.default.model})` : '')),
                providerList.map(p => h('option', { key: p.id, value: p.id }, (p.name || p.id) + ' (' + p.id + ')' + (p.default ? ' · 当前默认' : ''))),
                providerValue !== '' && !providerList.some(p => p.id === providerValue)
                  ? h('option', { key: 'current-provider', value: providerValue }, providerValue + '（当前配置）')
                  : null,
              )),
              h('label', { className: 'dshCM_hint' }, 'DSH 子代理模型', h('select', {
                className: 'dshCM_input', value: modelValue,
                disabled: providerValue === '' || modelLoading,
                onChange: e => setDraft(prev => ({ ...prev, subagentModel: e.target.value, subagentReasoningEffort: '' })),
              },
                providerValue === ''
                  ? h('option', { value: '' }, '跟随 DSH 默认')
                  : h('option', { value: '' }, modelLoading ? '加载模型中…' : (modelError ? '模型列表加载失败' : '请选择模型')),
                modelOptions.map(m => h('option', { key: m.id, value: m.id },
                  (m.name && m.name !== m.id ? `${m.name} (${m.id})` : m.id) + (m.default ? ' · 当前默认' : ''))),
                modelValue !== '' && !modelOptions.some(m => m.id === modelValue)
                  ? h('option', { key: 'current-model', value: modelValue }, modelValue + '（当前配置）')
                  : null,
              )),
              h('label', { className: 'dshCM_hint' }, 'DSH 推理强度', h('select', {
                className: 'dshCM_input', value: effortValue,
                disabled: providerValue === '' || modelValue === '' || effortLoading || effortOptions.length === 0,
                onChange: e => setDraft(prev => ({ ...prev, subagentReasoningEffort: e.target.value })),
              },
                h('option', { value: '' }, effortLoading ? '加载中…'
                  : effortError ? '推理强度加载失败'
                    : providerValue === '' || modelValue === '' ? '先选择供应商和模型'
                      : effortOptions.length === 0 ? '该模型无推理强度选项'
                        : '跟随模型默认' + (effortDefault ? ` (${effortDefault})` : '')),
                effortOptions.map(item => h('option', { key: item.id, value: item.id }, item.name && item.name !== item.id ? `${item.name} (${item.id})` : item.id)),
                effortValue !== '' && !effortOptions.some(item => item.id === effortValue)
                  ? h('option', { key: 'current-effort', value: effortValue }, effortValue + '（当前配置）')
                  : null,
              )),
            ),
            h('p', { className: 'dshCM_hint' }, providerCatalog.error ? '模型目录：' + providerCatalog.error
              : modelError ? '模型列表：' + modelError : effortError ? '推理强度：' + effortError : '只影响新建子代理，留空跟随 DSH 默认。'),
          ),
          h('p', { className: 'dshCM_hint' }, '任一「保存配置」按钮都会同时保存服务、模型和远程设置，并重启当前桥，不影响旧桥。'),
        ),

        h('section', { className: 'dshCM_section', 'aria-label': '访问密钥' },
          sectionHead('访问密钥', '每个密钥至少绑定一个存在的文件夹才能使用。',
            h('span', { className: 'dshCM_badge' }, keys.length + ' 个'),
            h(Button, { size: 'sm', onClick: () => setModal({ mode: 'new' }) }, '新增密钥'),
          ),
          keys.length === 0 ? h('p', { className: 'dshCM_empty' }, '还没有访问密钥。新增密钥并绑定目录后，外部 MCP 客户端即可连接。') : null,
          keys.map((k, index) => h('div', { className: 'dshCM_key', key: k.id || index },
            h('div', { className: 'dshCM_keyHead' },
              h('span', { className: 'dshCM_keyName' }, k.name || ('Key ' + (index + 1))),
              h('span', { className: 'dshCM_badge' }, k.hint ? ('密钥 …' + k.hint) : '密钥已配置'),
              Array.isArray(k.paths) && k.paths.length > 0 ? null : h('span', { className: 'dshCM_badge dshCM_err' }, '未绑定文件夹 · 不可用'),
              Array.isArray(k.paths) && k.paths.length > 0 ? h('span', { className: 'dshCM_badge' }, k.allowWorktrees === false ? '仅列出的目录' : '含同级 worktree') : null,
              k.schedulerSessionId ? h('span', { className: 'dshCM_badge' }, '用户反馈会话已配置') : null,
              h(Button, {
                size: 'sm', variant: 'ghost', title: '复制密钥', 'aria-label': '复制密钥',
                onClick: () => { void copyKeySecret(k, index) },
              }, P.IconCopyOutlineRegular ? h(P.IconCopyOutlineRegular, { size: 14 }) : '复制'),
              h(Button, { size: 'sm', variant: 'ghost', onClick: () => setModal({ mode: 'edit', index, initial: k }) }, '编辑'),
              h(Button, { size: 'sm', variant: 'ghost', onClick: () => deleteKey(index) }, '删除'),
            ),
            h('ul', { className: 'dshCM_paths' }, (Array.isArray(k.paths) ? k.paths : []).map((p, i) => h('li', { className: 'dshCM_path', key: i }, p))),
            h('p', { className: 'dshCM_hint' }, k.schedulerSessionId ? '直接向用户反馈的 DSH 调度主代理会话：' + k.schedulerSessionId : '未配置直接向用户反馈的接收会话：调用 tool_call_feedback 会返回「没有主代理在接收」'),
          )),
        ),

        h('section', { className: 'dshCM_section', 'aria-label': '远程测试服务' },
          sectionHead('远程测试服务', '将域名映射到本机本地端口供远程浏览器访问。修改本地端口后点保存立即生效，无需重启代理。',
            h(Button, { size: 'sm', variant: 'ghost', onClick: () => setDraft({ ...draft, remoteTests: [...(draft.remoteTests || []), { name: '', hostname: '', localPort: '5174', apiPort: '10961' }] }) }, '新增测试服务'),
            h(Button, { size: 'sm', onClick: saveRemoteTests, disabled: busy !== '' }, '保存测试服务'),
          ),
          (draft.remoteTests || []).length === 0 ? h('p', { className: 'dshCM_hint' }, '尚未配置远程测试服务。配置公网域名、本地端口（页面服务）与接口端口（/api 后端）后保存即可使用。') : null,
          (draft.remoteTests || []).map((r, idx) => h('div', { className: 'dshCM_grid', key: idx },
            h('label', { className: 'dshCM_hint' }, '名称', h('input', { className: 'dshCM_input', value: r.name, placeholder: 'service', onChange: e => { const next = draft.remoteTests.slice(); next[idx] = { ...r, name: e.target.value }; setDraft({ ...draft, remoteTests: next }) } })),
            h('label', { className: 'dshCM_hint' }, '公网域名', h('input', { className: 'dshCM_input', value: r.hostname, placeholder: 'test.example.com', onChange: e => { const next = draft.remoteTests.slice(); next[idx] = { ...r, hostname: e.target.value }; setDraft({ ...draft, remoteTests: next }) } })),
            h('label', { className: 'dshCM_hint' }, '本地端口', h('input', { className: 'dshCM_input', inputMode: 'numeric', value: r.localPort, placeholder: '5182', onChange: e => { const next = draft.remoteTests.slice(); next[idx] = { ...r, localPort: e.target.value }; setDraft({ ...draft, remoteTests: next }) } })),
            h('label', { className: 'dshCM_hint' }, '接口端口（/api）', h('input', { className: 'dshCM_input', inputMode: 'numeric', value: r.apiPort, placeholder: '10961', onChange: e => { const next = draft.remoteTests.slice(); next[idx] = { ...r, apiPort: e.target.value }; setDraft({ ...draft, remoteTests: next }) } })),
            h('div', { className: 'dshCM_actions' },
              h(Button, { size: 'sm', variant: 'ghost', onClick: () => setDraft({ ...draft, remoteTests: draft.remoteTests.filter((_, i) => i !== idx) }) }, '移除该项'),
            ),
          )),
        ),

        h('section', { className: 'dshCM_section', 'aria-label': '远程访问' },
          sectionHead('远程访问', '按需开放局域网、Docker 容器或 Cloudflare 隧道。',
            badge(remoteBadge),
            h(Button, { size: 'sm', onClick: saveScalars, disabled: busy !== '' }, busy === 'save' ? '保存中…' : '保存配置'),
          ),
          h('div', { className: 'dshCM_grid' },
            h('label', { className: 'dshCM_hint' }, '开放局域网/容器入口', h('select', { className: 'dshCM_input', value: draft.remoteLanEnabled ? 'on' : 'off', onChange: e => setDraft({ ...draft, remoteLanEnabled: e.target.value === 'on' }) }, h('option', { value: 'on' }, '开启'), h('option', { value: 'off' }, '关闭'))),
            h('label', { className: 'dshCM_hint' }, '统一入口端口', h('input', { className: 'dshCM_input', value: draft.remotePort, inputMode: 'numeric', onChange: e => setDraft({ ...draft, remotePort: e.target.value }), placeholder: '8942' })),
            h('label', { className: 'dshCM_hint' }, '插件内 Cloudflare 隧道', h('select', { className: 'dshCM_input', value: draft.remoteTunnelMode, onChange: e => setDraft({ ...draft, remoteTunnelMode: e.target.value }) }, h('option', { value: 'off' }, '关闭'), h('option', { value: 'quick' }, 'Cloudflare 临时隧道'), h('option', { value: 'token' }, 'Cloudflare 固定隧道 Token'))),
            h('label', { className: 'dshCM_hint' }, '插件内隧道 Token（固定域名）', h('input', { className: 'dshCM_input', type: 'password', autoComplete: 'off', value: draft.remoteTunnelToken, onChange: e => setDraft({ ...draft, remoteTunnelToken: e.target.value }), placeholder: remote?.tunnel?.tokenConfigured ? '已配置，留空保持不变' : '固定隧道模式需要 Tunnel Token' })),
            h('label', { className: 'dshCM_hint' }, 'cloudflared.exe 路径（Windows 方式，可选）', h('input', { className: 'dshCM_input', value: draft.cloudflaredPath, onChange: e => setDraft({ ...draft, cloudflaredPath: e.target.value }), placeholder: '留空自动探测 PATH；插件不自动下载' })),
          ),
          h('details', { className: 'dshCM_details' },
            h('summary', null, '连接方式与安装指引'),
            h('ul', { className: 'dshCM_options' },
              h('li', null, h('strong', null, 'Docker 容器：'), '开启局域网入口，关闭插件内隧道。由 Docker 容器连接统一入口。'),
              h('li', null, h('strong', null, 'Windows 安装包：'), '选择临时或固定隧道，可只监听本机；插件不会自动下载 cloudflared。'),
              h('li', null, h('strong', null, '仅局域网：'), '开启局域网入口，保持插件内隧道关闭。'),
              h('li', null, '统一入口只转发 /healthz、/mcp、/shots/*.png 和 OAuth 授权；MCP 和截图请求需要认证，内部页面不对外。'),
            ),
            h('div', { className: 'dshCM_row' },
              h(Button, { size: 'sm', variant: 'ghost', onClick: () => { void copyCloudflaredPrompt('Windows 安装包', cloudflaredWindowsPrompt) } }, '复制 Windows 提示词'),
              h(Button, { size: 'sm', variant: 'ghost', onClick: () => { void copyCloudflaredPrompt('Docker 容器', cloudflaredDockerPrompt) } }, '复制 Docker 提示词'),
            ),
            h('details', { className: 'dshCM_details' },
              h('summary', null, '查看 Windows 安装包提示词'),
              h('pre', { className: 'dshCM_logs' }, cloudflaredWindowsPrompt),
            ),
            h('details', { className: 'dshCM_details' },
              h('summary', null, '查看 Docker 容器提示词'),
              h('pre', { className: 'dshCM_logs' }, cloudflaredDockerPrompt),
            ),
          ),
          h('div', { className: 'dshCM_actions' },
            h(Button, { size: 'sm', variant: 'ghost', onClick: clearRemoteToken }, '清除隧道 Token'),
          ),
          remote?.error ? h('div', { className: 'dshCM_banner dshCM_err' }, remote.error) : null,
          remote?.warnings?.length ? h('div', { className: 'dshCM_banner dshCM_warn' }, remote.warnings.join('；')) : null,
          remote ? h('div', { className: 'dshCM_row' },
            h('span', { className: 'dshCM_badge' }, '统一入口 ' + (remote.proxyRunning ? (remote.bindHost + ':' + remote.proxyPort) : '未运行')),
            h('span', { className: 'dshCM_badge' }, 'MCP 服务 127.0.0.1:' + remote.upstreamPort),
            h('span', { className: 'dshCM_badge' }, '插件内隧道 ' + (remote.tunnel?.mode === 'off' ? '关闭' : (remote.tunnel?.state || 'idle'))),
          ) : null,
          remote && remote.proxyRunning ? h('p', { className: 'dshCM_hint' },
            '当前：统一入口监听 ' + remote.bindHost + ':' + remote.proxyPort
            + (remote.bindHost === '0.0.0.0' ? '（局域网和 Docker 容器可访问）' : '（仅本机可访问）')
            + '；插件内 Cloudflare 隧道：' + (remote.tunnel?.mode === 'off' ? '关闭' : (remote.tunnel?.state || 'idle'))
            + (remote.tunnel?.mode === 'off' && remote.bindHost === '0.0.0.0' ? '（如需公网访问，由你的 Docker 容器或其他外部 tunnel 连接统一入口）' : '') + '。') : null,
          remote?.lanUrls?.length ? h('div', { className: 'dshCM_agents' }, remote.lanUrls.map(item => h('div', { className: 'dshCM_agent', key: item.address },
            h('span', { className: 'dshCM_agentName', title: item.endpoint }, item.label + ' · ' + item.endpoint),
            item.recommended ? h('span', { className: 'dshCM_badge dshCM_ok' }, '推荐') : null,
            h(Button, { size: 'sm', variant: 'ghost', onClick: async () => { const ok = await S.copy(item.endpoint); setNote(ok ? '局域网地址已复制' : '复制失败') } }, '复制'),
          ))) : null,
          publicEndpoint ? h('div', { className: 'dshCM_code' }, publicEndpoint) : null,
          publicEndpoint ? h('div', { className: 'dshCM_row' },
            h(Button, { size: 'sm', variant: 'ghost', onClick: async () => { const ok = await S.copy(publicEndpoint); setNote(ok ? '公网地址已复制' : '复制失败') } }, '复制公网地址'),
          ) : null,
          remote?.tunnel?.error ? h('div', { className: 'dshCM_banner dshCM_err' }, remote.tunnel.error) : null,
          remote?.tunnel?.logs?.length ? h('details', { className: 'dshCM_details' },
            h('summary', null, 'cloudflared 日志'),
            h('pre', { className: 'dshCM_logs' }, remote.tunnel.logs.join('\n')),
          ) : null,
          h('p', { className: 'dshCM_hint' }, '远程访问需要至少一个已绑定存在文件夹的访问密钥；固定隧道请在 Cloudflare 把公网域名指向统一入口。'),
        ),
        h('div', { className: 'dshCM_feedback', role: 'status' }, note),
        modal ? h(KeyModal, {
          open: true, mode: modal.mode, initial: modal.mode === 'edit' ? modal.initial : null,
          onClose: () => setModal(null), onSave: saveKey,
        }) : null,
      )
    }

    function apply(ctx) {
      const scope = ctx.configForms.get('code-mcp')
      ctx.effect(() => ctx.slots.inject('plugins.item', () => ctx.slots.register({
        name: 'plugins.item', id: 'code-mcp', order: 55, label: () => 'Code MCP',
        inject: () => ({ scope }),
      }, CodeMcpCard)), 'dsh-code-mcp-client: plugins.item')
      ctx.effect(() => ctx.slots.inject('sidebar.session.row.trailing', () => ctx.slots.register({
        name: 'sidebar.session.row.trailing', id: 'code-mcp-mark', order: 20,
        inject: () => ({ hooks: { sessions: ctx.sessions.list } }),
      }, RowMark)), 'dsh-code-mcp-client: session row mark')
    }

    exports.apply = apply
    exports.inject = ['slots', 'configForms', 'sessions']
    exports.name = 'code-mcp-client'
    return module.exports
  },
})

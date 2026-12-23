import { useEffect, useState } from 'react'
import * as api from '@/lib/api'
import { Hint } from '@/components/ui/hint'
import { CopyButton } from '@/components/ui/copy-button'
import { Section, inputCls, type ToastFn } from './primitives'

function mcpSnippet(mcp: api.McpInfo, client: string, origin: string): string {
  const [py, srv] = mcp.stdio_command
  const env = { BENCHMAX_URL: origin }
  if (!py || !srv) {
    // Packaged build: there is no runnable stdio command, only the mounted
    // HTTP endpoint.
    const url = origin + mcp.endpoint
    if (client === 'opencode') {
      return JSON.stringify({ mcp: { benchmax: { type: 'remote', url, enabled: true } } }, null, 2)
    }
    if (client === 'vscode') {
      return JSON.stringify({ servers: { benchmax: { type: 'http', url } } }, null, 2)
    }
    return JSON.stringify({ mcpServers: { benchmax: { url } } }, null, 2)
  }
  if (client === 'opencode') {
    return JSON.stringify({ mcp: { benchmax: { type: 'local', command: [py, srv], environment: env, enabled: true } } }, null, 2)
  }
  if (client === 'vscode') {
    return JSON.stringify({ servers: { benchmax: { type: 'stdio', command: py, args: [srv], env } } }, null, 2)
  }
  return JSON.stringify({ mcpServers: { benchmax: { command: py, args: [srv], env } } }, null, 2)
}

export function McpSection({ toast }: { toast: ToastFn }) {
  const [mcp, setMcp] = useState<api.McpInfo | null>(null)
  const [mcpClient, setMcpClient] = useState('claude')
  const [mcpInstalled, setMcpInstalled] = useState<string | null>(null)

  useEffect(() => {
    api.getMcpInfo().then(setMcp).catch(() => setMcp(null))
  }, [])

  return (
    <Section id="mcp" title="AI access (MCP)" desc="Let AI apps (Claude, Cursor, VS Code, OpenCode) drive BenchMax for you. One click connects them all." wide>
      <div>
        <span className="text-xs font-medium">Status</span>
        <span className="block text-[11px] text-muted-foreground mt-0.5">
          {mcp === null ? 'Checking…' : mcp.mounted
            ? `Live — ${mcp.tools.length} tools (${mcp.tools.join(', ')}).`
            : 'Not mounted — the server started without the MCP package; reinstall requirements.'}
        </span>
      </div>
      <div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={async () => {
              try {
                const r = await api.installMcp({ clients: ['all'], url: window.location.origin })
                const names = Object.keys(r.configs).join(', ')
                setMcpInstalled(`Connected ${names}. Restart your AI app to pick it up.`)
                toast({ title: 'MCP installed', description: `Wrote configs for ${names}.`, variant: 'success' })
              } catch (e: unknown) {
                const msg = e instanceof Error ? e.message : String(e)
                toast({ title: 'Install failed', description: msg.includes('403') ? 'Click this from the server machine itself, not over the network.' : msg, variant: 'error' })
              }
            }}
            className="px-4 py-2 rounded-lg bg-primary text-white text-sm font-medium hover:bg-[var(--primary-dark)]"
          >
            Connect all my apps
          </button>
          <Hint text={<>Writes BenchMax into the settings of Claude Desktop, OpenCode, Cursor, and VS Code on this machine. Same as running <code className="font-mono">{mcp?.install_command ?? 'py cli.py install-mcp --client all'}</code>. Only works from the server machine itself.</>} />
          {mcpInstalled && <span className="text-[11px] text-muted-foreground">{mcpInstalled}</span>}
        </div>
      </div>
      {mcp !== null && (
        <details>
          <summary className="text-xs font-medium cursor-pointer hover:text-foreground">Manual setup (paste the config yourself)</summary>
          <div className="mt-3 space-y-4">
            <div className="grid sm:grid-cols-2 gap-4">
              <div>
                <span className="text-xs font-medium">Remote endpoint<Hint text="Streamable HTTP. LAN clients must send your Bearer token." /></span>
                <div className="mt-1.5 flex items-center gap-1">
                  <input readOnly value={`${window.location.origin}${mcp.endpoint}`} className={`${inputCls} font-mono`} aria-label="MCP endpoint URL" />
                  <CopyButton value={`${window.location.origin}${mcp.endpoint}`} />
                </div>
              </div>
              {mcp.stdio_command.length > 0 && (
                <div>
                  <span className="text-xs font-medium">Local command (stdio)<Hint text="What the app launches on the server machine." /></span>
                  <div className="mt-1.5 flex items-center gap-1">
                    <input readOnly value={mcp.stdio_command.join(' ')} className={`${inputCls} font-mono`} aria-label="MCP stdio command" />
                    <CopyButton value={mcp.stdio_command.join(' ')} />
                  </div>
                </div>
              )}
            </div>
            <div>
              <span className="text-xs font-medium">App config<Hint text="Pick your app, copy into its MCP settings file." /></span>
              <div className="mt-1.5 flex flex-wrap items-center gap-2">
                <select
                  value={mcpClient} onChange={e => setMcpClient(e.target.value)}
                  className={`${inputCls} max-w-[220px]`} aria-label="MCP client app"
                >
                  <option value="claude">Claude Desktop</option>
                  <option value="opencode">OpenCode</option>
                  <option value="cursor">Cursor</option>
                  <option value="vscode">VS Code</option>
                </select>
                <CopyButton value={mcpSnippet(mcp, mcpClient, window.location.origin)} />
              </div>
              <pre className="mt-1.5 max-h-44 overflow-auto rounded-lg border border-border bg-muted/40 p-3 text-[11px] font-mono whitespace-pre-wrap">{mcpSnippet(mcp, mcpClient, window.location.origin)}</pre>
            </div>
          </div>
        </details>
      )}
    </Section>
  )
}

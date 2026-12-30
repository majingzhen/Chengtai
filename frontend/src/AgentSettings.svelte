<script lang="ts">
  import { onMount } from 'svelte'
  import { agentLabels, ApiError, listAgents, saveAgent, testAgent, type AgentInfo, type AgentName, type AgentProbe } from './api'
  import { asError, toast } from './display'
  import Failure from './failure.svelte'

  let { busy = $bindable(), dirty = $bindable() }: { busy: boolean; dirty: boolean } = $props()

  const hints: Record<AgentName, string> = {
    codex: '安装 Codex 桌面版或命令行版。',
    workbuddy: '使用已登录的 CodeBuddy CLI。WorkBuddy 内置脚本还需要 Node.js。',
    claude: '安装 Claude Code 命令行，并在终端运行 claude 完成登录。',
    opencode: '安装 OpenCode 命令行，并为 opencode run 配置可用的默认模型。',
  }
  let agents = $state<AgentInfo[]>([])
  let selected = $state<AgentName>('codex')
  const agent = $derived(agents.find((entry) => entry.name === selected))
  let enabled = $state(false)
  let confirmed = $state(false)
  let path = $state('')
  let editingPath = $state(false)
  let probes = $state<Partial<Record<AgentName, AgentProbe>>>({})
  let error = $state<Error | null>(null)
  let notice = $state('')
  let action = $state<'load' | 'save' | 'test'>('load')
  const notify = toast()
  const pathChanged = $derived(path.trim() !== (agent?.path ?? ''))
  const changed = $derived(!!agent && (enabled !== agent.enabled || pathChanged))
  const probe = $derived(pathChanged ? undefined : probes[selected])
  const probeFailure = $derived(probe?.failure ? new ApiError(probe.failure) : null)
  $effect(() => { dirty = changed })
  onMount(() => { void load() })

  function select(state: AgentInfo) {
    if (changed && !window.confirm('放弃未保存的 Agent 设置？')) return
    sync(state)
  }

  function sync(state: AgentInfo) {
    selected = state.name
    enabled = state.enabled
    confirmed = state.acknowledged
    path = state.path ?? ''
    editingPath = !state.path
    error = null
    notice = ''
  }

  async function load() {
    if (busy) return
    action = 'load'
    busy = true
    error = null
    try {
      const list = await listAgents()
      for (const entry of list) {
        if (entry.path !== agents.find((previous) => previous.name === entry.name)?.path) delete probes[entry.name]
      }
      agents = list
      sync(list.find((entry) => entry.name === selected) ?? list[0])
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  async function save() {
    if (!agent || busy || !changed || !path.trim() || (enabled && !confirmed)) return
    action = 'save'
    busy = true
    error = null
    notice = ''
    try {
      const saved = await saveAgent(selected, {
        path: path.trim(), enabled, acknowledge_risk: confirmed, version: agent.version,
      })
      if (pathChanged) delete probes[selected]
      agents = agents.map((entry) => entry.name === saved.name ? saved : entry)
      sync(saved)
      notify('本地 Agent 设置已保存', (text) => notice = text)
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  async function test() {
    if (!agent?.path || busy || pathChanged) return
    action = 'test'
    busy = true
    error = null
    notice = ''
    delete probes[selected]
    try {
      probes[selected] = await testAgent(selected)
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  async function copyPath() {
    if (!agent?.path) return
    try {
      await navigator.clipboard.writeText(agent.path)
      notify('已复制路径', (text) => notice = text)
    } catch {
      editingPath = true
      notice = '请手动选择路径复制。'
    }
  }

  function repair(code: string) {
    if (code === 'edit_input') editingPath = true
    else if (code === 'retry' && action === 'test') void test()
    else if (code === 'retry' && action === 'save') void save()
    else void load()
  }

  export function refresh() {
    if (!dirty) return load()
  }
</script>

<div class="sheet pair agent-settings">
  <section class="group stack" aria-label="本地 Agent 列表">
    <h3 class="section-title">执行工具
      <button type="button" class="text-button" disabled={busy || changed} onclick={() => void load()}>重新识别</button>
    </h3>
    <div class="endpoints stack">
      {#each agents as entry (entry.name)}
        {@const lastTest = probes[entry.name]}
        <button class="endpoint" aria-pressed={entry.name === selected} disabled={busy} onclick={() => select(entry)}>
          <span>
            {agentLabels[entry.name]}
            {#if lastTest}
              <span class="probe-result state-label {lastTest.available ? 'ok' : 'bad'}">
                {lastTest.available ? '上次测试通过' : '上次测试失败'}
              </span>
            {/if}
          </span>
          <span class="status muted"><i class="dot {entry.enabled ? 'ok' : entry.path ? 'active' : 'idle'}"></i>
            {entry.enabled ? '已启用' : entry.path ? '已识别' : '未找到'}
          </span>
        </button>
      {/each}
    </div>
    {#if !agent && error}<Failure {error} {busy} onfix={repair} />{/if}
  </section>
  {#if agent}
    <section class="group stack" aria-label="本地 Agent">
      <h3 class="section-title">{agentLabels[selected]}
        {#if agent.path}
          <button type="button" class="text-button" disabled={busy} onclick={() => {
            editingPath = !editingPath
            path = agent?.path ?? ''
            error = null
          }}>{editingPath ? '取消更改路径' : '更改路径'}</button>
        {/if}
      </h3>
      {#if editingPath}
        <label>命令行程序路径
          <input placeholder="输入本机完整路径" spellcheck="false" bind:value={path} disabled={busy} />
        </label>
      {:else if agent.path}
        <div class="path-row">
          <code class="path-code" title={agent.path}>{agent.path}</code>
          <button type="button" class="text-button" disabled={busy} onclick={() => void copyPath()}>复制路径</button>
        </div>
      {/if}
      {#if editingPath || selected === 'workbuddy' || probeFailure}
        <p class="muted">{hints[selected]}</p>
      {/if}
      <div class="row">
        <button type="button" class="secondary" disabled={busy || !agent.path || pathChanged} onclick={() => void test()}>
          {busy && action === 'test' ? '正在测试' : '测试连接'}
        </button>
        <span class="muted" role="status">
          {#if probe?.available}连接成功 · {probe.version}
          {:else if probeFailure}连接失败{probe?.version ? ' · ' + probe.version : ''}
          {:else if pathChanged}保存路径后可测试
          {:else if !agent.path}安装后请重新识别
          {:else}将发起一次简短请求{/if}
        </span>
      </div>
      {#if probeFailure}<Failure error={probeFailure} {busy} onfix={() => void test()} />{/if}
      <div class="stack risk" class:acknowledged={agent.acknowledged}>
        <p>{agent.acknowledged ? '已确认的权限' : '启用 ' + agentLabels[selected] + ' 前请确认'}</p>
        <ul>
          <li>它能读取本机文件、联网和运行命令。</li>
          <li>委托内容会发往其配置的模型服务。</li>
          <li>澄台会拦截涉密事项。</li>
        </ul>
        {#if !agent.acknowledged}
          <label class="switch">
            <input type="checkbox" bind:checked={confirmed} disabled={busy} />
            我已了解
          </label>
        {/if}
      </div>
      <label class="switch setting-switch">
        <span>启用 {agentLabels[selected]}</span>
        <input type="checkbox" role="switch" aria-label="启用本地 Agent" bind:checked={enabled}
          disabled={busy || !confirmed || !path.trim()} />
      </label>
      {#if error}<Failure {error} {busy} onfix={repair} />{/if}
      <div class="actions">
        <button type="button" class="primary" disabled={busy || !changed || !path.trim() || (enabled && !confirmed)}
          aria-busy={busy && action === 'save'} onclick={() => void save()}>
          <span>保存 Agent 设置</span>
        </button>
      </div>
    </section>
  {/if}
</div>
{#if notice}<div class="toast" role="status">{notice}</div>{/if}

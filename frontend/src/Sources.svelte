<script lang="ts">
  import { onMount, tick } from 'svelte'
  import Inbox from '@lucide/svelte/icons/inbox'
  import GitPullRequest from '@lucide/svelte/icons/git-pull-request'
  import Terminal from '@lucide/svelte/icons/square-terminal'
  import PencilLine from '@lucide/svelte/icons/pencil-line'
  import Plug from '@lucide/svelte/icons/plug'
  import { getSources, listProjects, probeSource, saveSource, editSource, type Plugin, type Source, type SourceConfig,
    type ServerAlternative, type SourceField } from './api'
  import { asError, shortTime } from './display'
  import { icons } from './icons'
  import Failure from './failure.svelte'

  let { busy = $bindable(), dirty = $bindable() }: { busy: boolean, dirty: boolean } = $props()
  const states = { running: '运行中', stopped: '已停用', error: '失败' }
  const tones = { running: 'ok', stopped: 'idle', error: 'bad' }
  let plugins = $state<Plugin[]>([])
  let sources = $state<Source[]>([])
  const available = $derived(plugins.filter((plugin) => !plugin.builtin))
  const defaultPlugin = $derived(available.find((plugin) => plugin.default_source) ?? available[0])
  let sheet: HTMLDivElement
  let config = $state<SourceConfig>({})
  let registered = $state<string[]>([])
  const repositories = $derived(String(config.repos ?? '').split(/[,\r\n]/).map((value) => value.trim().toLowerCase()).filter(Boolean))
  let spec = $state<Plugin>()
  let alternative = $state<ServerAlternative>()
  let active = $state<Source>()
  let account = $state('')
  let secret = $state('')
  let replace = $state(false)
  let tested = $state(false)
  let error = $state<Error | null>(null)
  let notice = $state('')
  let created = $state<{ account: string; secret: string }>()

  onMount(() => {
    void refresh()
    const timer = setInterval(() => { if (!spec && !busy) void refresh() }, 30000)
    return () => clearInterval(timer)
  })

  async function load() {
    const data = await getSources()
    plugins = data.plugins
    sources = data.sources
  }

  export async function refresh() {
    if (busy) return
    try {
      await load()
      error = null
    } catch (cause) { error = asError(cause) }
  }

  function edit(plugin?: Plugin, row?: Source, changeKey = false) {
    registered = []
    spec = plugin
    alternative = undefined
    active = row
    error = null
    notice = ''
    created = undefined
    dirty = false
    replace = changeKey
    tested = false
    secret = ''
    account = row?.account_id ?? ''
    config = row ? {...row.config} : {}
    if (plugin?.repo_host) void suggestRepositories(plugin.repo_host, row)
    if (!row && plugin) {
      for (const field of plugin.fields) {
        if (field.initial !== undefined) config[field.name] = field.initial
      }
    }
  }

  async function configure(plugin: Plugin, row?: Source, changeKey = false) {
    if (spec === plugin && !row) return
    if (dirty && !window.confirm('放弃未保存的来源配置？')) return
    edit(plugin, row, changeKey)
    await tick()
    sheet.querySelector<HTMLInputElement>(changeKey ? 'input[type=password]' : 'input:enabled, textarea:enabled')?.focus({ preventScroll: true })
    sheet.closest('.detail')?.scrollTo({ top: 0 })
  }

  async function suggestRepositories(host: string, row?: Source) {
    const form = config
    try {
      const { projects } = await listProjects()
      if (form !== config) return
      const remotes = projects.filter((project) => project.enabled).flatMap((project) => project.remotes)
      registered = [...new Set(remotes.filter(({ remote }) => remote.startsWith(host + '/'))
        .map(({ remote }) => remote.slice(host.length + 1)))]
      if (!row && !config.repos && registered.length) config.repos = registered.join('\n')
    } catch (cause) {
      if (form === config) error = asError(cause)
    }
  }

  function toggleRepository(repo: string, checked: boolean) {
    config.repos = (checked ? [...repositories, repo] : repositories.filter((value) => value !== repo)).join('\n')
    changed()
  }

  function changed() {
    dirty = true
    tested = false
    notice = ''
    error = null
  }

  function selectServer(option?: ServerAlternative) {
    if (alternative === option) return
    alternative = option
    tested = false
    notice = ''
    error = null
  }

  async function run(action: 'test' | 'save' | 'toggle', row = active) {
    if (busy || alternative) return
    busy = true
    error = null
    notice = ''
    try {
      const credential = secret ? {secret} : {}
      if (spec?.repo_host && config.scope !== 'label') delete config.label
      if (action === 'toggle' && row) {
        await editSource(row, {enabled: !row.enabled})
      } else if (action === 'test') {
        if (row && !dirty) await probeSource({id: row.id})
        else if (spec) await probeSource({plugin: spec.id, config, ...credential})
        tested = true
        notice = '连接成功'
        return
      } else if (row) {
        await editSource(row, {config, ...credential})
      } else if (spec && (tested || spec.generated_secret)) {
        const account_id = spec.account_field ? String(config[spec.account_field]) : account
        const saved = await saveSource({plugin: spec.id, account_id, config, ...credential})
        edit()
        await load()
        if (saved.secret) created = { account: saved.account_id, secret: saved.secret }
        return
      }
      edit()
      await load()
    } catch (cause) {
      error = asError(cause)
    } finally { busy = false }
  }

  async function copySecret() {
    if (!created) return
    try {
      await navigator.clipboard.writeText(created.secret)
      notice = '密钥已复制'
    } catch {
      notice = '无法访问剪贴板，请选中密钥手动复制。'
    }
  }
</script>

{#snippet fieldInput(field: SourceField)}
  <label class:full={field.multiline}>{field.label}
    {#if field.type === 'integer'}
      <input type="number" required={field.required} min={field.min} max={field.max} disabled={busy}
        value={config[field.name]} oninput={(event) => { config[field.name] = event.currentTarget.valueAsNumber; changed() }} />
    {:else if field.type === 'select'}
      <select disabled={busy} value={config[field.name]} required={field.required}
        onchange={(event) => { config[field.name] = event.currentTarget.value; changed() }}>
        {#each field.options ?? [] as option}<option value={option.value}>{option.label}</option>{/each}
      </select>
    {:else if field.multiline}
      <textarea rows="3" spellcheck="false" placeholder={field.placeholder} disabled={busy} required={field.required}
        value={config[field.name] ?? ''} oninput={(event) => { config[field.name] = event.currentTarget.value; changed() }}></textarea>
    {:else}
      <input type="text" placeholder={field.placeholder} required={field.required}
        disabled={busy || (!!active && field.name === spec?.account_field)}
        value={config[field.name]} oninput={(event) => { config[field.name] = event.currentTarget.value; changed() }} />
    {/if}
  </label>
{/snippet}

{#snippet sourceMark(plugin?: Plugin)}
  <span class="source-mark" data-kind={plugin?.builtin ? 'manual' : plugin?.icon} aria-hidden="true">
    {#if plugin?.builtin}<PencilLine />
    {:else if plugin?.icon === 'project'}<GitPullRequest />
    {:else if plugin?.icon === 'inbox'}<Inbox />
    {:else if plugin?.generated_secret}<Terminal />
    {:else}<Plug />{/if}
  </span>
{/snippet}

<div class="sheet sources" bind:this={sheet}>
  {#if created}
    <div class="group stack">
      <h3 class="section-title">推送密钥 · {created.account}
        <button type="button" class="text-button" onclick={() => { created = undefined; notice = '' }}>我已保存</button>
      </h3>
      <blockquote><code>{created.secret}</code></blockquote>
      <div class="row">
        <button type="button" class="text-button" onclick={copySecret}>复制</button>
        <span class="muted">密钥只显示这一次，关闭后无法再查看。</span>
      </div>
    </div>
  {/if}
  {#if spec}
    <form class="group block source-editor" onsubmit={(event) => { event.preventDefault(); void run('save') }}>
      <h3 class="section-title">{active ? '编辑' + spec.name : '添加来源'}
        <button type="button" class="secondary" disabled={busy} onclick={() => edit()}>取消</button>
      </h3>
      {#if !active}
        <div class="source-picker" role="group" aria-label="选择渠道">
          {#each available as plugin (plugin.id)}
            <button type="button" aria-pressed={spec.id === plugin.id} disabled={busy} onclick={() => configure(plugin)}>
              {@render sourceMark(plugin)}{plugin.name}
            </button>
          {/each}
        </div>
      {/if}
      <p class="muted">{spec.description}</p>
      {#if spec.server}
        {@const server = spec.server}
        <div class="stack">
          <span class="muted">服务器类型</span>
          <div class="segments" role="group" aria-label="服务器类型">
            <button type="button" disabled={busy} aria-pressed={!alternative}
              onclick={() => selectServer()}>{server.protocol}</button>
            {#each server.alternatives as option}
              <button type="button" disabled={busy} aria-pressed={alternative === option}
                onclick={() => selectServer(option)}>{option.protocol}</button>
            {/each}
          </div>
          {#if alternative}
            <div class="stack" role="status">
              <h3>{alternative.label}</h3>
              <span class="muted">{server.security} 示例　{alternative.example}</span>
              <p>{alternative.reason}</p>
              <div class="row"><button type="button" class="text-button" onclick={() => selectServer()}>
                切换到 {server.protocol}
              </button></div>
            </div>
          {:else}
            <p class="muted">{server.hint}</p>
          {/if}
        </div>
      {/if}
      {#if !alternative}
        {#if !spec.account_field}
          <label>账号<input required disabled={busy || !!active} bind:value={account} oninput={changed} /></label>
        {/if}
        <div class="source-fields">
          {#each spec.fields.filter(f => !f.advanced) as field}
            {#if field.name !== 'label' || !spec.repo_host || config.scope === 'label'}{@render fieldInput(field)}{/if}
            {#if field.name === 'repos' && registered.length}
              <div class="stack" role="group" aria-label="已登记仓库">
                {#each registered as repo}
                  <label class="switch"><input type="checkbox" checked={repositories.includes(repo)} disabled={busy}
                    onchange={(event) => toggleRepository(repo, event.currentTarget.checked)} />{repo}</label>
                {/each}
              </div>
            {/if}
          {/each}
          {#if spec.requires_secret && !spec.generated_secret}
            {#if !active || replace}
              <label>{spec.secret_label ?? '密钥'}<input type="password" autocomplete="new-password" required
                disabled={busy} bind:value={secret} oninput={changed} /></label>
            {:else}
              <div class="row">{spec.secret_label ?? '密钥'}已配置<button type="button" class="text-button" onclick={() => replace = true}>更换</button></div>
            {/if}
          {/if}
        </div>
        {#if spec.notice}<p class="muted">{spec.notice}</p>{/if}
        {#if spec.fields.some(f => f.advanced)}
          <details><summary>高级</summary>
            <div class="source-fields">
              {#each spec.fields.filter(f => f.advanced) as field}{@render fieldInput(field)}{/each}
            </div>
          </details>
        {/if}
      {/if}
      <div class="actions">
        {#if !spec.generated_secret}
          <button type="button" class="secondary" disabled={busy || !!alternative || (!!active && dirty && spec.requires_secret && !secret)}
            onclick={() => run('test')}>测试连接</button>
        {/if}
        <button class="primary" disabled={busy || !!alternative || (spec.generated_secret ? !account.trim() : (active ? !dirty : !tested))}>{active ? '保存' : '保存并启用'}</button>
      </div>
    </form>
  {:else}
    <section class="group connections" aria-label="已接入来源">
      <h3 class="section-title">已接入
        {#if defaultPlugin}
          <button class="primary" disabled={busy} onclick={() => configure(defaultPlugin)}>{@html icons.create}添加来源</button>
        {/if}
      </h3>
      {#each sources as row (row.id)}
        {@const plugin = plugins.find(p => p.id === row.plugin)}
        <div class="connection">
          {@render sourceMark(plugin)}
          <div class="source-info">
            <div class="row">
              <strong>{row.account_id}</strong>
              <span class="status state-label {tones[row.state]}"><span class="dot {tones[row.state]}"></span>{states[row.state]}</span>
            </div>
            <div class="row muted">
              <span>{plugin?.name ?? row.plugin}</span>
              {#if plugin?.server}
                {@const server = plugin.server}
                <span>{server.protocol} · {row.config[server.host_field]}:{row.config[server.port_field]} · {server.security}</span>
              {/if}
              <span>上次成功 {row.last_ok_at ? shortTime(row.last_ok_at) : '暂无'}</span>
            </div>
            {#if row.failure}<span class="field-error">{row.failure.message}</span>{/if}
            {#if plugin?.generated_secret}
              <span class="muted">服务地址 <code>{location.origin}</code></span>
              <span class="muted">端点编号 <code>{row.id}</code></span>
            {/if}
            {#if plugin && row.has_secret}
              <span class="muted">{plugin.secret_label ?? '密钥'}已配置{plugin.generated_secret ? '（只在创建时显示一次）' : ''}</span>
            {/if}
          </div>
          <div class="row source-actions">
            {#if plugin && !plugin.generated_secret}
              <button class="secondary" disabled={busy} onclick={() => run('test', row)}>测试连接</button>
              <button class="secondary" disabled={busy} onclick={() => configure(plugin, row)}>编辑</button>
              {#if row.has_secret}
                <button class="secondary" aria-label="更换" title={'更换' + (plugin.secret_label ?? '密钥')}
                  disabled={busy} onclick={() => configure(plugin, row, true)}>更换{plugin.secret_label ?? '密钥'}</button>
              {/if}
            {/if}
            <button class="secondary" disabled={busy || (!plugin && !row.enabled)}
              onclick={() => run('toggle', row)}>{row.enabled ? '停用' : '启用'}</button>
          </div>
        </div>
      {/each}
      {#each plugins.filter(p => p.builtin) as plugin}
        <div class="connection">
          {@render sourceMark(plugin)}
          <div class="source-info"><strong>{plugin.name}</strong><span class="muted">{plugin.description}</span></div>
          <span class="muted">内置</span>
        </div>
      {/each}
    </section>
    {#if available.length}
      <section class="block" aria-label="可用渠道">
        <h3 class="section-title">可用渠道</h3>
        <div class="channels">
          {#each available as plugin (plugin.id)}
            <button class="channel-card" aria-label={plugin.name} disabled={busy} onclick={() => configure(plugin)}>
              <span class="row">{@render sourceMark(plugin)}<strong>{plugin.name}</strong></span>
              <span class="muted">{plugin.description}</span>
              <span class="channel-add">{@html icons.create}{plugin.add_label ?? (plugin.generated_secret ? '创建端点' : '添加账号')}</span>
            </button>
          {/each}
        </div>
      </section>
    {/if}
  {/if}
  {#if notice}<p class="banner" role="status">{notice}</p>{/if}
  {#if error}<Failure {error} {busy} onfix={() => spec ? run('test') : refresh()} />{/if}
</div>

<style>
  .connections .section-title { padding-block-end: var(--sp-4); }
  .connection {
    display: grid;
    grid-template-columns: auto minmax(0, 1fr) auto;
    align-items: center;
    gap: var(--sp-4);
    padding-block: var(--sp-5);
    border-top: var(--line-width) solid var(--line);
  }
  .connection:last-child { padding-block-end: 0; }
  .source-info { display: grid; gap: var(--sp-1); }
  .source-info .row { column-gap: var(--sp-3); row-gap: var(--sp-1); }
  .source-mark {
    display: inline-grid;
    place-items: center;
    flex: none;
    width: var(--setting-row);
    height: var(--setting-row);
    border-radius: var(--radius);
    color: var(--accent-ink);
    background: var(--accent-tint);
  }
  .source-mark[data-kind='project'] { color: var(--purple-ink); background: var(--purple-bg); }
  .source-mark[data-kind='link'] { color: var(--status-ok); background: var(--green-bg); }
  .source-mark[data-kind='manual'] { color: var(--text-2); background: var(--surface-2); }
  .source-mark :global(svg) { width: var(--sp-5); height: var(--sp-5); stroke-width: 1.7; }
  .channels { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: var(--sp-4); }
  .channel-card {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    justify-content: flex-start;
    gap: var(--sp-3);
    padding: var(--sp-5);
    border-radius: var(--radius-lg);
    background: var(--card-bg-strong);
    border: var(--line-width) solid var(--field-edge);
    text-align: left;
    overflow-wrap: anywhere;
  }
  .channel-card .row { gap: var(--sp-3); font-size: var(--fs-base); }
  .channel-card:hover:enabled { background: var(--bg); border-color: var(--accent-line); box-shadow: var(--shadow-soft); }
  .channel-add {
    display: inline-flex;
    align-items: center;
    gap: var(--sp-1);
    margin-top: auto;
    padding: var(--sp-2) var(--sp-3);
    background: var(--accent-tint);
    color: var(--accent-ink);
    border-radius: var(--radius-sm);
    font-size: var(--fs-label);
    font-weight: var(--fw-semibold);
  }
  .channel-card:hover:enabled .channel-add { background: var(--accent-tint-2); }
  .channel-add :global(svg) { width: var(--sp-4); height: var(--sp-4); }
  .source-picker { display: flex; flex-wrap: wrap; gap: var(--sp-2); }
  .source-picker button {
    flex: 1 1 auto;
    border: var(--line-width) solid var(--line);
    border-radius: var(--radius);
    padding: var(--sp-2) var(--sp-3);
    justify-content: flex-start;
  }
  .source-picker .source-mark { width: var(--segment); height: var(--segment); border-radius: var(--radius-sm); }
  .source-picker .source-mark :global(svg) { width: var(--icon); height: var(--icon); }
  .source-picker button[aria-pressed='true'] { border-color: var(--accent); background: var(--accent-tint); }
  .source-fields { display: grid; gap: var(--sp-4); grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .source-fields .full, .source-fields [role='group'] { grid-column: 1 / -1; }
  details .source-fields { margin-top: var(--sp-3); }
  @container (width < 840px) {
    .source-actions { grid-column: 2 / -1; }
    .connection { gap: var(--sp-3); }
    .channel-card { padding: var(--sp-4); }
  }
  @container (width < 680px) {
    .channels, .source-fields { grid-template-columns: minmax(0, 1fr); }
    .source-actions { grid-column: 1 / -1; }
    .channel-card { display: grid; grid-template-columns: 1fr auto; align-items: center; }
    .channel-card .muted { grid-row: 2; grid-column: 1 / -1; }
    .channel-add { margin: 0; }
  }
  @container (width < 470px) {
    .channel-card { display: flex; align-items: flex-start; }
    .source-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .connection .source-mark { align-self: start; }
    .connection .source-info { grid-column: 2 / -1; }
    .connection > .muted { grid-column: 2 / -1; }
    .source-picker button { flex-basis: 100%; }
    .source-mark { width: var(--button); height: var(--button); }
  }
</style>

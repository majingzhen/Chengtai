<script lang="ts">
  import { onMount, tick } from 'svelte'
  import { icons } from './icons'
  import {
    ApiError, deleteEndpoint, getSettings, listEndpoints, saveEndpoint, saveSettings, testEndpoint,
    type EndpointFields, type ModelEndpoint, type Plugin, type Settings,
  } from './api'
  import { asError, toast } from './display'
  import Failure from './failure.svelte'

  let { busy = $bindable(), dirty = $bindable(), batchSource, onprotected }: {
    batchSource?: Plugin
    busy: boolean
    dirty: boolean
    onprotected: () => void
  } = $props()

  const purposes = { triage_endpoint_id: '分诊', summary_endpoint_id: '汇总', delegate_endpoint_id: '委托' } as const
  const keys = Object.keys(purposes) as (keyof typeof purposes)[]
  type Choices = Pick<Settings, keyof typeof purposes>
  type Action = 'load' | 'save' | 'test' | 'remove' | 'select'
  const notify = toast()
  let notice = $state('')
  let error = $state<Error | null>(null)
  let action = $state<Action>('load')
  let settings = $state<Settings>()
  let choices = $state<Choices>()
  let endpoints = $state<ModelEndpoint[]>([])
  let editing = $state<ModelEndpoint | null>()
  let fields = $state<EndpointFields>({ name: '', base_url: '', model: '' })
  let replacing = $state(false)
  let key = $state('')
  let confirmed = $state(false)
  let summaryConsent = $state(false)
  const summary = $derived(endpoints.find(e => e.id === choices?.summary_endpoint_id))
  const needConsent = $derived(summary?.external && summary.id !== settings?.summary_endpoint_id)
  let deleting = $state(false)
  let latest = $state(false)
  let addressInput: HTMLInputElement
  let keyInput = $state<HTMLInputElement>()

  function parseAddress(value: string) {
    try {
      const url = new URL(value)
      if (!/^https?:\/\//i.test(value.trim()) || url.port === '0' || /[\\?#\s]/.test(value.trim()) ||
          url.username || url.password) return null
      const host = url.hostname
      const local = host === 'localhost' || host === '[::1]' || /^127(?:\.\d+){3}$/.test(host) ||
        /^\[::ffff:7f[\da-f]{2}:[\da-f]{1,4}\]$/i.test(host)
      return { host, external: !local, base: url.href.replace(/\/+$/, '') }
    } catch {
      return null
    }
  }

  function destination(endpoint: ModelEndpoint) {
    return endpoint.external ? '外部 · ' + new URL(endpoint.base_url).hostname : '本机'
  }

  const address = $derived(parseAddress(fields.base_url))
  const moved = $derived(!!editing && editing.base_url !== address?.base)
  const keepKey = $derived(editing?.has_key && !replacing && !moved)
  const changed = $derived(editing !== undefined && (editing === null ? !!(fields.name || fields.base_url || fields.model || key) :
    fields.name !== editing.name || fields.model !== editing.model || moved || replacing || !!key))
  const selectionChanged = $derived(keys.some((field) => choices?.[field] !== settings?.[field]))
  const canSave = $derived(changed && fields.name.trim() && fields.model.trim() && address && (!address.external || confirmed))
  const conflict = $derived(error instanceof ApiError && error.code === 'stale_version')
  const issue = $derived(error ?? (editing?.failure && !changed ? new ApiError(editing.failure) : null))
  $effect(() => { dirty = changed || selectionChanged })
  onMount(() => { void refresh() })

  function edit(endpoint?: ModelEndpoint | null) {
    editing = endpoint
    fields = endpoint ? { name: endpoint.name, base_url: endpoint.base_url, model: endpoint.model }
      : { name: '', base_url: '', model: '' }
    key = ''
    confirmed = false
    replacing = false
    deleting = false
    latest = false
    error = null
  }

  export function collapse() {
    if (editing === undefined) return false
    if (!changed || window.confirm('放弃未保存的端点修改？')) edit()
    return true
  }

  function selectSaved(next: Settings) {
    settings = next
    choices = { triage_endpoint_id: next.triage_endpoint_id, delegate_endpoint_id: next.delegate_endpoint_id,
      summary_endpoint_id: next.summary_endpoint_id }
    summaryConsent = false
  }

  async function load() {
    const [current, list] = await Promise.all([getSettings(), listEndpoints()])
    endpoints = list
    if (selectionChanged) {
      settings = current
      latest = true
    } else selectSaved(current)
    if (editing) {
      const match = list.find((entry) => entry.id === editing?.id)
      if (changed) {
        latest = true
        editing = match ?? null
        confirmed = false
      } else edit(match)
    }
  }

  export function refresh() {
    return perform('load')
  }

  async function perform(operation: Action) {
    if (busy) return
    action = operation
    busy = true
    notice = ''
    error = null
    try {
      if (operation === 'load') {
        await load()
      } else if (operation === 'select' && settings && choices) {
        selectSaved(await saveSettings({ version: settings.version, ...choices }))
        latest = false
        notify('端点选择已保存', (text) => notice = text)
      } else if (operation === 'remove' && editing) {
        await deleteEndpoint(editing)
        edit()
        action = 'load'
        await load()
        notify('端点已删除', (text) => notice = text)
      } else if (operation === 'test' && editing) {
        const tested = await testEndpoint(editing.id)
        endpoints = endpoints.map((endpoint) => endpoint.id === tested.id ? tested : endpoint)
        edit(tested)
      } else if (operation === 'save' && editing !== undefined && canSave) {
        const saved = await saveEndpoint(editing, {
          ...fields, acknowledge_external: confirmed, api_key: keepKey ? undefined : key,
        })
        if (editing) endpoints = endpoints.map((endpoint) => endpoint.id === saved.id ? saved : endpoint)
        else endpoints.push(saved)
        edit(saved)
        notify('端点已保存', (text) => notice = text)
      }
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  async function replaceKey() {
    replacing = true
    await tick()
    keyInput?.focus()
  }

  function repair(fix: string) {
    if (fix === 'open_sensitive') return onprotected()
    if (fix === 'retry') return perform(error ? action : 'test')
    if (fix === 'open_models' && editing) return replaceKey()
    if (fix === 'edit_input') return addressInput?.focus()
    void refresh()
  }
</script>

{#snippet editor()}
  <form class="block model-editor" autocomplete="off" onsubmit={(event) => { event.preventDefault(); void perform('save') }}>
    {#if latest}
      <div class="banner">
        {#if editing}
          最新记录为 {editing.name} · {editing.model} · {editing.base_url}。请核对下方修改。
        {:else}
          原端点已删除，保存将新建端点。
        {/if}
      </div>
    {/if}
    <label>名称<input name="name" bind:value={fields.name} disabled={busy} required /></label>
    <label>接口地址
      <input type="url" name="base_url" bind:this={addressInput} bind:value={fields.base_url} placeholder="https://api.example.com/v1"
        spellcheck="false" disabled={busy} required aria-invalid={!!fields.base_url && !address}
        oninput={() => confirmed = false} />
      {#if fields.base_url && !address}
        <span class="field-error" role="alert">请填写 HTTP 或 HTTPS 基础地址，凭据请填在密钥框。</span>
      {:else if address}
        <span>{address.external ? '外部 · ' + address.host : '本机'} · 请求路径会追加 /chat/completions</span>
      {/if}
    </label>
    {#if keepKey}
      <div class="row">
        <span class="muted">密钥</span><span>已配置</span>
        <button type="button" class="text-button" disabled={busy} onclick={replaceKey}>更换</button>
      </div>
    {:else}
      <label>密钥
        <input type="password" name="api_key" bind:this={keyInput} bind:value={key} disabled={busy}
          autocomplete="new-password" spellcheck="false" placeholder="无需密钥时留空" />
        {#if editing?.has_key && moved}
          地址已更改，请为新地址重新填写密钥。
        {:else if replacing && editing?.has_key}
          留空保存将清除密钥。
        {/if}
      </label>
    {/if}
    <label>模型名<input name="model" bind:value={fields.model} spellcheck="false" disabled={busy} required /></label>
    {#if editing && !changed && !deleting}
      <div class="between">
        <span class="muted" role="status">
          {#if busy && action === 'test'}正在测试连接
          {:else if editing.failure}连接测试失败
          {:else if editing.supports_tools === null}尚未测试
          {:else}连接成功 · {editing.supports_tools ? '支持工具调用' : '不支持工具调用'}{/if}
        </span>
        <button type="button" class="secondary" disabled={busy} onclick={() => perform('test')}>测试连接</button>
      </div>
    {/if}
    {#if issue}<Failure error={issue} {busy} onfix={repair} />{/if}
    {#if deleting && editing}
      <p class="banner">删除「{editing.name}」后，使用此端点的分诊和委托将关闭。</p>
      <div class="actions">
        <button type="button" class="secondary" disabled={busy} onclick={() => deleting = false}>取消</button>
        <button type="button" class="secondary" disabled={busy} onclick={() => perform('remove')}>确认删除</button>
      </div>
    {:else}
      {#if address?.external && (changed || !editing)}
        <label class="switch">
          <input type="checkbox" bind:checked={confirmed} disabled={busy} required />
          普通消息与委托内容将发送到 {address.host}
        </label>
      {/if}
      <div class="between">
        {#if editing && !changed}
          <button type="button" class="text-button" disabled={busy} onclick={() => deleting = true}>删除端点</button>
        {:else}
          <span class="muted">保存后可测试连接</span>
        {/if}
        <div class="actions">
          <button type="button" class="secondary" disabled={busy} onclick={() => edit()}>
            {editing && !changed ? '收起' : '取消'}
          </button>
          {#if changed || !editing}
            <button class="primary" disabled={busy || !canSave || conflict} aria-busy={busy && action === 'save'}>
              <span>保存端点</span>
            </button>
          {/if}
        </div>
      </div>
    {/if}
  </form>
{/snippet}

{#if settings && choices}
  <div class="sheet pair models">
    <section class="group block" aria-label="模型端点">
      <h3 class="section-title">模型端点
        {#if editing === undefined}
          <button class={selectionChanged ? 'secondary' : 'primary'} disabled={busy || selectionChanged}
            onclick={() => edit(null)}>{@html icons.create}新增端点</button>
        {/if}
      </h3>
      <div class="endpoints stack">
        {#each endpoints as endpoint (endpoint.id)}
          <button class="between endpoint" aria-expanded={editing?.id === endpoint.id}
            disabled={busy || selectionChanged || (changed && editing?.id !== endpoint.id)}
            onclick={() => editing?.id === endpoint.id ? collapse() : edit(endpoint)}>
            <span class="stack">{endpoint.name}
              <span class="muted">{endpoint.model} · {destination(endpoint)}</span>
            </span>
            <span class="state-label {endpoint.failure ? 'bad' : endpoint.last_ok_at ? 'ok' : 'idle'}">
              {endpoint.failure ? '连接失败' : endpoint.last_ok_at ? '已连接' : '未测试'}
            </span>
            {@html editing?.id === endpoint.id ? icons.expand : icons.next}
          </button>
          {#if editing?.id === endpoint.id}{@render editor()}{/if}
        {/each}
        {#if editing === null}
          {@render editor()}
        {:else if endpoints.length === 0}
          <p class="muted">尚未配置模型端点。可以手写交付物并确认定稿。</p>
        {/if}
        {#if error && editing === undefined && action !== 'select'}<Failure {error} {busy} onfix={repair} />{/if}
      </div>
      <p class="muted">密钥保存在本机数据库中，在 Windows 上由当前系统账号加密，备份也包含密钥。涉密内容只在本机人工处理。</p>
    </section>
    <section class="group block" aria-label="端点选择">
      <h3 class="section-title">内容发往</h3>
      <div class="endpoints stack">
        {#if latest && selectionChanged}
          <p class="banner">设置已更新，请核对选择后再保存。</p>
        {/if}
        {#each keys as field}
          <label class="between endpoint">
            {purposes[field]}
            <select name={field} aria-label={purposes[field] + '端点'} disabled={busy || changed || deleting}
              bind:value={choices[field]} onchange={() => { if (field === 'summary_endpoint_id') summaryConsent = false; edit() }}>
              <option value={null}>关闭</option>
              {#each endpoints as endpoint (endpoint.id)}
                <option value={endpoint.id}>{endpoint.name} · {destination(endpoint)}</option>
              {/each}
            </select>
          </label>
          {#if field === 'summary_endpoint_id' && needConsent && summary}
            <label class="switch"><input name="summary-consent" type="checkbox" bind:checked={summaryConsent} disabled={busy} />
              未读的普通{batchSource?.name ?? '来信'}正文将发送到 {new URL(summary.base_url).hostname}</label>
          {/if}
        {/each}
        {#if error && action === 'select'}<Failure {error} {busy} onfix={repair} />{/if}
        {#if selectionChanged}
          <div class="actions">
            <button class="secondary" disabled={busy} onclick={() => { if (settings) selectSaved(settings); error = null }}>取消</button>
            <button class="primary" disabled={busy || conflict || (needConsent && !summaryConsent)} aria-busy={busy && action === 'select'}
              onclick={() => perform('select')}><span>保存选择</span></button>
          </div>
        {/if}
      </div>
    </section>
  </div>
{:else if error}
  <Failure {error} page onfix={repair} />
{/if}
{#if notice}<div class="toast" role="status">{notice}</div>{/if}

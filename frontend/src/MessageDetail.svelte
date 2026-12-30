<script lang="ts">
  import { onMount, tick, untrack } from 'svelte'
  import { ApiError, categories, classify, getMessage, kinds, linkMessage, listItems, listMessages, relabel,
    type Category, type Detail, type Learning, type Summary } from './api'
  import LearningChoice from './learning_choice.svelte'
  import { asError, itemState, senderName, shortTime, sourceName, toast, triageState, withoutLabel } from './display'
  import ThreadSummary from './thread_summary.svelte'
  import { icons } from './icons'
  import Failure from './failure.svelte'
  import MessageBody from './MessageBody.svelte'

  let { message, plugin, onsettings, onitem, onchange, onback, onread, onopen, editing = $bindable(), busy = $bindable(), composing }: {
    plugin?: import('./api').Plugin
    message: Detail
    onsettings: () => void
    onitem: (item: NonNullable<Detail['item']>) => void
    onchange: (id: string, notice: string, openItem: boolean) => void
    onback: () => void
    onread: (id: string) => void
    onopen: (id: string) => void
    editing: boolean
    busy: boolean
    composing: boolean
  } = $props()
  const reasons: Record<string, string> = $derived({
    keyword: '命中内置规则', learned: '命中已学习偏好', learned_exact: '命中同文偏好',
    conflict: '规则冲突，请手动判断', preference_conflict: '多条偏好冲突，请手动判断',
    unmatched: '暂时没有匹配的规则', model: '模型建议', model_unavailable: '模型暂时无法判断',
    manual: '你已手动归类', policy: '会话策略 · 只收录', bulk: plugin?.bulk_label ?? '通知类来信', digest: '简报建议',
  })
  const values = Object.keys(categories) as Category[]
  let latest = $state<Detail | null>(null)
  const record = $derived(latest ?? message)
  const finished = $derived(!!record.item && (record.item.status === 'done' || record.item.status === 'skipped' || record.item.status === 'cancelled'))
  const triage = $derived(finished && record.item ? itemState(record.item) : triageState(record.category))
  let selection = $state(untrack(() => message.category))
  let choice = $state<Learning>(untrack(() => ({ learn: 'once', term: message.suggested_term })))
  let learning = $state<{ focusTerm: () => void }>()
  let invalid = $state(false)
  let show = $state(untrack(() => !message.sensitive))
  let copyError = $state(false)
  let replying = $state(false)
  let reply = $state('')
  let replyInput = $state<HTMLTextAreaElement>()
  let replyError = $state(false)
  let notice = $state('')
  let original = $state<HTMLElement>()
  let error = $state<Error | null>(null)
  type Target = Detail['candidates'][number]
  let choices = $state<Target[] | null>(null)
  let cursor = $state<string | null>(null)
  let selectedItem = $state<Target | null>(null)
  let linkError = $state<Error | null>(null)
  let conversion: keyof typeof kinds | null = null
  const notify = toast()
  const changing = $derived(selection !== record.category)
  $effect(() => { editing = changing || replying })

  let siblings = $state<Summary[]>([])
  let siblingError = $state<Error | null>(null)

  onMount(() => { void loadSiblings() })

  async function loadSiblings() {
    if (record.sensitive || !record.chat_id) return
    siblingError = null
    try {
      const page = await listMessages('all', null, '', record.source, false, record.account_id, record.chat_id)
      siblings = page.items.filter((row) => row.id !== record.id && !row.sensitive).slice(0, 5)
    } catch (cause) {
      siblingError = asError(cause)
    }
  }

  async function toggleBody() {
    show = !show
    await tick()
    if (show && original) onread(record.id)
  }

  async function loadTargets(more = false) {
    busy = true
    linkError = null
    selectedItem = null
    try {
      const page = await listItems(null, 'all', more ? cursor : null)
      const open = page.items.filter((row) => row.id !== record.item?.id && !['done', 'skipped', 'cancelled'].includes(row.status))
      choices = more && choices ? [...choices, ...open] : open
      cursor = page.next_cursor
    } catch (cause) {
      linkError = asError(cause)
    } finally {
      busy = false
    }
  }

  async function updateLink(target: Target | null, confirm = false) {
    busy = true
    selectedItem = target
    linkError = null
    try {
      if (target) await linkMessage(target, record.id, confirm)
      else await relabel(record)
      onchange(record.id, target ? '已关联事项' : record.material ? '已标为无新内容' : '已标为有新内容', false)
    } catch (cause) {
      linkError = asError(cause)
    } finally {
      busy = false
    }
  }

  export function cancel() {
    selection = record.category
    choice = { learn: 'once', term: record.suggested_term }
    invalid = false
    replying = false
    reply = ''
    replyError = false
    error = null
  }

  async function startReply() {
    replying = true
    error = null
    await tick()
    replyInput?.focus()
  }

  async function copyReply() {
    replyError = false
    try {
      await navigator.clipboard.writeText(reply)
      notify('已复制', (text) => notice = text)
    } catch {
      replyError = true
      replyInput?.select()
    }
  }

  async function apply(target: keyof typeof kinds | null = null, confirmSkip = false) {
    const category = target ? 'action' : selection
    if (busy || !category) return
    busy = true
    error = null
    conversion = target
    try {
      const result = await classify(record, category, target ? { learn: 'once' } : choice, target, confirmSkip)
      let status = target ? '已转为' + kinds[target] : '已改为「' + categories[category] + '」'
      if (choice.learn === 'policy' && result.learning !== 'protected') status += '，已保存策略'
      if (choice.learn === 'always' && result.learning === 'saved') status += '，已保存规则'
      if (result.learning === 'protected') status += '，涉密修正仅计次'
      if (result.learning === 'pending') status += '，偏好等待同步'
      editing = false
      onchange(record.id, status, target !== null)
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  async function repair(action: string) {
    if (action === 'edit_input') return learning?.focusTerm()
    if (action === 'confirm_skip' || action === 'retry') return apply(conversion, action === 'confirm_skip')
    busy = true
    try {
      latest = await getMessage(record.id)
      if (latest.sensitive) {
        show = false
        choice = { learn: 'once' }
      }
      linkError = null
      choices = null
      error = null
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  async function copy() {
    copyError = false
    try {
      await navigator.clipboard.writeText(record.content)
      notify('已复制', (text) => notice = text)
    } catch {
      copyError = true
      if (original) window.getSelection()?.selectAllChildren(original)
    }
  }
</script>

<svelte:window onbeforeunload={(event) => { if (editing) event.preventDefault() }} />
<header class="toolbar">
  <div class="row grow">
    <button class="text-button back" disabled={busy} onclick={onback}>返回收件箱</button>
    <span class="truncate">{show ? senderName(record) : sourceName(record.source)}</span>
  </div>
  {#if show}
    {#if !record.item || record.item.kind === 'todo'}
      <button class="text-button" disabled={busy || editing} onclick={() => {
        if (choices) { choices = null; linkError = null }
        else void loadTargets()
      }}>{@html icons.link}{choices ? '取消关联' : '关联'}</button>
    {/if}
    <button class="icon-button" title="复制原文" aria-label="复制原文" onclick={copy}>{@html icons.copy}</button>
  {/if}
</header>
<div class="sheet wide">
<div class="split">
<div class="split-main">
  <section class="stack">
    <div class="section-title">
      <span>{plugin?.name ?? sourceName(record.source)} · {new Date(record.msg_time).toLocaleString('zh-CN', { dateStyle: 'long', timeStyle: 'short' })}{record.sensitive ? ' · 涉密' : ''}</span>
      {#if record.sensitive}
        <button class="text-button" disabled={busy} onclick={toggleBody}>{show ? '隐藏正文' : '显示正文'}</button>
      {/if}
    </div>
    {#if show}
      <div bind:this={original}><MessageBody content={record.content} html={record.html} attachments={record.attachments} /></div>
      {#if record.direction === 'in' && record.item}
        <div class="row muted" title="有新内容的来信会提醒你，并让相关任务重新核对。「收到」「谢谢」这类回复可标为无新内容，不再提醒。">
          {record.material ? '有新内容' : '无新内容，不会提醒你'}
          <button class="text-button" disabled={busy || editing} onclick={() => updateLink(null)}>{record.material ? '标为无新内容' : '标为有新内容'}</button>
        </div>
      {/if}
      {#if copyError}<p class="banner" role="alert">请选中原文手动复制。</p>{/if}
    {/if}
  </section>
  {#if show}
    {#if choices}
      <section class="stack">
        <h2 class="section-title">关联到已有事项</h2>
        {#each choices as row}
          <button class="text-button truncate" disabled={busy || editing} onclick={() => updateLink(row)}>{kinds[row.kind]} · {row.title}</button>
        {:else}<p class="muted">本页没有可关联的事项。</p>{/each}
        {#if cursor}<button class="text-button" disabled={busy} onclick={() => loadTargets(true)}>加载更多</button>{/if}
      </section>
    {:else if !record.item}
      {#each record.candidates as candidate}
        <div class="banner between">可能关联到事项「{candidate.title}」
          <button class="text-button" aria-label={'关联到「' + candidate.title + '」'} disabled={busy || editing}
            onclick={() => updateLink(candidate)}>关联</button>
        </div>
      {/each}
    {/if}
    {#if linkError}
      <Failure error={linkError} {busy} onfix={(action) => action === 'confirm_merge'
        ? updateLink(selectedItem, true) : action === 'retry' ? loadTargets() : repair(action)} />
    {/if}
    {#if replying}
      <section class="stack">
        <label>写回复
          <textarea aria-label="回复正文" rows="5" bind:this={replyInput} bind:value={reply}
            oninput={() => replyError = false}></textarea>
        </label>
        {#if replyError}<p class="banner" role="alert">复制失败，请手动复制回复文字。</p>{/if}
        <div class="actions">
          <button class="secondary" onclick={cancel}>取消</button>
          <button class:primary={!composing} class:secondary={composing} disabled={!reply.trim()} onclick={copyReply}>复制回复</button>
        </div>
      </section>
    {:else if !changing}
      <div class="actions">
        {#if record.item}
          {@const linked = record.item}
          <button class="secondary" disabled={busy} onclick={() => onitem(linked)}>打开{kinds[linked.kind]}</button>
        {:else}
          <button class="secondary" disabled={busy} onclick={startReply}>写回复</button>
          <button class="secondary" disabled={busy} onclick={() => apply('todo')}>转为待办</button>
          <button class="secondary" disabled={busy} onclick={() => apply('task')}>转为任务</button>
        {/if}
      </div>
    {/if}
  {/if}
</div>
{#if show}
  <aside class="split-side" aria-label="消息信息">
    <section class="stack" aria-label="分诊">
      <h2 class="section-title">分诊</h2>
      <div class="status">
        <span class="dot {triage.tone}" aria-hidden="true"></span>
        {#if finished}
          <span><span class="state-label {triage.tone}">{triage.label}</span> · 关联事项已结束，原分诊「{record.category ? categories[record.category] : '待确认'}」</span>
        {:else}
          <span><span class="state-label {triage.tone}">{triage.label}</span> · {reasons[record.reason] ?? record.reason}{#if record.matched_term && record.reason !== 'manual'}「{record.matched_term}」{/if}</span>
        {/if}
      </div>
      {#if record.hint}<p class="muted">{record.hint}</p>{/if}
      {#if record.builtin_term}<p class="muted">同时命中内置规则「{record.builtin_term}」，已按偏好归类。</p>{/if}
      {#if record.learning_pending}
        <div class="banner" role="alert">修正已保存，偏好等待同步。<button class="text-button" onclick={onsettings}>检查偏好设置</button></div>
      {/if}
    </section>
    <section class="block">
      <h2 class="section-title">改判<button class="text-button" onclick={onsettings}>偏好设置</button></h2>
      <div class="segments" role="group" aria-label="改判">
        {#each values as value}
          <button aria-pressed={selection === value} disabled={busy || replying} onclick={() => {
            if (value === record.category) cancel()
            selection = value
            error = null
            conversion = null
          }}>{categories[value]}</button>
        {/each}
      </div>
      {#if error}<Failure {error} {busy} onfix={repair} />{/if}
      {#if changing && selection}
        <div class="learning-save">
          <LearningChoice bind:this={learning} bind:choice bind:invalid {busy} content={record.content} category={selection}
            sensitive={record.sensitive} hasSource={true} />
          <div class="actions">
            <button class="secondary" disabled={busy} onclick={cancel}>取消</button>
            {#if !(error instanceof ApiError && error.code === 'confirm_skip')}
              <button class:primary={!composing} class:secondary={composing} disabled={busy || invalid} aria-busy={busy}
                onclick={() => apply()}><span>保存分诊</span></button>
            {/if}
          </div>
        </div>
      {/if}
    </section>
    {#if record.item}
      {@const progress = itemState(record.item)}
      <section class="stack">
        <h2 class="status">
          <span class="dot {progress.tone}" aria-hidden="true"></span>
          <span>关联事项 · {kinds[record.item.kind]} · <span class="state-label {progress.tone}">{progress.label}</span>
            {#if record.item.due_at}
              · <time datetime={record.item.due_at} class:overdue={progress.overdue}>{shortTime(record.item.due_at, true)} 截止{progress.overdue ? ' · 已逾期' : ''}</time>
            {/if}
          </span>
        </h2>
        <p class="reading">{record.item.title}</p>
      </section>
    {:else}
      <section class="stack" aria-label="关联事项">
        <h2 class="section-title">关联事项</h2>
        <p class="muted">还没有关联的事项。可以转为待办、转为任务，或关联到已有事项。</p>
      </section>
    {/if}
    {#if !record.sensitive}
      {#key record.id}<ThreadSummary thread={record} />{/key}
      <section class="stack" aria-label="同一会话">
        <h2 class="section-title">同一会话</h2>
        {#each siblings as row (row.id)}
          <button class="today-row" disabled={busy} onclick={() => onopen(row.id)}>
            <span class="today-main"><span class="today-name clamp">{withoutLabel(row.summary)}</span></span>
            <span class="today-meta muted">{[row.sender, shortTime(row.msg_time)].filter(Boolean).join(' · ')}</span>
          </button>
        {:else}{#if !siblingError}<p class="muted">没有其他来信。</p>{/if}{/each}
        {#if siblingError}<Failure error={siblingError} onfix={loadSiblings} />{/if}
      </section>
    {/if}
  </aside>
{/if}
</div>
</div>
{#if notice}<div class="toast" role="status">{notice}</div>{/if}

<script lang="ts">
  import { onMount } from 'svelte'
  import { actOnItem, getToday, kinds, type ItemKind, type Plugin, type ProjectSummary, type TodayData } from './api'
  import Digest from './Digest.svelte'
  import Failure from './failure.svelte'
  import { icons } from './icons'
  import { asError, channelName, shortTime, withoutLabel } from './display'

  let { batchSource, plugins, projects, onproject, onsettings, onitem, onreview, onmessage, onchanged, oninbox, onpaste, oncreate }: {
    batchSource?: Plugin
    plugins: Plugin[]
    projects: ProjectSummary
    onproject: (id: string) => void
    onsettings: (group: '模型' | '消息来源' | '项目') => void
    onitem: (kind: ItemKind, id: string) => void
    onreview: (id: string) => void
    onmessage: (id: string) => void
    onchanged: () => void
    oninbox: (filter: string) => void
    onpaste: (example: boolean) => void
    oncreate: () => void
  } = $props()
  let today = $state(new Date())
  let clock = $state(Date.now())
  let data = $state<TodayData>()
  let firstUse = $state<boolean>()
  let digestPanel: HTMLDivElement
  let loading = $state(false)
  let error = $state<Error | null>(null)
  let request = 0
  let disposed = false
  let completing = $state<string | null>(null)
  let actionError = $state<Error | null>(null)
  let lastCompleted = ''
  const date = $derived([today.getMonth() + 1, '月', today.getDate(), '日',
    today.toLocaleDateString('zh-CN', { weekday: 'long' })].join(' '))
  const total = $derived(data ? data.counts.decide + data.counts.due + data.counts.woke : 0)

  const overview = $derived(projects.projects.filter((row) => row.open))
  const hasTodayItems = $derived(total > 0 || !!data?.running.length || !!data?.upcoming.length)
  const welcome = $derived(firstUse && !hasTodayItems)
  const awaitingDigest = $derived(firstUse === undefined && !hasTodayItems)

  // 有任务在运行时定时更新，结束后停下。
  $effect(() => {
    if (!data?.running.length) return
    const timer = setTimeout(() => { void load() }, 5000)
    return () => clearTimeout(timer)
  })

  type DecideRow = { key: string; title: string; meta: string; action: string; kind: 'review' | 'checkpoint' | 'pending'; id: string; itemKind?: ItemKind }

  const decide = $derived.by<DecideRow[]>(() => {
    if (!data) return []
    const rows: DecideRow[] = []
    for (const row of data.review) {
      rows.push({
        key: 'review:' + row.item_id, kind: 'review', id: row.item_id, title: row.title, action: '去验收',
        meta: ['待验收 · 第 ' + row.artifact_version + ' 版',
          row.stale.includes('context_changed') ? '关联消息有更新' : '',
          row.stale.includes('brief_changed') ? '委托单已修改' : ''].filter(Boolean).join(' · '),
      })
    }
    for (const row of data.checkpoints) {
      rows.push({
        key: 'checkpoint:' + row.run_id, kind: 'checkpoint', id: row.item_id, itemKind: row.item_kind,
        title: row.question || '运行暂停，等你回答', action: '去回答', meta: '运行暂停中 · ' + row.title,
      })
    }
    for (const row of data.pending) {
      rows.push({
        key: 'pending:' + row.message_id, kind: 'pending', id: row.message_id,
        title: withoutLabel(row.summary), action: '去确认',
        meta: row.sensitive ? channelName(row.source, plugins)
          : [channelName(row.source, plugins), row.sender, row.chat_name].filter(Boolean).join(' · '),
      })
    }
    return rows
  })

  const dueRows = $derived.by(() => (data?.due ?? []).map((row) => {
    const base = {
      key: 'due:' + row.item_id, id: row.item_id, itemKind: row.item_kind, title: row.title, action: '打开',
      version: row.version,
      canComplete: !row.sensitive && row.item_kind === 'todo' && (row.status === 'pending' || row.status === 'in_progress'),
    }
    if (row.sensitive) return { ...base, meta: channelName(row.source, plugins), overdue: false }
    const stamp = row.due_at ? new Date(row.due_at).getTime() : 0
    const overdue = row.due_at !== null && stamp < clock
    const kind = kinds[row.item_kind]
    const wait = row.waiting_who ? ' · 等' + row.waiting_who + '回复' : ''
    const text = overdue ? '已逾期 ' + Math.max(1, Math.floor((clock - stamp) / 86400000)) + ' 天 · ' + kind + wait
      : '截止 ' + shortTime(row.due_at ?? '', true) + ' · ' + kind + wait
    return { ...base, meta: text, overdue }
  }))

  const wokeRows = $derived.by(() => (data?.woke ?? []).map((row) => {
    const base = { key: 'woke:' + row.item_id, id: row.item_id, itemKind: row.item_kind, title: row.title, action: '查看' }
    if (row.sensitive) return { ...base, meta: channelName(row.source, plugins) }
    const stamp = row.woke_time ? new Date(row.woke_time) : null
    const when = stamp ? (stamp.toDateString() === new Date(clock).toDateString()
      ? stamp.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })
      : shortTime(row.woke_time ?? '', true)) : ''
    const done = row.status === 'done'
    return { ...base, meta: [done ? row.woke_sender : row.waiting_who, when, '回复了'].filter(Boolean).join(' ')
      + (done ? ' · 事项已完成' : '') }
  }))

  onMount(() => {
    void load()
    return () => { disposed = true }
  })

  function digestUpdated(empty: boolean) {
    if (disposed) return
    if (firstUse !== undefined) void load()
    firstUse = empty
    today = new Date()
  }

  function showDigest() {
    digestPanel.focus({ preventScroll: true })
    digestPanel.scrollIntoView({ block: 'start' })
  }

  async function load() {
    const current = ++request
    loading = true
    clock = Date.now()
    try {
      const result = await getToday(-new Date().getTimezoneOffset())
      if (current !== request || disposed) return
      data = result
      error = null
    } catch (cause) {
      if (current === request && !disposed) error = asError(cause)
    } finally {
      if (current === request) loading = false
    }
  }

  function openDecide(row: DecideRow) {
    if (row.kind === 'review') onreview(row.id)
    else if (row.kind === 'pending') onmessage(row.id)
    else onitem(row.itemKind ?? 'task', row.id)
  }

  async function completeDue(row: { id: string; version: number }) {
    if (completing || !row.version) return
    completing = row.id
    lastCompleted = row.id
    actionError = null
    try {
      await actOnItem(row, 'complete')
      onchanged()
      await load()
    } catch (cause) {
      actionError = asError(cause)
      await load()
    } finally {
      completing = null
    }
  }

  function fixComplete(action: string) {
    if (action === 'retry') {
      const row = data?.due.find((entry) => entry.item_id === lastCompleted)
      actionError = null
      if (row && !row.sensitive && row.item_kind === 'todo' &&
        (row.status === 'pending' || row.status === 'in_progress')) {
        void completeDue({ id: row.item_id, version: row.version })
        return
      }
    }
    actionError = null
    void load()
  }
</script>

<div class="detail today">
  <div class="sheet">
    <header class="between">
      <h1>{date}</h1>
      <div class="row muted">
        {#if !awaitingDigest && !welcome}
          <button class="text-button jump-digest" onclick={showDigest}>查看简报</button>
          <button class="text-button" onclick={() => onpaste(false)}>{@html icons.paste}粘贴消息</button>
        {/if}
        <button class="text-button" onclick={oncreate}>新建事项</button>
      </div>
    </header>
    {#if error}
      <Failure error={error} busy={loading} onfix={() => load()} />
    {/if}
    {#if actionError}
      <Failure error={actionError} busy={!!completing} onfix={fixComplete} />
    {/if}
    {#if welcome}
      <section class="empty welcome" aria-labelledby="first-message">
        {@html icons.inbox}
        <h2 id="first-message">从第一条消息开始</h2>
        <p>存入收件箱后，选择「转为任务」，就能手写回复或委托给 Agent。<br />
          确认「通过并完成」后，在「任务」的「已完成」里查看定稿。</p>
        <div class="row">
          <button class="primary" onclick={() => onpaste(false)}>粘贴消息</button>
          <button class="secondary" onclick={() => onpaste(true)}>填入示例</button>
          <button class="text-button" onclick={() => onsettings('消息来源')}>{batchSource?.add_label ?? '添加来源'}</button>
        </div>
      </section>
    {:else if awaitingDigest}
      <div class="skeleton" role="status" aria-label="正在加载今日"><div></div><div></div></div>
    {/if}
    <div class="board" hidden={awaitingDigest || welcome}>
      {#if data}
        <div class="today-list board-main">
          <section class="block" aria-label="要你决定">
            <h3 class="section-title">要你决定<span>{data.counts.decide}</span></h3>
            {#each decide as row (row.key)}
              <button class="today-row" onclick={() => openDecide(row)}>
                <span class="today-main"><span class="dot attn" aria-hidden="true"></span><span class="today-name">{row.title}</span></span>
                <span class="today-action">{row.action}</span>
                <span class="today-meta muted">{row.meta}</span>
              </button>
            {:else}<div class="blank">{@html icons.review}<p>没有等你决定的事</p></div>{/each}
          </section>
          <section class="block" aria-label="今天到期">
            <h3 class="section-title">今天到期<span>{data.counts.due}</span></h3>
            {#each dueRows as row (row.key)}
              <div class="today-item" class:has-check={row.canComplete}>
                {#if row.canComplete}
                  <button type="button" class="todo-check today-check" role="checkbox" aria-checked="false"
                    aria-label={'完成待办：' + row.title} disabled={completing === row.id}
                    onclick={() => completeDue(row)}></button>
                {/if}
                <button class="today-row" onclick={() => onitem(row.itemKind, row.id)}>
                  <span class="today-main"><span class="today-name">{row.title}</span></span>
                  <span class="today-action">{row.action}</span>
                  <span class="today-meta muted" class:overdue={row.overdue}>{row.meta}</span>
                </button>
              </div>
            {:else}<div class="blank">{@html icons.todo}<p>今天没有到期的事项</p></div>{/each}
          </section>
          <section class="block" aria-label="有回音了">
            <h3 class="section-title">有回音了<span>{data.counts.woke}</span></h3>
            {#each wokeRows as row (row.key)}
              <button class="today-row" onclick={() => onitem(row.itemKind, row.id)}>
                <span class="today-main"><span class="today-name">{row.title}</span></span>
                <span class="today-action">{row.action}</span>
                <span class="today-meta muted">{row.meta}</span>
              </button>
            {:else}<div class="blank">{@html icons.inbox}<p>在等的人还没有新回复</p></div>{/each}
          </section>
        </div>
      {/if}
      <div class="board-digest" bind:this={digestPanel} tabindex="-1">
        <Digest {batchSource} {plugins} {onsettings} {onitem} {oninbox} {onpaste} hasMore={!data || total > 0 || !!data.running.length}
          onchanged={() => { onchanged(); void load() }}
          ondate={digestUpdated} />
      </div>
      {#if data}
        <div class="today-list board-side">
          <section class="block" aria-label="正在运行">
            <h3 class="section-title">正在运行<span>{data.running.length}</span></h3>
            {#each data.running as row (row.item_id)}
              <button class="today-row" onclick={() => onitem(row.item_kind, row.item_id)}>
                <span class="today-main"><span class="dot active" aria-hidden="true"></span><span class="today-name">{row.title}</span></span>
                <span class="today-meta muted">{row.state === 'queued' ? '排队中' : row.started_at ? shortTime(row.started_at) + ' 开始' : '运行中'}</span>
              </button>
            {:else}<div class="blank">{@html icons.task}<p>没有正在运行的任务</p></div>{/each}
          </section>
          <section class="block" aria-label="接下来 7 天">
            <h3 class="section-title">接下来 7 天<span>{data.upcoming.length}</span></h3>
            {#each data.upcoming.slice(0, 6) as row (row.item_id)}
              <button class="today-row" onclick={() => onitem(row.item_kind, row.item_id)}>
                <span class="today-main"><span class="today-name">{row.title}</span></span>
                <span class="today-meta muted">{row.due_at ? shortTime(row.due_at, true) + ' · ' + kinds[row.item_kind] : channelName(row.source, plugins)}</span>
              </button>
            {:else}<div class="blank">{@html icons.today}<p>接下来 7 天没有到期的事项</p></div>{/each}
            {#if data.upcoming.length > 6}<p class="muted">还有 {data.upcoming.length - 6} 项</p>{/if}
          </section>
          <section class="block" aria-label="项目概况">
            <h3 class="section-title">项目</h3>
            {#each overview as row (row.id)}
              <button class="today-row" onclick={() => onproject(row.id)}>
                <span class="today-main"><span class="today-name">{row.name}</span></span>
                <span class="muted">{row.open} 项</span>
                {#if row.review || row.overdue}<span class="today-meta muted" class:overdue={!!row.overdue}>{[row.overdue ? row.overdue + ' 项逾期' : '',
                  row.review ? row.review + ' 项待验收' : ''].filter(Boolean).join(' · ')}</span>{/if}
              </button>
            {/each}
            {#if projects.unassigned}
              <button class="today-row" onclick={() => onproject('unassigned')}>
                <span class="today-main"><span class="today-name">待确认项目</span></span>
                <span class="muted">{projects.unassigned} 项</span>
              </button>
            {/if}
            {#if !overview.length && !projects.unassigned}
              <div class="blank">{@html icons.project}<p>{projects.projects.length ? '各项目都没有未结束的事项' : '登记项目后，来信会自动对应到本机文件夹'}</p>
                {#if !projects.projects.length}<button class="text-button" onclick={() => onsettings('项目')}>登记项目</button>{/if}</div>
            {/if}
          </section>
        </div>
      {/if}
    </div>
  </div>
</div>

<style>
  .welcome h2 { font-size: var(--fs-head); }
  .welcome p { font-size: var(--fs-ui); line-height: var(--reading); }
  .welcome .row { justify-content: center; gap: var(--sp-3); font-size: var(--fs-ui); }
  .welcome button { height: var(--button-lg); padding-inline: var(--sp-5); }
  .welcome .text-button { padding-inline: var(--sp-2); }
  @media (width >= 1200px) {
    .jump-digest { display: none; }
  }
  @media (width < 1200px) {
    .today .board { align-content: start; }
    .today-list > .block:has(> .blank), .today-list:not(:has(.today-row)) { display: none; }
    .board-digest { scroll-margin-block-start: var(--sp-4); }
  }
</style>

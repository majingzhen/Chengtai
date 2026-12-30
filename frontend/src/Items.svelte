<script lang="ts">
  import { onMount, tick } from 'svelte'
  import { actOnItem, getItem, kinds, listItems, listProjects, priorities, type DueFilter, type Item, type ItemFilter, type ItemKind,
    type ItemSort, type ItemSummary, type Priority, type Project } from './api'
  import { asError, collapseRow, itemState, listKeys, priorityState, shortTime, sourceName } from './display'
  import { icons } from './icons'
  import ItemDetail from './ItemDetail.svelte'
  import ItemForm from './item_form.svelte'
  import Failure from './failure.svelte'

  let { kind, onchanged, preferences, onreview, onsettings }: {
    kind: ItemKind
    onchanged: (moved?: Item) => void
    onreview: (id: string) => void
    onsettings: (group: '模型' | '涉密与来源' | '本地 Agent' | '项目') => void
    preferences: string[]
  } = $props()
  const label = $derived(kinds[kind])
  const filters: Record<ItemKind, Partial<Record<ItemFilter, string>>> = {
    todo: { all: '全部', pending: '待处理', in_progress: '进行中', waiting: '等待中', done: '已完成' },
    task: { all: '全部', pending: '待委托', in_progress: '进行中', review: '待验收', rejected: '需重做', done: '已完成' },
  }
  const values = $derived(Object.keys(filters[kind]) as ItemFilter[])
  const priorityFilters = { all: '全部优先级', high: '高优先级', medium: '中优先级', low: '低优先级' } as const
  const dueFilters = { all: '全部时间', overdue: '已逾期', today: '今天到期', week: '7 天内', none: '无截止' } as const
  const sorts = { created: '最新创建', updated: '最近更新', due: '截止时间', priority: '优先级' } as const
  let filter = $state<ItemFilter>('all')
  let priorityFilter = $state<Priority | 'all'>('all')
  let dueFilter = $state<DueFilter | 'all'>('all')
  let sort = $state<ItemSort>('created')
  let projectFilter = $state('all')
  let projects = $state<Project[]>([])
  const filtered = $derived(filter !== 'all' || priorityFilter !== 'all' || dueFilter !== 'all' || projectFilter !== 'all')
  let rows = $state<ItemSummary[]>([])
  let cursor = $state<string | null>(null)
  let loading = $state(false)
  let listError = $state<Error | null>(null)
  let appendFailed = false
  let selected = $state<string | null>(null)
  let item = $state<Item | null>(null)
  let detailError = $state<Error | null>(null)
  let creating = $state(false)
  let editing = $state(false)
  let busy = $state(false)
  let dirty = $state(false)
  let manual = $state(false)
  let open = $state(false)
  let detail = $state<ItemDetail>()
  let completing = $state<string | null>(null)
  let actionError = $state<Error | null>(null)
  let lastCompleted = ''
  let list: HTMLDivElement
  let pane: HTMLElement
  let listRequest = 0
  let detailRequest = 0
  let detailKey = $state(0)

  onMount(() => { void load(); void loadProjects() })

  async function loadProjects() {
    // 项目只用于筛选，读取失败时不影响列表。
    try { projects = (await listProjects()).projects } catch { return }
    if (projectFilter !== 'all' && projectFilter !== 'unassigned' && !projects.some((row) => row.id === projectFilter)) {
      projectFilter = 'all'
      void load(false, true)
    }
  }

  async function load(append = false, reset = false) {
    const request = ++listRequest
    loading = true
    listError = null
    try {
      const count = reset ? 0 : rows.length
      const options = { priority: priorityFilter, due: dueFilter, sort, project: projectFilter }
      const page = await listItems(kind, filter, append ? cursor : null, undefined, options)
      if (request !== listRequest) return
      const entries = append ? [...rows, ...page.items] : page.items
      let next = page.next_cursor
      while (!append && next && entries.length < count) {
        const more = await listItems(kind, filter, next, undefined, options)
        if (request !== listRequest) return
        entries.push(...more.items)
        next = more.next_cursor
      }
      if (!reset && !append && selected && !entries.some((entry) => entry.id === selected)) {
        await collapseRow(list, selected)
        if (request !== listRequest) return
      }
      rows = entries
      cursor = next
      if (reset) list.scrollTop = 0
    } catch (cause) {
      if (request !== listRequest) return
      listError = asError(cause)
      appendFailed = append
    } finally {
      if (request === listRequest) loading = false
    }
  }

  function allowLeave() {
    return !busy && (!dirty || window.confirm('放弃未保存的修改？'))
  }

  function clear() {
    detailRequest++
    creating = false
    editing = false
    dirty = false
    open = false
    item = null
    selected = null
    detailError = null
  }

  function choose(value: ItemFilter) {
    if (filter === value || !allowLeave()) return
    clear()
    filter = value
    rows = []
    cursor = null
    void load(false, true)
  }

  function viewChange(next: Partial<{ priority: Priority | 'all'; due: DueFilter | 'all'; sort: ItemSort; project: string }>) {
    if (!allowLeave()) return false
    clear()
    if (next.priority !== undefined) priorityFilter = next.priority
    if (next.due !== undefined) dueFilter = next.due
    if (next.sort !== undefined) sort = next.sort
    if (next.project !== undefined) projectFilter = next.project
    rows = []
    cursor = null
    void load(false, true)
    return true
  }

  function resetFilters() {
    if (!allowLeave()) return
    clear()
    filter = 'all'
    priorityFilter = 'all'
    dueFilter = 'all'
    projectFilter = 'all'
    rows = []
    cursor = null
    void load(false, true)
  }

  export async function create() {
    if (creating || !allowLeave()) return
    clear()
    creating = true
    open = true
    await tick()
    pane.querySelector('input')?.focus()
  }

  function created(id: string) {
    dirty = false
    manual = false
    filter = 'all'
    priorityFilter = 'all'
    dueFilter = 'all'
    projectFilter = 'all'
    sort = 'created'
    void load(false, true)
    void read(id)
    onchanged()
  }

  async function read(id: string, refresh = false) {
    if (!refresh) {
      clear()
      selected = id
      open = true
      pane.scrollTop = 0
    }
    const request = ++detailRequest
    try {
      const result = await getItem(id)
      if (request !== detailRequest || (refresh && (dirty || editing || busy))) return
      if (result.kind !== kind) return moved(result)
      detailError = null
      if (refresh && item?.version === result.version) {
        item = result
        return
      }
      // 重新进入时用服务端版本初始化编辑区，当前页的保存和冲突核对沿用原编辑区。
      detailKey = request
      item = result
      await tick()
      if (!refresh && request === detailRequest) pane.focus({ preventScroll: true })
    } catch (cause) {
      if (request !== detailRequest || (refresh && (dirty || editing || busy))) return
      item = null
      detailError = asError(cause)
    }
  }

  export function show(id: string, handwrite = false) {
    if (selected === id && dirty) { open = true; return true }
    if (!allowLeave()) return false
    manual = handwrite
    void read(id)
    return true
  }

  export function refresh(opening: boolean) {
    void load()
    void loadProjects()
    if (!opening && selected && open && !dirty && !editing && !busy) void read(selected, true)
  }

  function moved(fresh: Item) {
    clear()
    rows = rows.filter((row) => row.id !== fresh.id)
    void load()
    onchanged(fresh)
  }

  function changed(fresh: Item) {
    if (selected !== fresh.id) return
    if (fresh.kind !== kind) return moved(fresh)
    item = fresh
    void load()
    onchanged()
  }

  async function completeTodo(row: ItemSummary) {
    if (completing || busy || creating || dirty) return
    if (row.status !== 'pending' && row.status !== 'in_progress') return
    completing = row.id
    lastCompleted = row.id
    actionError = null
    try {
      const saved = await actOnItem(row, 'complete')
      rows = rows.map((entry) => entry.id === row.id ? { ...entry, status: 'done', version: saved.version } : entry)
      if (selected === row.id && item?.id === row.id && !editing) {
        item = { ...item, status: 'done', version: saved.version }
        void read(row.id, true)
      }
      onchanged()
      await load()
    } catch (cause) {
      actionError = asError(cause)
      void load()
    } finally {
      completing = null
    }
  }

  function fixAction(action: string) {
    if (action === 'refresh_list') {
      actionError = null
      clear()
      void load()
      return
    }
    const fresh = rows.find((entry) => entry.id === lastCompleted)
    actionError = null
    if (fresh && (fresh.status === 'pending' || fresh.status === 'in_progress')) void completeTodo(fresh)
    else void load()
  }

  async function back() {
    if (!allowLeave()) return
    if (creating || editing || dirty) clear()
    open = false
    await tick()
    list.querySelector<HTMLButtonElement>('[aria-current="true"]')?.focus({ preventScroll: true })
  }

  export function escape() {
    if (detail?.collapse()) return
    if (creating || (open && window.matchMedia('(width < 1200px)').matches)) void back()
  }

  function fixDetail(action: string) {
    if (action === 'refresh_list') {
      clear()
      void load()
    } else if (selected) void read(selected)
  }
</script>

<svelte:window onbeforeunload={(event) => { if (dirty) event.preventDefault() }} />
<div class="workspace" class:open>
  <section class="list-pane" aria-label="{label}列表">
    <header class="toolbar">
      <h2>{label}</h2>
      <button class="text-button" disabled={busy || creating} onclick={create}>{@html icons.create}新建{label}</button>
    </header>
    <div class="filters">
      <div class="stack">
        <nav class="segments" aria-label="筛选{label}">
          {#each values as value}
            <button aria-pressed={filter === value} disabled={busy} onclick={() => choose(value)}>{filters[kind][value]}</button>
          {/each}
        </nav>
        <div class="filters-row">
          <select aria-label="按优先级筛选" disabled={busy} value={priorityFilter}
            onchange={(event) => {
              const value = event.currentTarget.value as Priority | 'all'
              if (!viewChange({ priority: value })) event.currentTarget.value = priorityFilter
            }}>
            {#each Object.entries(priorityFilters) as [value, text]}
              <option {value}>{text}</option>
            {/each}
          </select>
          <select aria-label="按时间筛选" disabled={busy} value={dueFilter}
            onchange={(event) => {
              const value = event.currentTarget.value as DueFilter | 'all'
              if (!viewChange({ due: value })) event.currentTarget.value = dueFilter
            }}>
            {#each Object.entries(dueFilters) as [value, text]}
              <option {value}>{text}</option>
            {/each}
          </select>
        </div>
        <div class="filters-row">
          {#if projects.length}
            <select aria-label="按项目筛选" disabled={busy} value={projectFilter}
              onchange={(event) => {
                const value = event.currentTarget.value
                if (!viewChange({ project: value })) event.currentTarget.value = projectFilter
              }}>
              <option value="all">全部项目</option>
              <option value="unassigned">待确认项目</option>
              {#each projects as project (project.id)}<option value={project.id}>{project.name}</option>{/each}
            </select>
          {/if}
          <select aria-label="排序方式" disabled={busy} value={sort}
            onchange={(event) => {
              const value = event.currentTarget.value as ItemSort
              if (!viewChange({ sort: value })) event.currentTarget.value = sort
            }}>
            {#each Object.entries(sorts) as [value, text]}
              <option {value}>{text}</option>
            {/each}
          </select>
        </div>
      </div>
    </div>
    <div class="scroll" aria-busy={loading} bind:this={list}>
      {#if actionError}
        <div class="list-alert"><Failure error={actionError} busy={!!completing} onfix={fixAction} /></div>
      {/if}
      {#if rows.length}
        <ul class="entries">
          {#each rows as row (row.id)}
            {@const checkable = kind === 'todo' && !row.sensitive}
            {@const finished = row.status === 'done'}
            <li data-id={row.id} class:todo-row={checkable}>
              {#if checkable}
                {#if finished}
                  <span class="todo-check done" aria-hidden="true">{@html icons.check}</span>
                {:else if row.status === 'skipped' || row.status === 'cancelled'}
                  <span class="todo-check idle" aria-hidden="true"><span class="dash"></span></span>
                {:else}
                  <button type="button" class="todo-check" role="checkbox" aria-checked="false"
                    aria-label={'完成待办：' + row.title}
                    disabled={busy || dirty || creating || completing === row.id}
                    onclick={() => completeTodo(row)}></button>
                {/if}
              {/if}
              <button class="entry" class:todo={checkable} class:done={checkable && finished}
                onkeydown={listKeys} aria-current={selected === row.id} disabled={busy} onclick={() => show(row.id)}>
                {#if row.sensitive}
                  <span class="summary sensitive">涉密内容</span>
                  <span class="metadata muted"><span class="truncate">{sourceName(row.source)}</span></span>
                {:else}
                  {@const progress = itemState(row)}
                  {#if !checkable}<span class="dot {progress.tone}" aria-hidden="true"></span>{/if}
                  <span class="summary"><span class="truncate" title={row.title}>{row.title}</span></span>
                  <span class="metadata muted">
                    <span>{kinds[row.kind]} · <span class="state-label {progress.tone}">{progress.label}</span></span>
                    <span class="channel priority {row.priority}" title={priorityState(row.priority).label}
                      aria-label={priorityState(row.priority).label}>{priorities[row.priority]}</span>
                    {#if row.project_name}<span class="truncate">{row.project_name}</span>{/if}
                    {#if row.waiting_who}<span class="truncate state-label wait">等{row.waiting_who}回复</span>{/if}
                    <time datetime={row.due_at ?? row.created_at} class:overdue={!!row.due_at && progress.overdue}
                      title={row.due_at ? '截止时间 · 创建于 ' + shortTime(row.created_at, true) : '创建时间'}>
                      {#if row.due_at}截止 {shortTime(row.due_at, true)}{progress.overdue ? ' · 已逾期' : ''}{:else}{shortTime(row.created_at)} 创建{/if}
                    </time>
                  </span>
                {/if}
              </button>
            </li>
          {/each}
        </ul>
      {/if}
      {#if listError}
        <Failure error={listError} page={!rows.length} onfix={() => load(appendFailed)} />
      {:else if loading && !rows.length}
        <div class="skeleton" role="status" aria-label="正在读取{label}"><div></div><div></div><div></div></div>
      {:else if cursor}
        <button class="text-button more" disabled={loading} onclick={() => load(true)}>加载更多</button>
      {:else if !rows.length}
        <div class="empty">
          {@html icons[kind]}
          <h2>{filtered ? '暂无符合条件的' + label : '还没有' + label}</h2>
          <p>{filtered ? '切换筛选条件查看其他' + label + '。' : '可在这里新建，也可从收件箱转换。'}</p>
          {#if filtered}
            <button class="secondary" onclick={resetFilters}>清空筛选</button>
          {/if}
        </div>
      {/if}
    </div>
  </section>
  <section class="detail" bind:this={pane} tabindex="-1" aria-label="事项详情">
    {#if creating}
      <div class="toolbar"><button class="text-button back" onclick={back}>返回{label}</button></div>
      <div class="sheet">
        <h1>新建{label}</h1>
        <ItemForm {kind} bind:busy bind:dirty oncancel={back} onsaved={created} />
      </div>
    {:else if item}
      {#key detailKey}
        <ItemDetail bind:this={detail} {item} bind:busy bind:editing bind:dirty onback={back} onchange={changed}
          {preferences} {onreview} {onsettings} handwrite={manual} />
      {/key}
    {:else if detailError}
      <div class="toolbar"><button class="back text-button" onclick={back}>返回{label}</button></div>
      <Failure page error={detailError} onfix={fixDetail} />
    {:else if !selected}
      <div class="empty">
        {@html icons[kind]}<h2>选择一条{label}</h2>
        <p>{kind === 'todo' ? '查看原文和处理进度。' : '查看原文、处理进度和交付物。'}</p>
      </div>
    {/if}
  </section>
</div>

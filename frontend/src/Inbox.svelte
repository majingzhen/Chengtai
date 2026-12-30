<script lang="ts">
  import { onMount, tick } from 'svelte'
  import { categories, getMessage, getSources, listMessages, markRead, type Detail, type Filter, type Receipt,
    type Summary, type Plugin, type Source } from './api'
  import { asError, channelName, collapseRow, listKeys, messageState, shortTime, toast, withoutLabel } from './display'
  import { icons } from './icons'
  import Composer from './Composer.svelte'
  import EmptyInbox from './EmptyInbox.svelte'
  import MessageDetail from './MessageDetail.svelte'
  import Failure from './failure.svelte'

  let { unread = $bindable(), plugins = $bindable(), onsettings, onitem, onchanged, onwriting }: {
    unread: number | null
    plugins: Plugin[]
    onsettings: () => void
    onitem: (item: NonNullable<Detail['item']>) => void
    onchanged: () => void
    onwriting: (preferences: string[]) => void
  } = $props()
  const options = { all: '全部', pending: '待确认', ...categories }
  const filters: Record<Filter, string> = { all: '全部涉密状态', ordinary: '普通', sensitive: '涉密' }
  let filter = $state<Filter>('all')
  let category = $state('all')
  let digestFilter = $state('')
  let source = $state('')
  let sources = $state<Source[]>([])
  const origin = $derived(sources.find(row => row.id === source))
  let pending = $state<number | null>(null)
  let unreadOnly = $state(false)
  let readError = $state<Error | null>(null)
  const reading = new Set<string>()
  let messages = $state<Summary[]>([])
  let cursor = $state<string | null>(null)
  let loading = $state(true)
  let listError = $state<Error | null>(null)
  let retryAppend = false
  let selected = $state<string | null>(null)
  let detail = $state<Detail | null>(null)
  let detailError = $state<Error | null>(null)
  let notice = $state('')
  let saving = $state(false)
  let composing = $state(false)
  let editing = $state(false)
  let hasDraft = $state(false)
  let open = $state(false)
  let composer: Composer
  let messageDetail = $state<MessageDetail>()
  let listPane: HTMLDivElement
  let contentPane: HTMLElement
  let listRequest = 0
  let detailRequest = 0
  const notify = toast()

  onMount(() => {
    void loadSources()
    void loadList()
    const id = location.hash.slice(1)
    if (/^[a-f0-9-]{36}$/i.test(id)) void openMessage(id)
    const timer = setInterval(() => {
      if (!loading && !editing && !saving && sources.some(row => row.enabled)) void loadList()
    }, 30000)
    return () => clearInterval(timer)
  })

  export function refresh() {
    void loadSources()
    void loadList()
    if (selected && !editing && !saving) void openMessage(selected, 'refresh')
  }

  async function loadSources() {
    try {
      const data = await getSources()
      plugins = data.plugins.map((plugin) => ({ ...plugin,
        configured: data.sources.some((source) => source.plugin === plugin.id && source.enabled),
      }))
      sources = data.sources
    } catch (cause) {
      listError = asError(cause)
    }
  }

  async function loadList(append = false) {
    const current = ++listRequest
    loading = true
    listError = null
    try {
      const query = category === 'all' ? '' : category
      const fetchPage = (after: string | null) => listMessages(filter, after, query, origin?.plugin ?? source,
        unreadOnly, origin?.account_id, undefined, digestFilter)
      const result = await fetchPage(append ? cursor : null)
      if (current !== listRequest) return
      const entries = append ? [...messages, ...result.items] : result.items
      let next = result.next_cursor
      while (!append && next && entries.length < messages.length) {
        const page = await fetchPage(next)
        if (current !== listRequest) return
        entries.push(...page.items)
        next = page.next_cursor
      }
      if (!append && selected && !entries.some((entry) => entry.id === selected)) {
        await collapseRow(listPane, selected)
        if (current !== listRequest) return
      }
      messages = entries
      cursor = next
      if (!append) {
        const [unreadPage, pendingPage] = await Promise.all([
          listMessages('all', null, '', '', true), listMessages('all', null, 'pending'),
        ])
        if (current !== listRequest) return
        unread = unreadPage.total
        pending = pendingPage.total
      }
    } catch (cause) {
      if (current !== listRequest) return
      retryAppend = append
      listError = asError(cause)
    } finally {
      if (current === listRequest) loading = false
    }
  }

  function allowLeave() {
    return !saving && (!editing || window.confirm('放弃未保存的修改？'))
  }

  export function fromDigest(value: string) {
    choose('all', value === 'sensitive' ? 'sensitive' : 'all', '', false, value)
  }

  function choose(next: string, sensitivity = filter, origin = source, onlyUnread = unreadOnly, extra = digestFilter) {
    if (!allowLeave()) return
    digestFilter = extra === 'sensitive' && sensitivity !== 'sensitive' ? '' : extra
    category = next
    filter = sensitivity
    source = origin
    unreadOnly = onlyUnread
    messages = []
    cursor = null
    listPane.scrollTop = 0
    closeDetail()
    void loadList()
  }

  function closeDetail() {
    editing = false
    detailRequest++
    history.replaceState(null, '', location.pathname)
    selected = null
    detail = null
    detailError = null
    readError = null
    open = false
    contentPane.scrollTop = 0
  }

  export async function show(id: string) {
    if (!allowLeave()) return
    composing = false
    editing = false
    open = true
    await openMessage(id, 'user')
  }

  export async function compose(example = false) {
    if (saving || (editing && !allowLeave())) return
    if (editing) messageDetail?.cancel()
    open = false
    composing = true
    await tick()
    if (example && !hasDraft) composer.sample()
    else composer.focus()
  }

  async function back() {
    if (!allowLeave()) return
    if (editing) messageDetail?.cancel()
    open = false
    await tick()
    listPane.querySelector<HTMLButtonElement>('[aria-current="true"]')?.focus({ preventScroll: true })
  }

  export function escape() {
    if (saving) return
    if (composing) composing = false
    else if (editing) messageDetail?.cancel()
    else if (window.matchMedia('(width < 1200px)').matches) void back()
  }

  async function viewed(id: string) {
    if (detail?.id !== id || detail.read || reading.has(id) || !contentPane.getClientRects().length) return
    reading.add(id)
    readError = null
    try {
      await markRead(id)
      if (detail?.id === id) detail.read = true
      void loadList()
    } catch (cause) {
      if (selected === id) readError = asError(cause)
    } finally {
      reading.delete(id)
    }
  }

  async function openMessage(id: string, mode: 'auto' | 'user' | 'refresh' = 'auto') {
    const keepView = mode === 'refresh'
    const current = ++detailRequest
    if (!keepView) {
      history.replaceState(null, '', '#' + id)
      selected = id
      open = true
      editing = false
      composing = false
      contentPane.scrollTop = 0
      detail = null
      readError = null
    }
    detailError = null
    try {
      const result = await getMessage(id)
      if (current !== detailRequest || (keepView && editing)) return
      detail = result
      if (!result.sensitive && result.item?.kind === 'task') onwriting(result.writing_preferences)
      await tick()
      if (current !== detailRequest || keepView) return
      contentPane.focus({ preventScroll: true })
      if (mode === 'user' && !result.sensitive) void viewed(id)
      return result
    } catch (cause) {
      if (current !== detailRequest || (keepView && editing)) return
      detail = null
      detailError = asError(cause)
    }
  }

  function saved(receipt: Receipt) {
    digestFilter = ''
    filter = 'all'
    category = 'all'
    source = ''
    unreadOnly = false
    cursor = null
    messages = []
    listPane.scrollTop = 0
    void loadList()
    void openMessage(receipt.id)
    notify(receipt.replayed ? '这条消息已保存，已定位到原记录。' : '已存入收件箱', (text) => notice = text)
    onchanged()
  }

  async function changed(id: string, confirmation: string, openItem: boolean) {
    if (selected !== id) return
    void loadList()
    notify(confirmation, (text) => notice = text)
    onchanged()
    const fresh = await openMessage(id)
    if (openItem && fresh?.item) onitem(fresh.item)
  }

  function fixDetail(action: string) {
    if (action === 'refresh_list') {
      closeDetail()
      void loadList()
    } else if (selected) void openMessage(selected)
  }
</script>

<div class="workspace" class:open>
  <section class="list-pane" aria-label="收件箱列表">
    <header class="toolbar">
      <div class="row"><h2>收件箱</h2>
        {#if pending}<span class="muted" title="待确认">待确认 {pending}</span>{/if}
      </div>
      <div class="row">
        <button class="text-button" disabled={loading || saving} onclick={refresh}>刷新</button>
        {#if composing}
          <button class="icon-button" title="收起粘贴区" aria-label="收起粘贴区" disabled={saving} onclick={() => composing = false}>{@html icons.close}</button>
        {:else}
          <button class="text-button" disabled={saving} onclick={() => compose()}>{@html icons.paste}{hasDraft ? '继续粘贴' : '粘贴'}</button>
        {/if}
      </div>
    </header>
    <div class="composer" class:expanded={composing} inert={!composing}>
      <div><Composer bind:this={composer} bind:busy={saving} bind:hasDraft onsaved={saved} /></div>
    </div>
    <div class="filters stack">
      <nav class="segments" aria-label="按分诊筛选">
        {#each Object.entries(options) as [value, label]}
          <button aria-pressed={category === value} disabled={saving} onclick={() => choose(value)}>{label}</button>
        {/each}
      </nav>
      <div class="row">
        <button class="unread-filter" aria-pressed={unreadOnly} disabled={saving}
          onclick={() => choose(category, filter, source, !unreadOnly)}>未读</button>
        {#if digestFilter && digestFilter !== 'sensitive'}
          <button class="text-button" onclick={() => choose(category, filter, source, unreadOnly, '')}>
            {({bulk:'通知类',omitted:'未纳入',discarded:'依据待核对',aside:'无新内容',other:'其他方向'} as Record<string,string>)[digestFilter]} · 清除
          </button>
        {/if}
        {#if sources.length + plugins.filter(p => p.builtin).length >= 2}
          <select aria-label="按来源筛选" disabled={saving} value={source} onchange={(event) => {
            choose(category, filter, event.currentTarget.value)
            event.currentTarget.value = source
          }}>
            <option value="">全部来源</option>
            {#each plugins.filter(p => p.builtin) as plugin}<option value={plugin.id}>{plugin.name}</option>{/each}
            {#each sources as row}
              <option value={row.id}>{plugins.find(p => p.id === row.plugin)?.name ?? row.plugin} · {row.account_id}</option>
            {/each}
          </select>
        {/if}
        <select aria-label="按涉密筛选" disabled={saving} value={filter} onchange={(event) => {
          choose(category, event.currentTarget.value as Filter)
          event.currentTarget.value = filter
        }}>
          {#each Object.entries(filters) as [value, label]}<option {value}>{label}</option>{/each}
        </select>
      </div>
    </div>
    <span hidden id="message-read">已读</span>
    <span hidden id="message-unread">未读</span>
    <div class="scroll" bind:this={listPane} aria-busy={loading}>
      {#if messages.length}
        <ul class="entries">
          {#each messages as message (message.id)}
            <li data-id={message.id}>
              <button class="entry" onkeydown={listKeys} aria-current={selected === message.id} disabled={saving}
                aria-describedby={message.sensitive ? undefined : message.read ? 'message-read' : 'message-unread'}
                onclick={() => allowLeave() && openMessage(message.id, 'user')}>
                {#if message.sensitive}
                  <span class="summary sensitive">涉密内容</span>
                  <span class="metadata muted">
                    <span class="channel">{channelName(message.source, plugins)}</span>
                  </span>
                {:else}
                  {@const triage = messageState(message.category, message.item_status)}
                  <span class="dot {triage.tone}" aria-hidden="true"></span>
                  <span class="summary message-summary" class:unread={!message.read}>
                    <span class="truncate">{withoutLabel(message.summary)}</span>
                    <time class="muted" datetime={message.msg_time}>{shortTime(message.msg_time)}</time>
                  </span>
                  <span class="metadata muted">
                    <span class="channel">{channelName(message.source, plugins)}</span>
                    <span class="truncate">{[message.sender, message.chat_name].filter(Boolean).join(' · ')}</span>
                    <span class="state-label {triage.tone}">{triage.label}</span>
                  </span>
                {/if}
              </button>
            </li>
          {/each}
        </ul>
      {/if}
      {#if listError}
        <Failure error={listError} page={!messages.length} onfix={() => loadList(retryAppend)} />
      {:else if loading && !messages.length}
        <div class="skeleton" role="status" aria-label="正在读取消息"><div></div><div></div><div></div></div>
      {:else if cursor}
        <button class="text-button more" disabled={loading} onclick={() => loadList(true)}>加载更多</button>
      {:else if !messages.length}
        <EmptyInbox filtered={unreadOnly || filter !== 'all' || category !== 'all' || !!source || !!digestFilter}
          onreset={() => choose('all', 'all', '', false, '')} />
      {/if}
    </div>
  </section>
  <section class="detail" bind:this={contentPane} tabindex="-1" aria-label="消息详情">
    {#if detail}
      {#key detail}
        {#if readError}
          <Failure error={readError} onfix={(action) => {
            if (action === 'refresh_list') fixDetail(action)
            else if (detail) void viewed(detail.id)
          }} />
        {/if}
        <MessageDetail bind:this={messageDetail} message={detail} bind:busy={saving} bind:editing {composing}
          plugin={plugins.find(p => p.id === detail?.source)}
          onopen={(id) => { if (allowLeave()) void openMessage(id, 'user') }}
          onread={viewed} {onsettings} {onitem} onback={back} onchange={changed} />
      {/key}
    {:else if detailError}
      <div class="toolbar"><button class="back text-button" onclick={back}>返回收件箱</button></div>
      <Failure error={detailError} page onfix={fixDetail} />
    {:else if !selected}
      <div class="empty">
        {@html icons.paste}
        <h2>{messages.length ? '选择一条消息' : '粘贴消息'}</h2>
        <p>{messages.length ? '查看原文、分诊依据和关联事项。' : '粘贴后可以写回复、转为待办或转为任务。'}</p>
        {#if !composing}<button class="secondary" onclick={() => compose()}>粘贴消息</button>{/if}
      </div>
    {/if}
  </section>
</div>
{#if notice}<div class="toast" role="status">{notice}</div>{/if}

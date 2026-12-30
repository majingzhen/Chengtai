<script lang="ts">
  import { onMount, tick } from 'svelte'
  import Refresh from '@lucide/svelte/icons/refresh-cw'
  import { acceptSuggestion, dismissSuggestion, getMessage, kinds, markRead, originals, readDigest, refreshDigest,
    type DailyDigest, type Detail, type DigestEntry, type ItemKind, type Learning, type Plugin } from './api'
  import { asError, channelName, destination, shortTime, triageState } from './display'
  import { icons } from './icons'
  import Failure from './failure.svelte'
  import LearningChoice from './learning_choice.svelte'
  import MessageBody from './MessageBody.svelte'

  let { batchSource, plugins, onsettings, onitem, onchanged, oninbox, onpaste, ondate, hasMore = false }: {
    batchSource?: Plugin
    plugins: Plugin[]
    onsettings: (group: '模型' | '消息来源') => void
    onitem: (kind: ItemKind, id: string) => void
    onchanged: () => void
    oninbox: (filter: string) => void
    onpaste: (example: boolean) => void
    ondate: (firstUse: boolean) => void
    hasMore?: boolean
  } = $props()
  let data = $state<DailyDigest>()
  let loading = $state(false)
  let busy = $state(false)
  let error = $state<Error | null>(null)
  let actionError = $state<Error | null>(null)
  let current = $state<DigestEntry>()
  let action = $state<ItemKind | 'ignore' | 'read'>('read')
  let messages = $state<Awaited<ReturnType<typeof originals>>>([])
  let anchor = $state<Detail>()
  let title = $state('')
  let due = $state('')
  let choice = $state<Learning>({learn:'once'})
  let invalid = $state(false)
  let panel: HTMLElement
  let reader: HTMLDialogElement
  let pageIndex = $state(0)
  let availableHeight = $state(0)
  let info = $state(false)
  let created = $state<{id:string, kind:ItemKind}>()
  let notice = $state('')
  let timer: ReturnType<typeof setTimeout>
  let disposed = false
  const running = $derived(data?.task?.state === 'queued' || data?.task?.state === 'running')
  const needs = $derived(data?.entries.filter(row => row.needs_you) ?? [])
  const news = $derived(data?.entries.filter(row => !row.needs_you) ?? [])
  // 一条待处理建议占一页。普通来信的页容量由去掉标题和页脚后的空间决定。
  const rowHeight = 48
  const perPage = $derived(Math.max(1, Math.floor(availableHeight / rowHeight)))
  const pageCount = $derived(needs.length + Math.ceil(news.length / perPage))
  const page = $derived(Math.max(0, Math.min(pageIndex, pageCount - 1)))
  const suggestion = $derived(needs[page])
  const offset = $derived(Math.max(0, page - needs.length) * perPage)
  const visibleNews = $derived(news.slice(offset, offset + perPage))
  const counts = $derived(data?.counts)
  const model = $derived(data?.endpoint
    ? data.endpoint.name + ' · ' + destination(data.endpoint) + ' · 覆盖 ' + data.counts.threads + ' 个会话'
    : '未配置汇总模型')
  const exclusions = $derived(counts ? [
    {label: [batchSource?.bulk_label ?? '通知类来信', counts.bulk, batchSource?.bulk_unit ?? '条'].join(' '),
      value: counts.bulk, filter: 'bulk'},
    {label: '涉密内容 ' + counts.sensitive + ' 条', value: counts.sensitive, filter: 'sensitive'},
    {label: '有 ' + counts.discarded + ' 条因依据对不上被丢弃', value: counts.discarded, filter: 'discarded'},
    {label: '未纳入 ' + counts.omitted + ' 个会话', value: counts.omitted, filter: 'omitted'},
    {label: '无新内容 ' + counts.aside + ' 条', value: counts.aside, filter: 'aside'},
    {label: '其他方向 ' + counts.other + ' 条', value: counts.other, filter: 'other'},
  ].filter(item => item.value) : [])

  onMount(() => {
    void load()
    return () => { disposed = true; clearTimeout(timer) }
  })

  async function load(generate = false) {
    if (loading || disposed) return
    clearTimeout(timer)
    loading = true
    error = null
    try {
      if (generate) {
        await refreshDigest()
        pageIndex = 0
        notice = ''
      }
      const previous = running
      const next = await readDigest()
      if (data?.day !== next.day || data?.mode !== next.mode) pageIndex = 0
      data = next
      pageIndex = page
      ondate(data.first_use === true)
      if (previous && !running) onchanged()
    } catch (cause) {
      error = asError(cause)
      if (!data) ondate(false)
    }
    finally {
      loading = false
      if (!disposed) timer = setTimeout(() => { if (!current && !info) void load() }, running ? 500 : 30000)
    }
  }

  function turn(delta: number) {
    if (busy || page + delta < 0 || page + delta >= pageCount) return
    if (document.activeElement?.closest('.digest-body')) {
      panel.querySelectorAll<HTMLButtonElement>('.pager button')[delta > 0 ? 1 : 0]?.focus({ preventScroll: true })
    }
    pageIndex = page + delta
    notice = ''
  }

  function keydown(event: KeyboardEvent) {
    if (reader.open || event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey ||
      !panel.parentElement?.contains(document.activeElement) || pageCount < 2) return
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    turn(event.key === 'ArrowLeft' ? -1 : 1)
  }

  function cancel() {
    if (busy) return
    reader.close()
    info = false
    current = undefined
    messages = []
    actionError = null
    void load()
  }

  function showInfo() {
    info = true
    reader.showModal()
  }

  function headline(row: DigestEntry) {
    return [row.headline, row.ask !== row.headline ? row.ask : ''].filter(Boolean).join(' · ')
  }

  function byline(row: DigestEntry) {
    return [channelName(row.source, plugins), row.sender, row.chat_name === row.sender ? '' : row.chat_name,
      row.msg_time ? shortTime(row.msg_time) : '', row.needs_you ? row.due_text || '没提期限' : ''].filter(Boolean).join(' · ')
  }

  function readWhenVisible(node: HTMLElement, message: typeof messages[number]) {
    if (message.read || message.sensitive) return
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting || !node.isConnected || disposed) return
      observer.disconnect()
      void markRead(message.id).then(() => onchanged()).catch(cause => {
        if (node.isConnected) actionError = asError(cause)
      })
    })
    observer.observe(node)
    return { destroy: () => observer.disconnect() }
  }

  async function open(row: DigestEntry, mode: typeof action) {
    if (busy) return
    current = row
    action = mode
    actionError = null
    notice = ''
    created = undefined
    messages = []
    anchor = undefined
    title = row.headline ?? ''
    due = ''
    busy = true
    await tick()
    if (disposed) return
    if (!reader.open) reader.showModal()
    reader.scrollTop = 0
    try {
      if (mode === 'read') messages = await originals(row)
      if (mode === 'ignore') {
        anchor = row.anchor_message_id ? await getMessage(row.anchor_message_id) : undefined
        choice = {learn:'once', scope:'chat', term:anchor?.suggested_term}
      }
    } catch (cause) { actionError = asError(cause) }
    finally { busy = false }
    await tick()
    if (mode === 'todo' || mode === 'task') reader.querySelector('input')?.focus()
  }

  async function decide() {
    if (busy || !current?.suggestion_id || action === 'read') return
    busy = true
    actionError = null
    try {
      if (action === 'ignore') {
        const result = await dismissSuggestion(current.suggestion_id, choice)
        notice = result.learning === 'pending' ? '已忽略，偏好等待同步' : '已忽略'
      } else {
        const result = await acceptSuggestion(current.suggestion_id, action, title.trim(), due ? new Date(due).toISOString() : null)
        created = {kind:action, id:result.item_id}
        notice = '已创建' + kinds[action]
      }
      reader.close()
      current = undefined
      messages = []
      onchanged()
      await load()
    } catch (cause) { actionError = asError(cause) }
    finally { busy = false }
  }
</script>

<svelte:window onkeydown={keydown} />

{#snippet suggestionActions(row: DigestEntry)}
  <div class="digest-actions">
    <button class="secondary" disabled={busy} onclick={() => open(row, 'todo')}>转为待办</button>
    <button class="secondary" disabled={busy} onclick={() => open(row, 'task')}>转为任务</button>
    <button class="secondary" disabled={busy} onclick={() => open(row, 'ignore')}>忽略</button>
  </div>
{/snippet}

<section class="digest" aria-label="简报" bind:this={panel}>
  <header>
    <h2>简报</h2>
    {#if pageCount > 1}
      <div class="pager" role="group" aria-label="简报翻页">
        <button aria-label="上一页" aria-disabled={page === 0} onclick={() => turn(-1)}>{@html icons.previous}</button>
        <span aria-live="polite" aria-atomic="true">{page + 1} / {pageCount}</span>
        <button aria-label="下一页" aria-disabled={page === pageCount - 1} onclick={() => turn(1)}>{@html icons.next}</button>
      </div>
    {/if}
    <button class="refresh" disabled={loading || running || busy} onclick={() => load(!error)}>
      <Refresh aria-hidden="true" />{data?.task?.failure || error ? '重试' : '刷新'}
    </button>
  </header>
  <div class="digest-meta muted">
    {#if error || data?.task?.failure}
      {@const message = error?.message ?? data?.task?.failure?.message}
      <button class="truncate failure" title={message} aria-haspopup="dialog" onclick={showInfo}>{message}</button>
    {:else if data}
      <button class="truncate" title={model} aria-haspopup="dialog" onclick={showInfo}>{model}</button>
      {#if running}<span role="status">正在生成…</span>
      {:else if !data.endpoint}<button class="configure" onclick={() => onsettings('模型')}>去设置</button>
      {:else if data.finished_at}<span>{shortTime(data.finished_at)} 更新</span>{/if}
    {:else}<span role="status">正在读取…</span>{/if}
  </div>
  {#if data?.entries.length}
    <h3 class="section-title">{suggestion ? '在等你' : data.mode === 'list' ? '今天的来信' : '知道就行'}
      <span>{suggestion ? needs.length : news.length}</span>
    </h3>
  {/if}
  <div class="digest-body" class:short={availableHeight < 145} class:small={availableHeight < 122} class:roomy={availableHeight >= 168}
    style:--digest-row={rowHeight + 'px'} bind:clientHeight={availableHeight}>
    {#if suggestion}
      <button class="suggestion" aria-haspopup="dialog" onclick={() => open(suggestion, 'read')}>
        <strong title={headline(suggestion)}>{headline(suggestion)}</strong>
        <span class="muted truncate" title={byline(suggestion)}>{byline(suggestion)}</span>
        <span class="quotation" title={suggestion.quote}>「{suggestion.quote}」</span>
      </button>
      {#if suggestion.suggestion_id && !current}{@render suggestionActions(suggestion)}{/if}
    {:else if data && news.length}
      {#each visibleNews as row (row.thread)}
        {@const listing = data.mode === 'list'}
        {@const titleText = listing ? (row.chat_name ?? '未命名会话') + ' · ' + (row.sender ?? '未知发送者') : row.headline}
        {@const description = (listing ? [row.count + ' 条', triageState(row.category).label] : [row.sender, row.chat_name]).filter(Boolean).join(' · ')}
        <button class="digest-line" aria-haspopup="dialog" title={titleText} onclick={() => open(row, 'read')}>
          <span class="truncate">{titleText}</span>
          <span class="muted">{row.msg_time ? shortTime(row.msg_time) : ''}</span>
          <span class="truncate muted">{channelName(row.source, plugins)} · {description}</span>
        </button>
      {/each}
    {:else if error || data?.task?.failure}
      <div class="digest-empty"><strong>简报更新失败</strong><button class="secondary" onclick={showInfo}>查看原因</button></div>
    {:else if data && !running}
      <div class="digest-empty">
        {@html icons.today}
        <strong>{hasMore || exclusions.length ? '今天没有新的来信' : data.endpoint && !data.finished_at ? '还没有简报' : '今天的事项已处理'}</strong>
        {#if !hasMore && !exclusions.length}
          <p class="muted">有新消息或事项到期时会出现在这里。</p>
          <button class="secondary" onclick={() => onpaste(false)}>粘贴一条消息</button>
        {/if}
      </div>
    {:else if running}
      <div class="digest-empty">正在整理今天的来信…</div>
    {/if}
  </div>
  {#if exclusions.length}
    <div class="digest-foot">
      <button class="truncate" title={exclusions[0].label} onclick={() => oninbox(exclusions[0].filter)}>{exclusions[0].label}</button>
      {#if exclusions.length > 1}
        <button class="secondary" onclick={showInfo}>另 {exclusions.length - 1} 类</button>
      {/if}
      <button class="secondary" onclick={() => oninbox(exclusions[0].filter)}>去收件箱</button>
    </div>
  {/if}
</section>

<dialog class="digest-reader" bind:this={reader} aria-labelledby="digest-title" oncancel={(event) => { event.preventDefault(); cancel() }}>
  <div class="block">
    <div class="between">
      <h2 id="digest-title">{info ? '简报详情' : action === 'read' ? '来信原文' : action === 'ignore' ? '忽略建议' : '转为' + kinds[action]}</h2>
      <button type="button" class="icon-button" aria-label="关闭" disabled={busy} onclick={cancel}>{@html icons.close}</button>
    </div>
    {#if info}
      <p>{model}</p>
      {#if error}<Failure {error} busy={loading} onfix={cancel} />
      {:else if data?.task?.failure}<p class="banner" role="alert">{data.task.failure.message}</p>{/if}
      {#if exclusions.length}
        <h3 class="section-title">在收件箱中查看</h3>
        {#each exclusions as entry}
          <button class="between" onclick={() => { reader.close(); oninbox(entry.filter) }}>{entry.label}{@html icons.next}</button>
        {/each}
      {/if}
    {:else if current}
      {@const row = current}
      {#if row.headline}<strong>{headline(row)}</strong>{/if}
      <p class="muted">{byline(row)}</p>
      {#if row.quote}<p class="quotation">「{row.quote}」</p>{/if}
      {#if action === 'read'}
        {#if row.suggestion_id}{@render suggestionActions(row)}{/if}
        {#each messages as message (message.id)}
          <div class="stack">
            <span class="muted">{message.sender ?? message.chat_name} · {shortTime(message.msg_time)}</span>
            <div use:readWhenVisible={message}><MessageBody content={message.content} html={message.html} attachments={message.attachments} /></div>
          </div>
        {:else}
          {#if !actionError}<p class="muted">{busy ? '正在读取…' : '没有可显示的原文。'}</p>{/if}
        {/each}
      {:else if action === 'ignore'}
        {#if !row.anchor_message_id || anchor}
          <LearningChoice bind:choice bind:invalid {busy} content={anchor?.content} category="info" hasSource={!!anchor} />
          <div class="actions">
            <button class="secondary" disabled={busy} onclick={cancel}>取消</button>
            <button class="primary" disabled={busy || invalid} onclick={decide}>确认忽略</button>
          </div>
        {/if}
      {:else}
        <form class="block" onsubmit={(event) => { event.preventDefault(); void decide() }}>
          <label>事项标题<input bind:value={title} required disabled={busy} /></label>
          <label>截止时间<input aria-label="截止时间" type="datetime-local" bind:value={due} disabled={busy} /></label>
          <div class="actions">
            <button type="button" class="secondary" disabled={busy} onclick={cancel}>取消</button>
            <button class="primary" disabled={busy || !title.trim()}>创建</button>
          </div>
        </form>
      {/if}
      {#if actionError}<Failure error={actionError} {busy} onfix={cancel} />{/if}
    {/if}
  </div>
</dialog>
{#if notice}
  <div class="toast row" role="status">{notice}
    {#if created}<button onclick={() => created && onitem(created.kind, created.id)}>打开</button>{/if}
    <button aria-label="关闭提示" onclick={() => notice = ''}>{@html icons.close}</button>
  </div>
{/if}

<style>
  .digest {
    display: flex;
    flex-direction: column;
    height: clamp(276px, 35dvh, 380px);
    min-width: 0;
    background: var(--card-bg);
    border: var(--line-width) solid var(--card-edge);
    border-radius: var(--radius-3xl);
    box-shadow: var(--shadow-card);
    padding: var(--sp-4) var(--sp-5);
    gap: var(--sp-2);
    backdrop-filter: blur(var(--blur)) saturate(150%);
    -webkit-backdrop-filter: blur(var(--blur)) saturate(150%);
  }
  .digest > header, .digest-meta, .pager, .digest-actions, .digest-foot {
    display: flex;
    align-items: center;
    gap: var(--sp-2);
    flex: none;
  }
  h2 { font-size: var(--fs-lg); font-weight: var(--fw-bold); letter-spacing: var(--tracking); }
  header h2 { margin-right: auto; }
  .refresh, .pager button, .digest .secondary, .digest-actions button {
    font-size: var(--fs-label);
    font-weight: var(--fw-medium);
    min-height: var(--pill);
    height: auto;
    padding: var(--sp-1) var(--sp-3);
    border-radius: var(--radius-sm);
    border: var(--line-width) solid var(--button-edge);
    background: var(--button-bg);
    box-shadow: none;
  }
  .refresh { gap: var(--sp-1); }
  .refresh :global(svg) { width: var(--fs-ui); height: var(--fs-ui); color: inherit; }
  .pager { font-size: var(--fs-label); color: var(--text-2); }
  .pager button { width: var(--pill); padding: 0; }
  .pager button[aria-disabled='true'] { opacity: 0.45; cursor: default; }
  .pager button[aria-disabled='false']:hover, .refresh:hover:enabled, .secondary:hover:enabled {
    background: var(--accent-tint);
    border-color: var(--accent-line);
    color: var(--accent-ink);
  }
  .digest-meta { justify-content: space-between; }
  .digest-meta button, .digest-foot .truncate { display: block; flex-shrink: 1; font-size: var(--fs-note); color: var(--text-2); text-align: left; }
  .digest-meta .failure { color: var(--status-bad); }
  .digest-meta span, .digest-meta .configure { flex: none; }
  .digest-meta .configure { color: var(--accent-ink); font-weight: var(--fw-semibold); }
  .digest-meta button:hover, .digest-foot .truncate:hover { text-decoration: underline; }
  .digest-body { flex: 1; min-height: 0; display: flex; flex-direction: column; }
  .section-title { padding-block-start: var(--sp-2); border-top: var(--line-width) solid var(--line); }
  .digest-empty { display: flex; flex-direction: column; gap: var(--sp-2); align-items: center; justify-content: center; height: 100%; text-align: center; }
  .digest-empty :global(svg) {
    width: var(--sp-6);
    height: var(--sp-6);
    color: var(--text-3);
  }
  .digest-empty strong { font-size: var(--fs-base); }
  .digest-empty .secondary { margin-top: var(--sp-1); }
  .digest-line, .suggestion {
    width: 100%;
    padding-inline: var(--sp-1);
    text-align: left;
    justify-content: start;
    align-items: start;
    border-radius: var(--radius-sm);
    overflow-wrap: anywhere;
  }
  .digest-line {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-content: center;
    align-items: center;
    gap: 0 var(--sp-2);
    height: var(--digest-row);
  }
  .digest-line + .digest-line { border-top: var(--line-width) solid var(--hairline); border-start-start-radius: 0; border-start-end-radius: 0; }
  .digest-line span:last-child { grid-column: 1 / -1; }
  .suggestion { display: flex; flex-direction: column; flex: 1; gap: var(--sp-1); }
  .suggestion strong, .suggestion .quotation { display: -webkit-box; line-clamp: 2; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; line-height: var(--control); }
  .suggestion strong { font-size: var(--fs-sm); }
  .suggestion .truncate { max-width: 100%; }
  .suggestion .quotation { font-size: var(--fs-label); }
  .roomy .suggestion { gap: var(--sp-2); padding-block-start: var(--sp-1); }
  .roomy .suggestion strong { font-size: var(--fs-md); }
  .roomy .suggestion .quotation {
    font-size: var(--fs-ui);
    border-inline-start: var(--ring) solid var(--accent-line);
    padding-inline-start: var(--sp-2);
  }
  .small .suggestion strong, .short .suggestion .quotation { line-clamp: 1; -webkit-line-clamp: 1; }
  .digest-actions { justify-content: flex-start; }
  .digest-actions button:first-child { color: var(--accent-ink); border-color: var(--accent-line); background: var(--accent-tint); }
  .digest-foot { border-top: var(--line-width) solid var(--line); padding-top: var(--sp-2); }
  .digest-foot .truncate { margin-right: auto; }
  .digest-reader { width: min(var(--measure), 94vw); max-height: 85dvh; overflow-wrap: anywhere; }
  .digest-reader .block { gap: var(--sp-3); }
  .digest-reader button.between { padding: var(--sp-2); }
  .digest-reader .digest-actions { flex-wrap: wrap; }
  .toast button :global(svg) { color: inherit; }
  @media (width < 1200px) { .digest { height: calc(var(--row) * 5); } }
  @container (width < 380px) {
    .digest { padding-inline: var(--sp-4); }
    .digest-actions button, .digest-foot .secondary { padding-inline: var(--sp-2); }
  }
  @container (width < 305px) {
    .digest { padding-inline: var(--sp-3); }
    .digest > header, .pager, .digest-actions, .digest-foot { gap: var(--sp-1); }
    .digest h2 { font-size: var(--fs-md); }
    .refresh, .digest .digest-actions button, .digest .digest-foot .secondary { padding-inline: var(--sp-1); }
    .pager { font-size: var(--fs-note); }
    .refresh :global(svg) { display: none; }
  }
  @container (width < 250px) {
    .pager button { width: var(--sp-5); }
    .digest .digest-actions button { flex: 1 1 auto; font-size: var(--fs-note); }
  }
</style>

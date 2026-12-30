<script lang="ts">
  import { onMount } from 'svelte'
  import { kinds, searchContent, type Plugin, type SearchResult } from './api'
  import { asError, channelName, itemState, messageState, shortTime, withoutLabel } from './display'
  import Failure from './failure.svelte'
  import { icons } from './icons'

  let { plugins, onmessage, onitem }: {
    plugins: Plugin[]
    onmessage: (id: string) => void
    onitem: (kind: 'todo' | 'task', id: string) => void
  } = $props()
  let query = $state('')
  const match = $derived(new RegExp('(' + query.replace(/[.*+?^{}$()|[\]\\]/g, '\\$&') + ')', 'iu'))
  let results = $state<SearchResult[]>([])
  let total = $state(0)
  let cursor = $state<string | null>(null)
  let loading = $state(false)
  let searched = $state(false)
  let error = $state<Error | null>(null)
  let request = 0
  let disposed = false

  onMount(() => () => { disposed = true })

  export async function run(value: string) {
    const next = value.trim()
    if (!next) return
    query = next
    searched = true
    results = []
    total = 0
    cursor = null
    error = null
    await load(null, true)
  }

  async function load(after: string | null, fresh = false) {
    const current = fresh ? ++request : request
    loading = true
    error = null
    try {
      const page = await searchContent(query, after)
      if (current !== request || disposed) return
      results = fresh ? page.items : [...results, ...page.items]
      total = page.total
      cursor = page.next_cursor
    } catch (cause) {
      if (current === request && !disposed) error = asError(cause)
    } finally {
      if (current === request) loading = false
    }
  }
</script>

{#snippet highlight(value: string)}
  {#each value.split(match) as part, index}{#if index % 2}<mark>{part}</mark>{:else}{part}{/if}{/each}
{/snippet}

<div class="detail search">
  <div class="sheet">
    {#if !searched}
      <div class="empty">
        {@html icons.search}
        <h2>搜索</h2>
        <p>在侧栏输入关键词，搜索消息原文、发送者、会话和事项标题。</p>
      </div>
    {:else}
      <header class="between">
        <h2>搜索结果</h2>
        <span class="muted">「{query}」· {total} 条</span>
      </header>
      {#if error}<Failure error={error} busy={loading} onfix={() => load(cursor, !results.length)} />{/if}
      {#if loading && !results.length}
        <div class="skeleton" role="status" aria-label="正在搜索"><div></div><div></div><div></div></div>
      {:else if results.length}
        <ul class="search-results">
          {#each results as row (row.type + ':' + row.id)}
            <li>
              <button class="search-row" onclick={() => row.type === 'message' ? onmessage(row.id) : onitem(row.item_kind, row.id)}>
                {#if row.sensitive}
                  <span class="search-title sensitive">涉密内容</span>
                  <span class="search-meta muted">{channelName(row.source, plugins)}</span>
                {:else if row.type === 'message'}
                  {@const state = messageState(row.category ?? null, row.item_status ?? null)}
                  {@const summary = withoutLabel(row.summary)}
                  <span class="search-title">{@render highlight(match.test(row.summary) && !match.test(summary) ? row.summary : summary)}</span>
                  <span class="search-meta muted">
                    <span class="channel">{channelName(row.source, plugins)}</span>
                    <span class="truncate">{@render highlight([row.sender, row.chat_name].filter(Boolean).join(' · '))}</span>
                    <span class="state-label {state.tone}">{state.label}</span>
                    {#if row.msg_time}<time datetime={row.msg_time}>{shortTime(row.msg_time)}</time>{/if}
                  </span>
                {:else}
                  {@const state = itemState({ kind: row.item_kind, status: row.status ?? 'pending', due_at: row.due_at ?? null })}
                  <span class="search-title">{@render highlight(row.title)}</span>
                  <span class="search-meta muted">
                    <span class="channel">{kinds[row.item_kind]}</span>
                    <span class="state-label {state.tone}">{state.label}</span>
                    {#if row.source}<span class="truncate">{channelName(row.source, plugins)}</span>{/if}
                    {#if row.due_at}<time datetime={row.due_at} class:overdue={state.overdue}>{shortTime(row.due_at, true)}</time>{/if}
                  </span>
                {/if}
              </button>
            </li>
          {/each}
        </ul>
        {#if cursor}
          <button class="text-button more" disabled={loading} onclick={() => load(cursor)}>{loading ? '正在加载' : '加载更多'}</button>
        {/if}
      {:else}
        <div class="empty">
          {@html icons.search}
          <h2>没有找到相关内容</h2>
          <p>试试消息原文里的词、发送者、会话名，或事项标题。</p>
        </div>
      {/if}
    {/if}
  </div>
</div>

<style>
  mark { background: var(--amber-bg); color: var(--text); border-radius: var(--radius-xs); }
  .truncate:has(mark) { white-space: normal; overflow-wrap: anywhere; }
</style>

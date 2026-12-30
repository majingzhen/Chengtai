<script lang="ts">
  import { onMount } from 'svelte'
  import { ApiError, threadSummary, type Conversation, type ThreadData } from './api'
  import { asError, destination, shortTime } from './display'
  import Failure from './failure.svelte'

  let { thread }: { thread: Conversation } = $props()
  let data = $state<ThreadData>()
  let busy = $state(false)
  let error = $state<Error | null>(null)
  let timer: ReturnType<typeof setTimeout>
  let disposed = false
  const running = $derived(data?.state === 'queued' || data?.state === 'running')

  onMount(() => {
    void load(false)
    return () => { disposed = true; clearTimeout(timer) }
  })

  async function load(generate: boolean) {
    if (busy || disposed) return
    clearTimeout(timer)
    busy = true
    error = null
    try {
      data = await threadSummary(thread, generate)
      if (!disposed) timer = setTimeout(() => load(false), running ? 500 : 30000)
    } catch (cause) {
      if (cause instanceof ApiError && cause.code === 'protected') data = undefined
      else error = asError(cause)
    } finally { busy = false }
  }
</script>

{#if data && data.count > 1}
  <section class="stack thread" aria-label="会话摘要">
    <div class="between muted">
      <div class="row">
        {#if data.body}<strong>会话摘要</strong>{/if}
        {#if data.stale}已过期{/if}
        {#if running}
          <span role="status">正在生成…</span>
        {:else if !data.body || data.stale}
          <button class="text-button" disabled={busy || !data.configured} onclick={() => load(true)}>
            {data.stale ? '重新生成' : '生成会话摘要'}
          </button>
        {/if}
      </div>
      <span>
        {#if data.body && data.created_at}{shortTime(data.created_at)} · {/if}
        {#if data.endpoint}{data.endpoint.name} · {destination(data.endpoint)}{:else}未配置汇总模型{/if}
      </span>
    </div>
    {#if data.failure}<p class="banner" role="alert">{data.failure.message}</p>{/if}
    {#if data.body}
      <p>{data.body}</p>
      {#if data.open_points.length}
        <h3 class="section-title">未决点</h3>
        {#each data.open_points as point}
          <div>{point.text}<p class="quotation">「{point.quote}」</p></div>
        {/each}
      {/if}
      {#if data.discarded}<p class="muted">有 {data.discarded} 条因依据对不上被丢弃</p>{/if}
    {/if}
  </section>
{/if}
{#if error}<Failure {error} {busy} onfix={() => load(false)} />{/if}

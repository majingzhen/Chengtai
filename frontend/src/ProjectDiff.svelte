<script lang="ts">
  import { onMount } from 'svelte'
  import { getPatch, type PatchFile } from './api'
  import { asError } from './display'
  import Failure from './failure.svelte'

  let { runId, ready = $bindable() }: { runId: string; ready: boolean } = $props()
  const states = { A: '新增', D: '删除', M: '修改' }
  let files = $state<PatchFile[]>([])
  let error = $state<Error | null>(null)
  let active = $state(0)
  let disposed = false
  const file = $derived(files[active])

  async function load() {
    ready = false
    error = null
    try {
      const data = await getPatch(runId)
      if (disposed) return
      files = data.files
      active = 0
      ready = files.length > 0
    } catch (cause) {
      error = asError(cause)
    }
  }
  onMount(() => {
    void load()
    return () => { disposed = true }
  })
</script>

<section class="stack" aria-label="项目代码差异">
  <h2 class="section-title">代码差异{#if files.length}<span>{files.length} 个文件</span>{/if}</h2>
  {#if error}
    <Failure {error} onfix={load} />
  {:else if file}
    <div class="paths">
      {#each files as entry, i}
        <button class="text-button" aria-pressed={active === i} onclick={() => active = i}>
          <span class="muted">{states[entry.status]}</span> {entry.path}
        </button>
      {/each}
    </div>
    {#if file.binary}<p class="muted">二进制文件，请下载补丁查看完整改动。</p>{/if}
    {#key file}
      <pre class="monospace" aria-label={file.path + ' 的差异'}>{#each file.diff.split('\n') as line}<span class:add={line.startsWith('+')} class:del={line.startsWith('-')} class:chunk={line.startsWith('@@')}>{line || ' '}</span>{/each}</pre>
    {/key}
  {:else}
    <p class="muted" role="status">正在读取补丁…</p>
  {/if}
</section>

<style>
  .paths { display: flex; flex-wrap: wrap; gap: var(--sp-2); max-height: 11rem; overflow: auto; }
  .paths button { display: block; text-align: left; white-space: normal; overflow-wrap: anywhere; }
  .paths button[aria-pressed="true"] { background: var(--bg-selected); }
  pre { max-height: 48vh; overflow: auto; padding: var(--sp-2) 0; background: var(--bg-subtle); }
  pre span { display: block; padding: 0 var(--sp-3); white-space: pre-wrap; overflow-wrap: anywhere; }
  .add { background: var(--green-bg); color: var(--green-ink); }
  .del { background: var(--red-bg); color: var(--red-ink); }
  .chunk { background: var(--bg-selected); }
</style>

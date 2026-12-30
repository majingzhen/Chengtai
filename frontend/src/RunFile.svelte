<script lang="ts">
  import { onDestroy, onMount } from 'svelte'
  import { getRunFile, type Artifact } from './api'
  import { asError } from './display'
  import Failure from './failure.svelte'

  let { runId, artifact }: { runId: string; artifact: Artifact } = $props()

  const textTypes = new Set(['md', 'markdown', 'txt', 'csv', 'tsv', 'json', 'log', 'yaml', 'yml', 'xml', 'html', 'htm', 'py', 'js', 'ts'])
  let text = $state<string | null>(null)
  let size = $state<number | null>(null)
  let url = $state<string | null>(null)
  let loading = $state(true)
  let error = $state<Error | null>(null)
  const path = $derived(artifact.path ?? '')
  const name = $derived(path.split('/').pop() ?? artifact.name)
  const extension = $derived(name.includes('.') ? name.split('.').pop()!.toLowerCase() : '')
  const readable = $derived(textTypes.has(extension))
  const sizeLabel = $derived(size === null ? '' : size >= 1024 ? (size / 1024).toFixed(1) + ' KB' : size + ' B')

  onMount(() => { void load() })
  onDestroy(() => { if (url) URL.revokeObjectURL(url) })

  async function load() {
    loading = true
    error = null
    try {
      const blob = await getRunFile(runId, path)
      size = blob.size
      url = URL.createObjectURL(blob)
      if (readable) text = await blob.text()
    } catch (cause) {
      error = asError(cause)
    } finally {
      loading = false
    }
  }

  function download() {
    if (!url) return
    const link = document.createElement('a')
    link.href = url
    link.download = name
    link.click()
  }
</script>

<div class="stack" aria-label={'文件交付物 ' + artifact.name}>
  <div class="between muted">
    <span>{artifact.name}{path && path !== artifact.name ? ' · ' + path : ''}</span>
    <span>{loading ? '读取中' : sizeLabel}</span>
  </div>
  {#if error}
    <Failure {error} onfix={() => load()} />
  {:else if readable && text !== null}
    <pre class="monospace">{text}</pre>
  {:else if !loading}
    <p class="muted">此类型只提供文件信息，请下载查看{artifact.sha256 ? ' · SHA-256 ' + artifact.sha256.slice(0, 12) : ''}</p>
  {/if}
  <div class="actions">
    <button class="text-button" disabled={loading || !url} onclick={download}>下载</button>
  </div>
</div>

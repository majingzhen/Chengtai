<script lang="ts">
  import { onDestroy } from 'svelte'
  import type { Attachment } from './api'
  import { withoutLabel } from './display'

  let { content, html, attachments = [] }: { content: string; html?: string | null; attachments?: Attachment[] } = $props()

  const baseCss = `
    :root { color-scheme: light; }
    html { background: #ffffff; height: auto !important; overflow-x: auto !important; overflow-y: hidden !important; }
    html, body { margin: 0; padding: 0; }
    body {
      background: #ffffff;
      color: #1d1d1f;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI Variable Text", "Segoe UI", "PingFang SC", "Microsoft YaHei UI", sans-serif;
      font-size: 16px;
      line-height: 1.65;
      overflow-wrap: anywhere;
      word-break: break-word;
    }
    img { max-width: 100% !important; height: auto !important; }
    table { max-width: 100%; }
    pre { white-space: pre-wrap; overflow-wrap: anywhere; }
    a { color: #0066cc; }
  `
  const line = $derived(content.split('\n'))
  const subject = $derived(html && line[0]?.startsWith('主题：') ? withoutLabel(line[0]) : '')
  const attachmentNote = $derived(html && line.length > 1 && line[line.length - 1]?.startsWith('附件：') ? line[line.length - 1] : '')
  const documentHtml = $derived(html ? `<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; base-uri 'none'; form-action 'none'">
    <base target="_blank"><style>${baseCss}</style></head><body>${html}</body></html>` : '')

  let frame = $state<HTMLIFrameElement | null>(null)
  let height = $state(160)
  let observer: ResizeObserver | undefined

  function size(bytes: number) {
    if (bytes < 1024) return bytes + ' B'
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1).replace(/\.0$/, '') + ' KB'
    return (bytes / 1024 / 1024).toFixed(1).replace(/\.0$/, '') + ' MB'
  }

  function measure() {
    const doc = frame?.contentDocument
    if (!doc?.documentElement) return
    // 按内容取高，不受当前框高影响；内容过宽时补上横向滚动条占用的高度。
    const root = doc.documentElement
    const next = Math.ceil(Math.max(root.getBoundingClientRect().height, doc.body?.scrollHeight ?? 0))
    if (next > 0) height = next + frame!.clientHeight - root.clientHeight
  }

  function loaded() {
    observer?.disconnect()
    measure()
    const doc = frame?.contentDocument
    if (doc?.body && typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(measure)
      observer.observe(doc.documentElement)
      observer.observe(doc.body)
    }
  }

  onDestroy(() => observer?.disconnect())
</script>

{#snippet attachmentList()}
  {#if attachments.length}
    <ul class="rich-files">
      {#each attachments as file (file.id)}
        <li><a href={'/api/attachments/' + encodeURIComponent(file.id)} download={file.filename} title={file.filename}>
          <span class="rich-file-name">{file.filename}</span>
          <span class="rich-file-size">{size(file.size)}</span>
        </a></li>
      {/each}
    </ul>
  {:else if attachmentNote}
    <div class="rich-attachments">{attachmentNote}</div>
  {/if}
{/snippet}

{#if html}
  <div class="rich">
    {#if subject}<div class="rich-subject">{subject}</div>{/if}
    <div class="rich-frame" style={`height: ${height}px`}>
      <iframe bind:this={frame} title="正文" sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox"
        referrerpolicy="no-referrer" srcdoc={documentHtml} onload={loaded}></iframe>
    </div>
    {@render attachmentList()}
  </div>
{:else}
  <blockquote>{content}</blockquote>
  {@render attachmentList()}
{/if}

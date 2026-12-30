<script lang="ts">
  import { onMount } from 'svelte'
  import { createArchive, getStorage, type ArchiveReceipt, type StorageSummary } from './api'
  import { asError } from './display'
  import Failure from './failure.svelte'

  let usage = $state<StorageSummary>()
  let reading = $state(false)
  let readError = $state<Error>()
  let target = $state('')
  let writing = $state(false)
  let writeError = $state<Error>()
  let receipt = $state<ArchiveReceipt>()
  const ready = $derived(!!usage?.archivable_runs && !readError && !reading && !writing && !receipt && !!target.trim())

  onMount(() => { void refresh() })

  function size(bytes: number) {
    const units = ['B', 'KB', 'MB', 'GB', 'TB']
    let unit = 0
    while (bytes >= 1024 && unit < units.length - 1) {
      bytes /= 1024
      unit++
    }
    return bytes.toLocaleString('zh-CN', { maximumFractionDigits: 1 }) + ' ' + units[unit]
  }

  async function refresh() {
    if (reading || writing) return
    reading = true
    readError = undefined
    try {
      usage = await getStorage()
    } catch (cause) {
      readError = asError(cause)
    } finally {
      reading = false
    }
  }

  async function archive() {
    if (!ready) return
    writing = true
    writeError = undefined
    try {
      receipt = await createArchive(target.trim())
    } catch (cause) {
      writeError = asError(cause)
    } finally {
      writing = false
    }
  }
</script>

<div class="sheet pair storage">
  <div class="group stack">
    <h3 class="section-title">本机存储
      <button class="text-button" disabled={reading || writing} onclick={() => void refresh()}>
        {reading ? '统计中…' : '刷新用量'}
      </button>
    </h3>
    {#if readError}
      <Failure error={readError} busy={reading} onfix={() => void refresh()} />
    {:else if usage}
      {@const total = usage.database_bytes + usage.attachment_bytes + usage.run_bytes}
      <div class="space-total">{size(total)}<span class="muted">已使用</span></div>
      {#if total}
        <div class="usage" aria-hidden="true">
          <span style:flex-grow={usage.database_bytes}></span>
          <span style:flex-grow={usage.attachment_bytes}></span>
          <span style:flex-grow={usage.run_bytes}></span>
        </div>
      {/if}
      <dl aria-live="polite">
        <dt>数据库</dt><dd>{size(usage.database_bytes)}</dd>
        <dt>附件原件</dt><dd>{size(usage.attachment_bytes)}</dd>
        <dt>运行材料</dt><dd>{size(usage.run_bytes)}</dd>
        <dt class="subset">其中可归档（{usage.archivable_runs} 次运行）</dt>
        <dd>{size(usage.archivable_bytes)}</dd>
      </dl>
    {/if}
    <p class="muted">附件和运行材料默认长期保留。归档后原文件仍可查看。</p>
  </div>

  <form class="group stack" onsubmit={(event) => { event.preventDefault(); void archive() }}>
    <h3 class="section-title">归档运行材料</h3>
    <p class="reading">归档包含已结束运行的轨迹和输入副本。涉密或可续跑的任务会自动跳过。</p>
    {#if usage && !usage.archivable_runs && !readError}
      <p class="muted" role="status">目前没有可归档的材料。运行结束后可刷新用量。</p>
    {:else}
      <label>归档文件路径
        <input bind:value={target} disabled={writing} placeholder="例如 D:/Chengtai/runs.zip" spellcheck="false"
          oninput={() => { writeError = undefined; receipt = undefined }} />
      </label>
      <p class="muted">请在数据目录外指定新的 .zip 文件。归档可能包含消息原文和附件，请妥善保管。</p>
      {#if writeError}<Failure error={writeError} busy={writing} onfix={() => void archive()} />{/if}
      {#if receipt}
        <p class="backup-done" role="status">
          已将 {receipt.runs} 次运行的 {receipt.files} 个文件归档到 {receipt.target}（{size(receipt.bytes)}）
        </p>
      {/if}
      <div class="actions">
        <button class="secondary" disabled={!ready}>{writing ? '正在归档…' : '导出归档 ZIP'}</button>
      </div>
    {/if}
  </form>
</div>

<style>
  .storage > div { align-self: stretch; }
  .space-total { display: flex; align-items: baseline; gap: var(--sp-2); font-size: var(--fs-lg); font-weight: var(--fw-semibold); }
  .usage { display: flex; height: var(--sp-2); border-radius: var(--radius-sm); overflow: hidden; }
  .usage span:first-child, dt:first-of-type::before { background: var(--dot-active); }
  .usage span:nth-child(2), dt:nth-of-type(2)::before { background: var(--dot-wait); }
  .usage span:last-child, dt:nth-of-type(3)::before { background: var(--dot-ok); }
  dt:not(.subset)::before { content: ''; display: inline-block; width: var(--sp-2); height: var(--sp-2); border-radius: 50%; margin-inline-end: var(--sp-2); }
  dl {
    flex: 1 0 auto;
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    gap: var(--sp-2) var(--sp-3);
    align-items: baseline;
    align-content: space-evenly;
    font-size: var(--fs-ui);
  }
  dt { color: var(--text); font-size: inherit; }
  dd { text-align: end; font-weight: var(--fw-medium); }
  .subset { padding-inline-start: var(--sp-3); border-inline-start: 2px solid var(--accent-line); }
  .subset, .subset + dd { color: var(--text-2); font-size: var(--fs-label); }
</style>

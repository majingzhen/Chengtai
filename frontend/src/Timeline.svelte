<script lang="ts">
  import { getEvent, listEvents, type Run, type RunEvent } from './api'
  import { asError } from './display'
  import Failure from './failure.svelte'
  import { icons } from './icons'

  let { run }: { run: Run } = $props()
  const pageSize = 100
  let events = $state<RunEvent[]>([])
  let warning = $state<RunEvent>()
  let error = $state<Error | null>(null)
  let busy = $state(false)
  let loadedThrough = $state(0)
  let retry = () => load()
  const first = $derived(events[0]?.seq ?? 0)

  $effect(() => {
    if (!busy && !error && run.last_event_seq > loadedThrough) void load()
  })

  async function load(earlier = false) {
    if (busy) return
    busy = true
    error = null
    const end = earlier ? first - 1 : run.last_event_seq
    const after = earlier || !loadedThrough ? Math.max(0, end - pageSize) : loadedThrough
    try {
      const page = await listEvents(run.id, after, Math.min(pageSize, end - after))
      // 跨页的命令与结果始终显示在同一行。
      if (after && (earlier || !loadedThrough) && page.items[0]?.type === 'tool_result') {
        const previous = await listEvents(run.id, after - 1, 1)
        if (previous.items[0]?.type === 'tool_call') page.items.unshift(previous.items[0])
      }
      const firstSeq = page.items[0]?.seq
      if (!first && run.panel_warning_seq && firstSeq && run.panel_warning_seq < firstSeq) {
        warning = await getEvent(run.id, run.panel_warning_seq)
      }
      if (earlier) events.unshift(...page.items)
      else {
        events.push(...page.items)
        loadedThrough = page.items.at(-1)?.seq ?? end
      }
    } catch (cause) {
      error = asError(cause)
      retry = () => load(earlier)
    } finally {
      busy = false
    }
  }

  type Step = {
    key: string
    kind: 'step'
    call: RunEvent
    result: RunEvent | null
    command: string
    exitCode: number | null | undefined
    seconds: number
    summary: string
    failed: boolean
  }
  type Entry = Step
    | { key: string; kind: 'model'; row: RunEvent }
    | { key: string; kind: 'note'; row: RunEvent }
    | { key: string; kind: 'denied'; row: RunEvent }
    | { key: string; kind: 'artifact'; row: RunEvent }
    | { key: string; kind: 'checkpoint'; row: RunEvent }

  const rows = $derived.by(() => {
    const list: Entry[] = []
    for (let i = 0; i < events.length; i += 1) {
      const row = events[i]
      if (row.type === 'tool_call') {
        const next = events[i + 1]
        const result = next && next.type === 'tool_result' ? next : null
        if (result) i += 1
        const exitCode = result?.payload.exit_code
        list.push({
          key: 'step-' + row.seq, kind: 'step', call: row, result,
          command: row.payload.command ?? '',
          exitCode,
          seconds: Number(result?.payload.seconds ?? row.payload.seconds ?? 0),
          summary: result?.payload.output_summary ?? '',
          failed: result?.payload.failed || (typeof exitCode === 'number' && exitCode !== 0),
        })
      } else if (row.type === 'tool_result') {
        const exitCode = row.payload.exit_code
        list.push({
          key: 'step-' + row.seq, kind: 'step', call: row, result: row,
          command: row.payload.command ?? '命令输出', exitCode,
          seconds: Number(row.payload.seconds ?? 0),
          summary: row.payload.output_summary ?? '',
          failed: row.payload.failed || (typeof exitCode === 'number' && exitCode !== 0),
        })
      } else if (row.type === 'model') {
        list.push({ key: 'model-' + row.seq, kind: 'model', row })
      } else if (row.type === 'denied') {
        list.push({ key: 'denied-' + row.seq, kind: 'denied', row })
      } else if (row.type === 'artifact') {
        list.push({ key: 'artifact-' + row.seq, kind: 'artifact', row })
      } else if (row.type === 'checkpoint') {
        list.push({ key: 'checkpoint-' + row.seq, kind: 'checkpoint', row })
      } else if (row.payload.kind !== 'tool_call') {
        list.push({ key: 'note-' + row.seq, kind: 'note', row })
      }
    }
    return list
  })

  async function read(row: RunEvent) {
    if (row.detail || !row.ref) return
    try {
      error = null
      row.detail = (await getEvent(run.id, row.seq)).detail
    } catch (cause) {
      error = asError(cause)
      retry = () => read(row)
    }
  }

  async function openStep(entry: Step, open: boolean) {
    if (!open) return
    await read(entry.call)
    if (entry.result && entry.result !== entry.call) await read(entry.result)
  }

  function displayCommand(command: string) {
    const text = command.trim()
    const match = /^(?:"[^"]*(?:pwsh|powershell|cmd)(?:\.exe)?"|\S*(?:pwsh|powershell|cmd)(?:\.exe)?)\s+-Command\s+([\s\S]+)$/i.exec(text)
    if (!match) return text
    let body = match[1].trim()
    const quote = body[0]
    if ((quote === '"' || quote === "'") && body.length > 1 && body.endsWith(quote)) {
      body = body.slice(1, -1)
    }
    return body.trim() || text
  }

  function seconds(value: unknown) {
    return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(1) + ' 秒' : ''
  }

  function fileName(path: string) {
    const parts = path.split(/[\\/]/)
    return parts.pop() || path
  }

  function changeLabel(kind: string | undefined) {
    if (kind === 'add') return '新增'
    if (kind === 'delete') return '删除'
    return '修改'
  }

  function noteTitle(row: RunEvent) {
    const kind = row.payload.kind
    if (kind === 'file_change') return '写入文件'
    if (kind === 'turn.failed' || kind === 'error') return row.payload.summary || '运行错误'
    const summary = row.payload.summary
    if (summary && summary !== kind) return summary
    return kind ? '记录 · ' + kind : '记录'
  }
</script>

{#if warning && first > warning.seq && warning.detail?.item?.command}
  <div class="trace-block"><span class="trace-label">访问面板的命令</span><pre>{warning.detail.item.command}</pre></div>
{/if}
{#if error}<Failure {error} onfix={() => retry()} />{/if}
{#if first > 1}
  <button class="text-button" disabled={busy} onclick={() => load(true)}>加载更早的轨迹</button>
{:else if busy && !first}
  <span class="muted" role="status">正在读取轨迹…</span>
{/if}
<ol class="timeline" aria-label="运行轨迹" aria-busy={busy}>
  {#each rows as entry (entry.key)}
    <li>
      {#if entry.kind === 'step'}
        <details class="trace-entry" ontoggle={(event) => void openStep(entry, event.currentTarget.open)}>
          <summary>
            <span class="trace-badge {entry.failed ? 'bad' : 'idle'}" aria-hidden="true">&gt;_</span>
            <span class="trace-title mono" title={entry.command}>{displayCommand(entry.command)}</span>
            <span class="trace-meta">
              <span class="state-label {entry.failed ? 'bad' : 'idle'}">{entry.exitCode == null ? (entry.failed ? '工具失败' : '未报告退出码') : '退出码 ' + entry.exitCode}</span>
              {#if seconds(entry.seconds)}<span>{seconds(entry.seconds)}</span>{/if}
            </span>
            <span class="trace-caret" aria-hidden="true">{@html icons.next}</span>
          </summary>
          <div class="trace-detail">
            {#if entry.call.detail?.command}
              <div class="trace-block"><span class="trace-label">完整命令</span><pre>{entry.call.detail.command}</pre></div>
            {/if}
            {#if entry.result?.detail?.output !== undefined}
              <div class="trace-block"><span class="trace-label">输出</span><pre>{entry.result.detail.output || '无输出'}</pre></div>
            {:else if entry.summary}
              <div class="trace-block"><span class="trace-label">输出摘要</span><pre>{entry.summary}</pre></div>
            {/if}
          </div>
        </details>
      {:else if entry.kind === 'model'}
        <details class="trace-entry" ontoggle={(event) => { if (event.currentTarget.open) void read(entry.row) }}>
          <summary>
            <span class="trace-badge model" aria-hidden="true">AI</span>
            <span class="trace-title">调用模型</span>
            <span class="trace-meta">
              {#if seconds(entry.row.payload.seconds)}<span>{seconds(entry.row.payload.seconds)}</span>{/if}
              <span>用量 {entry.row.payload.tokens ?? 0}</span>
              {#if entry.row.payload.error_code}<span class="state-label bad">失败</span>{/if}
            </span>
            <span class="trace-caret" aria-hidden="true">{@html icons.next}</span>
          </summary>
          <div class="trace-detail">
            {#if entry.row.detail}
              {#if entry.row.detail.request !== undefined}
                <div class="trace-block"><span class="trace-label">输入</span><pre>{JSON.stringify(entry.row.detail.request, null, 2)}</pre></div>
              {/if}
              {#if entry.row.detail.response !== undefined}
                <div class="trace-block"><span class="trace-label">输出</span><pre>{JSON.stringify(entry.row.detail.response, null, 2)}</pre></div>
              {:else if entry.row.detail.error_code}
                <div class="trace-block"><span class="trace-label">错误码</span><pre>{entry.row.detail.error_code}</pre></div>
              {/if}
            {:else}
              <p class="muted">正在读取详情…</p>
            {/if}
          </div>
        </details>
      {:else if entry.kind === 'artifact'}
        <details class="trace-entry">
          <summary>
            <span class="trace-badge ok" aria-hidden="true">✓</span>
            <span class="trace-title">提交交付物</span>
            <span class="trace-meta">
              {#if entry.row.payload.checks?.length}<span>{entry.row.payload.checks.length} 项核对</span>{/if}
              {#if entry.row.payload.self_check?.length}<span>{entry.row.payload.self_check.length} 项自检</span>{/if}
            </span>
            <span class="trace-caret" aria-hidden="true">{@html icons.next}</span>
          </summary>
          <div class="trace-detail">
            {#if entry.row.payload.checks?.length}
              <ul class="trace-checks">
                {#each entry.row.payload.checks as check}
                  <li><span class="state-label {check.passed ? 'ok' : 'bad'}">{check.passed ? '通过' : '未通过'}</span>{check.reason}</li>
                {/each}
              </ul>
            {/if}
            {#if entry.row.payload.self_check?.length}
              <ul class="trace-checks">
                {#each entry.row.payload.self_check as item}<li>{item}</li>{/each}
              </ul>
            {/if}
            <div class="trace-block"><pre>{JSON.stringify(entry.row.payload, null, 2)}</pre></div>
          </div>
        </details>
      {:else if entry.kind === 'checkpoint'}
        <div class="trace-row trace-static">
          <span class="trace-badge wait" aria-hidden="true">?</span>
          <span class="trace-main">
            <span class="trace-title">等待回答</span>
            <span class="trace-sub muted">{(entry.row.payload.open_questions ?? []).join('；')}</span>
          </span>
        </div>
      {:else if entry.kind === 'denied'}
        <div class="trace-row trace-static">
          <span class="trace-badge bad" aria-hidden="true">!</span>
          <span class="trace-main">
            <span class="trace-title">{entry.row.payload.message ?? '提醒'}</span>
            {#if entry.row.payload.path}<span class="trace-sub mono muted">{entry.row.payload.path}</span>{/if}
          </span>
        </div>
      {:else}
        <details class="trace-entry" ontoggle={(event) => { if (event.currentTarget.open) void read(entry.row) }}>
          <summary>
            <span class="trace-badge note" aria-hidden="true">{entry.row.payload.kind === 'file_change' ? '✎' : '·'}</span>
            <span class="trace-title">{noteTitle(entry.row)}</span>
            <span class="trace-meta"></span>
            <span class="trace-caret" aria-hidden="true">{@html icons.next}</span>
          </summary>
          <div class="trace-detail">
            {#if entry.row.detail?.changes?.length}
              <ul class="trace-changes">
                {#each entry.row.detail.changes as change}
                  <li><span class="mono">{fileName(change.path)}</span><span class="muted">{changeLabel(change.kind)}</span></li>
                {/each}
              </ul>
            {:else if entry.row.detail}
              <div class="trace-block"><pre>{JSON.stringify(entry.row.detail, null, 2)}</pre></div>
            {:else}
              <p class="muted">正在读取详情…</p>
            {/if}
          </div>
        </details>
      {/if}
    </li>
  {/each}
</ol>

<script lang="ts">
  import { untrack } from 'svelte'
  import { agentLabels, ApiError, getRun, type Run } from './api'
  import { asError, destination, duration } from './display'
  import Failure from './failure.svelte'
  import Timeline from './Timeline.svelte'
  import { showTrace } from './preferences'
  import { icons } from './icons'

  let { initial, busy, retryable, onfinish, oncancel, onfix, onanswer, onresume, onrestart }: {
    initial: Run
    busy: boolean
    retryable: boolean
    onfinish: () => void
    oncancel: () => void
    onfix: (action: string) => void
    onanswer: (seq: number, answer: string) => Promise<void> | void
    onresume: () => Promise<void> | void
    onrestart: () => Promise<void> | void
  } = $props()
  const states = {
    queued: ['排队中', 'attn'], running: ['执行中', 'active'], waiting_human: ['等待确认', 'wait'],
    succeeded: ['已交付', 'ok'], failed: ['失败', 'bad'], cancelled: ['已取消', 'idle'], interrupted: ['已中断', 'bad'],
  }
  let run = $state(untrack(() => initial))
  let error = $state<Error | null>(null)
  let expanded = $state(false)
  let answer = $state('')
  let answering = $state(false)
  const active = $derived(['queued', 'running', 'waiting_human'].includes(run.state))
  const usage = $derived(run.usage)
  const budget = $derived(run.budget)
  const checkpointSeq = $derived(run.usage.checkpoint?.seq)
  const elapsed = $derived(run.started_at && run.state === 'running'
    ? Math.max(usage.seconds, (Date.now() - Date.parse(run.started_at)) / 1000) : usage.seconds)

  $effect(() => {
    if (!active || error || busy) return
    const id = run.id
    let stopped = false
    const timer = setTimeout(async () => {
      try {
        const fresh = await getRun(id)
        if (stopped) return
        run = fresh
        if (!active) onfinish()
      } catch (cause) {
        if (!stopped) error = asError(cause)
      }
    }, 1000)
    return () => { stopped = true; clearTimeout(timer) }
  })

  async function submitAnswer() {
    if (answering || busy || checkpointSeq === undefined || !answer.trim()) return
    answering = true
    try {
      await onanswer(checkpointSeq, answer.trim())
    } finally {
      answering = false
    }
  }
</script>

<section class="stack" aria-label="运行状态">
  <h2 class="section-title">运行 · 第 {run.attempt} 次
    {#if active && run.state !== 'waiting_human'}<button class="text-button" disabled={busy} onclick={oncancel}>取消运行</button>{/if}
  </h2>
  <div class="row muted">
    <span class="dot {states[run.state][1]}" aria-hidden="true"></span>
    <span class="state-label {states[run.state][1]}" role="status">{states[run.state][0]}</span>
    <span>步数 {usage.steps}{budget.max_steps === null ? '' : ' / ' + budget.max_steps}</span>
    <span>时长 {duration(elapsed)}{budget.max_minutes === null ? '' : ' / ' + duration(budget.max_minutes * 60)}</span>
    {#if run.agent && usage.file_bytes == null && usage.output_chars > 0}
      <span>旧版合计 {usage.output_chars}（字数与字节）</span>
    {:else}
      <span>文本 {usage.output_chars}{budget.max_output_chars == null || (run.agent && budget.max_file_bytes === undefined) ? '' : ' / ' + budget.max_output_chars} 字</span>
      {#if run.agent}
        <span>文件 {(usage.file_bytes ?? 0).toLocaleString()}{budget.max_file_bytes == null ? '' : ' / ' + budget.max_file_bytes.toLocaleString()} 字节</span>
      {/if}
    {/if}
    {#if run.agent && budget.max_file_bytes === undefined && budget.max_output_chars != null}
      <span>旧版合计上限 {budget.max_output_chars}</span>
    {/if}
    <span title="每轮结束后才知道">用量 {usage.estimated ? '约 ' : ''}{usage.tokens}{budget.max_tokens === null ? '' : ' / ' + budget.max_tokens + ' · 事后核对'}</span>
  </div>
  {#if run.endpoint}
    <span class="row muted">内容发往 {destination(run.endpoint)}{#if run.endpoint.external}{@html icons.external}{/if}</span>
  {:else if run.agent}
    <span class="row muted">交给 {agentLabels[run.agent]} · 可读本机文件、可联网{@html icons.external}</span>
  {/if}
  {#if run.code_change}
    <p class="reading">{run.code_change.project_name} · 基准提交 <code>{run.code_change.base.slice(0, 12)}</code></p>
    {#if run.code_change.commit}
      <p class="reading">本地分支 <code>{run.code_change.branch}</code> · 提交 <code>{run.code_change.commit.slice(0, 12)}</code></p>
    {/if}
  {/if}
  {#if run.summary}<p class="reading">{run.summary}</p>{/if}
  {#if run.state === 'waiting_human'}
    <div class="block" aria-label="检查点">
      <h3 class="section-title">需要你回答</h3>
      <ul>{#each run.open_questions as question}<li>{question}</li>{/each}</ul>
      <label>回答<textarea rows="3" aria-label="回答 Agent 的问题" disabled={busy || answering} bind:value={answer}></textarea></label>
      <div class="actions">
        <button class="secondary" disabled={busy || answering} onclick={oncancel}>取消运行</button>
        <button class="primary" disabled={busy || answering || !answer.trim() || checkpointSeq === undefined}
          onclick={submitAnswer}>回答并继续</button>
      </div>
      <p class="muted">回答后它会接着刚才的工作继续</p>
    </div>
  {:else if run.state === 'interrupted'}
    <div class="actions">
      <button class="secondary" disabled={busy} onclick={() => onrestart()}>重新开始</button>
      {#if run.agent && usage.session_id}<button class="primary" disabled={busy} onclick={() => onresume()}>续跑</button>{/if}
    </div>
  {/if}
  {#if run.panel_warning_seq}
    <p class="banner">
      <span>这次运行访问了澄台自身的接口</span>
      {#if $showTrace}<button class="text-button" onclick={() => expanded = true}>查看命令</button>{/if}
    </p>
  {/if}
  {#if error}
    <Failure {error} {busy} onfix={() => error = null} />
  {:else if run.failure && retryable}
    <Failure error={new ApiError(run.failure)} {busy} {onfix} />
  {:else if run.failure}
    <p class="muted">{run.failure.message}</p>
  {/if}
  {#if $showTrace && (run.last_event_seq || expanded)}
    <div class="stack">
      <button class="text-button" aria-expanded={expanded} onclick={() => expanded = !expanded}>
        {expanded ? '收起轨迹' : '展开轨迹 · ' + usage.steps + ' 步'}
      </button>
      {#if expanded}
        <Timeline {run} />
      {/if}
    </div>
  {/if}
</section>

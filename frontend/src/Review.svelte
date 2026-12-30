<script lang="ts">
  import { onMount, tick } from 'svelte'
  import { agentLabels, getReview, getToday, listItems, proposeDecision, type ItemSummary, type TodayRunning,
    type Criterion, type Proposal, type ReviewCard, type Learning } from './api'
  import LearningChoice from './learning_choice.svelte'
  import { asError, duration, shortTime } from './display'
  import { icons } from './icons'
  import Confirm from './Confirm.svelte'
  import Failure from './failure.svelte'
  import MessageBody from './MessageBody.svelte'
  import RunFile from './RunFile.svelte'
  import ProjectDiff from './ProjectDiff.svelte'
  import Timeline from './Timeline.svelte'
  import { showTrace } from './preferences'

  let { itemId, onitem, onchanged }: {
    itemId?: string
    onitem: (id: string, manual?: boolean) => void
    onchanged: (saved?: { id: string; body: string }) => void
  } = $props()

  let card = $state<ReviewCard>()
  let total = $state(0)
  let running = $state<TodayRunning[]>([])
  let finished = $state<ItemSummary[]>([])
  let index = $state(0)
  let loading = $state(false)
  let error = $state<Error | null>(null)
  let busy = $state(false)
  let decisionError = $state<Error | null>(null)
  let proposal = $state<Proposal | null>(null)
  let selected = $state(0)
  let branch = $state('')
  let patchReady = $state(false)
  let drafts = $state<string[]>([])
  let checklist = $state<string[]>([])
  let reason = $state('')
  let rejecting = $state(false)
  let choice = $state<Learning>({ learn: 'once' })
  let invalidChoice = $state(false)
  let acknowledged = $state(false)
  let more = $state(false)
  let expanded = $state(false)
  let pane: HTMLDivElement
  let reasonInput = $state<HTMLTextAreaElement>()
  let request = 0
  const artifact = $derived(card?.artifacts[selected])
  const editable = $derived(artifact?.kind === 'text')
  const body = $derived(drafts[selected] ?? '')
  const edits = $derived(card?.artifacts.map((entry, i) => entry.kind === 'text' && drafts[i] !== entry.body) ?? [])
  const edited = $derived(edits.some(Boolean))
  const invalid = $derived(card?.artifacts.map((entry, i) => entry.kind === 'text' &&
    (!drafts[i]?.trim() || (edits[i] && Array.from(drafts[i]).length > 20000))) ?? [])
  const stale = $derived(card?.stale.includes('brief_changed'))
  const newContext = $derived(card?.stale.includes('context_changed'))
  const dirty = $derived(edited || !!reason.trim() || branch !== (card?.run.code_change?.branch ?? ''))
  const checks = $derived(card?.brief.acceptance.map((entry) => ({ entry, result: check(entry) })) ?? [])
  const remaining = $derived(checks.filter(({ entry, result }) => !result?.passed && !checklist.includes(entry.id)).length)
  const ready = $derived(!busy && !loading && !stale && !invalidChoice && (!newContext || acknowledged) &&
    !!artifact && !invalid.some(Boolean) && !remaining && (!card?.run.code_change || (patchReady && !!branch.trim())))

  onMount(() => { void load(0, itemId) })

  $effect(() => {
    if (!edited && !rejecting && choice.learn !== 'once') choice = { learn: 'once' }
  })

  function check(entry: Criterion) {
    if (entry.type === 'manual') return null
    const target = card?.artifacts.findIndex((row) => row.name === entry.target) ?? -1
    if (!edits[target] || entry.check === 'file_nonempty') return card?.run.checks.find((row) => row.id === entry.id)
    const draft = drafts[target]
    if (entry.check === 'max_chars') {
      const length = Array.from(draft).length
      return { passed: length <= Number(entry.value), reason: '当前 ' + length + ' 字，上限 ' + entry.value + ' 字' }
    }
    const contains = draft.includes(String(entry.value))
    return { passed: contains === (entry.check === 'contains'), reason: (contains ? '已包含' : '未包含') + '「' + entry.value + '」' }
  }

  export function allowLeave() {
    return !busy && !proposal && (!dirty || window.confirm('放弃未保存的修改？'))
  }

  export function refresh(id?: string) {
    return id ? load(0, id) : load(index)
  }

  export function escape() {
    if (busy || proposal) return
    if (rejecting) cancelReject()
    else if (more) more = false
    else expanded = false
  }

  async function load(offset: number, id?: string, preserve = false) {
    const current = ++request
    loading = true
    error = null
    try {
      let page = await getReview(offset, id ? 30 : 1)
      while (id && !page.items.some((row) => row.id === id) && page.next_cursor !== null) {
        offset = Number(page.next_cursor)
        page = await getReview(offset, 30)
      }
      if (!id && offset && offset >= page.total) {
        offset = Math.max(0, page.total - 1)
        page = await getReview(offset)
      }
      if (current !== request) return
      const position = id ? page.items.findIndex((row) => row.id === id) : 0
      if (position === -1) throw new Error('这项任务已移出验收队列，请刷新。')
      total = page.total
      index = offset + position
      const next = page.items[position]
      if (!next) {
        const [today, done] = await Promise.all([
          getToday(-new Date().getTimezoneOffset()), listItems('task', 'done', null, 8, { sort: 'updated' })])
        if (current !== request) return
        running = today.running
        finished = done.items
      }
      const keep = preserve && next && card && next.run.id === card.run.id && next.artifacts.length === card.artifacts.length &&
        next.artifacts.every((entry, i) => {
          const previous = card?.artifacts[i]
          return previous?.id === entry.id && previous.version === entry.version && previous.sha256 === entry.sha256
        })
      card = next
      patchReady = false
      if (!keep) {
        choice = { learn: 'once' }
        invalidChoice = false
        selected = 0
        branch = card?.run.code_change?.branch ?? ''
        drafts = card?.artifacts.map((entry) => entry.body ?? '') ?? []
        checklist = []
        reason = ''
        rejecting = false
      }
      acknowledged = more = expanded = false
      decisionError = null
      pane.scrollTop = 0
      await tick()
      pane.querySelector('article')?.focus({ preventScroll: true })
    } catch (cause) {
      if (current === request) error = asError(cause)
    } finally {
      if (current === request) loading = false
    }
  }

  async function reject() {
    choice = { learn: 'once' }
    rejecting = true
    more = false
    await tick()
    reasonInput?.focus()
  }

  function cancelReject() {
    choice = { learn: 'once' }
    invalidChoice = false
    rejecting = false
    reason = ''
    decisionError = null
  }

  async function decide(closed: boolean) {
    if (!card || !artifact || busy || loading || proposal || invalidChoice || (rejecting ? !reason.trim() : !ready)) return
    busy = true
    decisionError = null
    try {
      proposal = await proposeDecision(card.id, {
        action: rejecting ? 'reject' : edited ? 'accept_with_edits' : 'accept',
        artifact_id: artifact.id, run_id: card.run.id, checklist, closed: !rejecting && closed,
        artifacts: card.artifacts.map((entry, i) => ({
          artifact_id: entry.id, version: entry.version, sha256: entry.sha256!,
          body: edits[i] && !rejecting ? drafts[i] : undefined,
        })),
        reason: rejecting ? reason.trim() : undefined,
        branch: !rejecting && card.run.code_change ? branch.trim() : undefined,
        acknowledged_context: acknowledged ? card.context_version : undefined,
        ...(rejecting || edited ? choice : {}),
      })
    } catch (cause) {
      decisionError = asError(cause)
    } finally {
      busy = false
    }
  }

  async function finish(result: 'done' | 'cancelled' | 'refresh') {
    proposal = null
    if (!card || result === 'cancelled') return
    if (result === 'refresh') {
      await load(0, card.id, true)
      return
    }
    const id = card.id
    const saved = rejecting ? undefined : { id, body }
    branch = card.run.code_change?.branch ?? ''
    drafts = card.artifacts.map((entry) => entry.body ?? '')
    reason = ''
    onchanged(saved)
    if (rejecting) {
      onitem(id)
      return
    }
    await load(Math.min(index, Math.max(0, total - 2)))
    if (!total && !error) onitem(id)
  }

  function shortcut(event: KeyboardEvent) {
    if (event.key !== 'Enter' || (!event.ctrlKey && !event.metaKey) || event.isComposing || proposal) return
    event.preventDefault()
    void decide(!edited)
  }
</script>

<svelte:window onkeydown={shortcut} onbeforeunload={(event) => { if (dirty) event.preventDefault() }} />
<div class="review-pane" bind:this={pane}>
  {#if error}
    <Failure {error} page onfix={() => refresh()} />
  {:else if card && artifact}
    {#key card.run.id + card.id}
      <article class="sheet review" tabindex="-1" aria-label="验收卡" aria-busy={loading}>
        <header class="toolbar">
          <div class="row muted">
            <button class="icon-button" aria-label="上一张" disabled={!index || busy || loading} onclick={() => allowLeave() && load(index - 1)}>{@html icons.previous}</button>
            <span>{index + 1} / {total}</span>
            <button class="icon-button" aria-label="下一张" disabled={index + 1 >= total || busy || loading} onclick={() => allowLeave() && load(index + 1)}>{@html icons.next}</button>
          </div>
          <div class="row"><span class="truncate">{card.title}</span><button class="text-button" onclick={() => onitem(card!.id)}>打开任务</button></div>
        </header>
        {#if stale}<p class="banner">委托单已修改，请重跑或打回。</p>{/if}
        {#if newContext}
          <p class="banner">关联消息有更新，请先核对新来信。<button class="text-button" onclick={() => onitem(card!.id)}>查看原文</button></p>
          {#each card.changed_messages as change}
            {#if 'removed' in change}
              <p class="muted">已解除 {change.removed} 条来信的关联</p>
            {:else}
              <div class="stack">
                <span class="muted">{change.sender} {shortTime(change.msg_time)}{change.material ? '' : ' · 已标为无新内容'}</span>
                <MessageBody content={change.content} html={change.html} attachments={change.attachments} />
              </div>
            {/if}
          {/each}
        {/if}
        <div class="split">
          <aside class="split-side" aria-label="验收依据">
            <section class="stack">
              <h2 class="section-title">目标</h2>
              <p class="reading">{card.brief.goal}</p>
            </section>
            {#if card.run.code_change}
              <section class="stack">
                <h2 class="section-title">{card.run.code_change.project_name}</h2>
                <p class="muted">基准提交 <code>{card.run.code_change.base.slice(0, 12)}</code></p>
                <label>通过后创建本地分支
                  <input aria-label="本地分支名" spellcheck="false" disabled={busy || rejecting} bind:value={branch} />
                </label>
                {#if !branch.trim()}<p class="field-error">请填写新的分支名。</p>{/if}
              </section>
            {/if}
            <section class="stack">
              <h2 class="section-title">清单<span>{remaining ? '待确认 ' + remaining + ' 项' : '已全部核对'}</span></h2>
              {#each checks as { entry, result } (entry.id)}
                <div class="between">
                  {#if result}
                    {@const tone = result.passed ? 'ok' : 'bad'}
                    <div class="row grow">
                      <span class="dot {tone}" aria-hidden="true"></span><span class="grow">{entry.text}</span>
                      <span class="muted">程序核对 · <span class="state-label {tone}">{result.passed ? '通过' : '未通过'}</span> · {result.reason}</span>
                    </div>
                    {#if !result.passed}
                      <label class="switch"><input type="checkbox" disabled={busy} value={entry.id} bind:group={checklist} aria-label={'仍确认 ' + entry.text} />仍确认</label>
                    {/if}
                  {:else}
                    <label class="switch grow"><input class="manual-check" type="checkbox" aria-label={entry.text} disabled={busy} value={entry.id} bind:group={checklist} />{entry.text}</label>
                    <span class="muted">{checklist.includes(entry.id) ? '已确认' : '由你确认'}</span>
                  {/if}
                </div>
              {/each}
            </section>
          </aside>
          <div class="split-main">
            {#if card.run.code_change}
              {#key card}<ProjectDiff runId={card.run.id} bind:ready={patchReady} />{/key}
            {/if}
            <section class="stack">
              <h2 class="section-title">
                <span>{card.artifacts.length > 1 ? '整批验收 · ' + card.artifacts.length + ' 份' : '交付物'}</span>
                <span class="row">
                  {#each card.artifacts as entry, i (entry.id)}
                    <button class="text-button" disabled={busy || loading} aria-label={entry.name}
                      aria-pressed={selected === i} onclick={() => selected = i}>
                      {entry.name}{#if invalid[i]}<span class="field-error"> · 需修改</span>{:else if edits[i]} · 已修改{/if}
                    </button>
                  {/each}
                </span>
              </h2>
              <div class="between muted">
                <span>第 {artifact.version} 版 · {card.run.agent ? agentLabels[card.run.agent] : 'Agent'} · 上下文第 {artifact.context_version} 版</span>
                {#if edits[selected]}<button class="text-button" disabled={busy} onclick={() => drafts[selected] = artifact!.body ?? ''}>撤销修改</button>{/if}
              </div>
              {#if edits[selected]}
                <details><summary class="muted">查看改动</summary><blockquote>原稿　{artifact.body}</blockquote></details>
              {/if}
              {#if editable}
                <textarea class="artifact" aria-label="编辑交付物" disabled={busy || loading} rows="5" bind:value={drafts[selected]}></textarea>
                {#if invalid[selected]}<p class="field-error">请填写 1 到 20,000 字的交付物。</p>{/if}
              {:else if artifact.kind === 'file'}
                {#key artifact.id}<RunFile runId={card.run.id} {artifact} />{/key}
              {/if}
            </section>
            {#if $showTrace}
              <section class="stack">
                <h2 class="section-title">过程　{card.run.usage.steps} 步 · {duration(card.run.usage.seconds)} · 用量 {card.run.usage.estimated ? '约 ' : ''}{card.run.usage.tokens}
                  <button class="text-button" aria-expanded={expanded} onclick={() => expanded = !expanded}>{expanded ? '收起' : '展开'}</button>
                </h2>
                {#each card.run.open_questions as question}<p class="reading">{question}</p>{/each}
                {#if card.run.panel_warning_seq}
                  <p class="banner">
                    <span>这次运行访问了澄台自身的接口</span>
                    <button class="text-button" onclick={() => expanded = true}>查看命令</button>
                  </p>
                {/if}
                {#if expanded}
                  {#if card.run.summary}<p class="muted">{card.run.summary}</p>{/if}
                  <Timeline run={card.run} />
                {/if}
              </section>
            {:else if card.run.open_questions.length || card.run.panel_warning_seq}
              <section class="stack">
                {#each card.run.open_questions as question}<p class="reading">{question}</p>{/each}
                {#if card.run.panel_warning_seq}<p class="banner"><span>这次运行访问了澄台自身的接口</span></p>{/if}
              </section>
            {/if}
          </div>
        </div>
        <footer class="decision stack">
          {#if decisionError}<Failure error={decisionError} onfix={() => load(0, card?.id, true)} />{/if}
          {#if rejecting}
            <label>打回理由<textarea rows="3" bind:this={reasonInput} disabled={busy} aria-label="打回理由" bind:value={reason}></textarea></label>
            <div class="learning-save">
              <LearningChoice bind:choice bind:invalid={invalidChoice} {busy} rejectReason={reason} hasSource={card.has_source} />
              <div class="actions">
                <button class="secondary" disabled={busy} onclick={cancelReject}>取消打回</button>
                <button class="secondary" disabled={!reason.trim() || busy || loading || invalidChoice} onclick={() => decide(false)}>确认打回</button>
              </div>
            </div>
          {:else}
            {#if newContext}
              <label class="switch"><input type="checkbox" disabled={busy} bind:checked={acknowledged} />已核对新来信</label>
            {/if}
            <div class="between" class:learning-save={edited}>
              <div class="row">
                <button class="secondary" disabled={busy || loading} onclick={reject}>打回重做</button>
                {#if !stale}
                  <button class="icon-button" disabled={busy} aria-label="更多" aria-expanded={more} onclick={() => more = !more}>{@html icons.more}</button>
                  {#if more}<button class="text-button" disabled={busy} onclick={() => onitem(card!.id, true)}>转人工</button>{/if}
                {/if}
              </div>
              {#if edited}
                <LearningChoice bind:choice bind:invalid={invalidChoice} {busy} hasSource={card.has_source} />
              {/if}
              <div class="actions">
                {#if !edited}<button class="secondary" disabled={!ready} onclick={() => decide(false)}>通过</button>{/if}
                <button class:primary={!proposal} class:secondary={!!proposal} disabled={!ready} onclick={() => decide(!edited)}>{edited ? '修改后通过' : '通过并完成'}</button>
              </div>
            </div>
          {/if}
        </footer>
      </article>
    {/key}
  {:else if loading}
    <div class="skeleton" role="status" aria-label="正在读取验收队列"><div></div><div></div><div></div></div>
  {:else}
    <div class="sheet wide review-idle">
      <div class="board">
        <div class="today-list board-main">
          <section class="block" aria-label="待验收">
            <div class="empty">
              {@html icons.review}<h2>暂无待验收任务</h2>
              <p>任务交付后会出现在这里。</p>
              <button class="secondary" onclick={() => refresh()}>刷新</button>
            </div>
          </section>
        </div>
        <div class="today-list board-side">
          <section class="block" aria-label="正在运行">
            <h3 class="section-title">正在运行<span>{running.length}</span></h3>
            {#each running as row (row.item_id)}
              <button class="today-row" onclick={() => onitem(row.item_id)}>
                <span class="today-main"><span class="dot active" aria-hidden="true"></span><span class="today-name">{row.title}</span></span>
                <span class="today-meta muted">{row.state === 'queued' ? '排队中' : row.started_at ? shortTime(row.started_at) + ' 开始' : '运行中'}</span>
              </button>
            {:else}<div class="blank">{@html icons.task}<p>没有正在运行的任务</p></div>{/each}
          </section>
          <section class="block" aria-label="最近完成">
            <h3 class="section-title">最近完成的任务</h3>
            {#each finished as row (row.id)}
              <button class="today-row" onclick={() => onitem(row.id)}>
                <span class="today-main"><span class="today-name">{row.sensitive ? '涉密内容' : row.title}</span></span>
                <span class="today-meta muted">{shortTime(row.updated_at)} 更新</span>
              </button>
            {:else}<div class="blank">{@html icons.check}<p>还没有完成的任务</p></div>{/each}
          </section>
        </div>
      </div>
    </div>
  {/if}
</div>
{#if proposal && card}<Confirm {proposal} title={card.title} onclose={finish} />{/if}

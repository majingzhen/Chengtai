<script lang="ts">
  import { tick, untrack } from 'svelte'
  import { actOnItem, agentLabels, answerCheckpoint, assignedAgent, budgetSummary, cancelRun, getItem, kinds, propose, resumeRun,
    saveArtifact, saveBrief, setProject, startRun, linkMessage, listMessages, setWaiting, unlinkMessage, type Summary, type Learning,
    type Artifact, type Budget, type Contract, type Item, type ItemAction, type Proposal } from './api'
  import { asError, destination, itemState, priorityState, senderName, shortTime, sourceName, toast } from './display'
  import { icons } from './icons'
  import Brief from './Brief.svelte'
  import ProjectPicker from './ProjectPicker.svelte'
  import RunStatus from './RunStatus.svelte'
  import RunFile from './RunFile.svelte'
  import Confirm from './Confirm.svelte'
  import Failure from './failure.svelte'
  import ItemForm from './item_form.svelte'
  import LearningChoice from './learning_choice.svelte'
  import ThreadSummary from './thread_summary.svelte'
  import MessageBody from './MessageBody.svelte'

  let { item, busy = $bindable(), editing = $bindable(), dirty = $bindable(), onback, onchange,
    preferences, handwrite, onreview, onsettings }: {
    item: Item
    busy: boolean
    editing: boolean
    dirty: boolean
    onback: () => void
    onchange: (updated: Item) => void
    handwrite: boolean
    onreview: (id: string) => void
    onsettings: (group: '模型' | '涉密与来源' | '本地 Agent' | '项目') => void
    preferences: string[]
  } = $props()
  const active = $derived(item.status === 'pending' || item.status === 'in_progress')
  const writable = $derived(active || item.status === 'rejected' || item.status === 'review')
  const endpoint = $derived(item.sensitive ? null : item.delegate_endpoint)
  const agent = $derived(assignedAgent(item.brief?.permissions[0]))
  const canDelegate = $derived(!item.sensitive && (!!endpoint || item.enabled_agents.length > 0))
  const projectInput = $derived(item.brief?.inputs.find((entry) => entry.kind === 'project'))
  const currentProject = $derived(item.project.current)
  const projectReady = $derived(!projectInput || (currentProject?.id === projectInput.id &&
    currentProject.version === projectInput.version && currentProject.git && currentProject.available))
  const inputFiles = $derived(item.brief?.inputs.filter((entry) => ['file', 'attachment', 'upload'].includes(entry.kind)) ?? [])
  const available = $derived(agent ? item.enabled_agents.includes(agent) && projectReady : !!endpoint)
  const canReview = $derived(!item.sensitive && item.status === 'review')
  const stale = $derived(canReview && item.brief?.version !== item.latest_run?.brief_version)
  const newContext = $derived(!!item.latest_run && !item.active_run && item.latest_run.brief_version === item.brief?.version &&
    item.latest_run.context_version !== item.context_version)
  let options = $state<Summary[] | null>(null)
  let cursor = $state<string | null>(null)
  let mergeId = ''
  let more = $state(false)
  let waiting = $state(false)
  let who = $state('')
  let what = $state('')
  let identity = $state<string | null>(null)
  const wake = $derived(item.messages.find((message) => message.id === item.woke_message_id))
  const senders = $derived([...new Map(item.messages.filter((m) => m.direction === 'in' && m.sender)
    .map((m) => [m.sender_id ?? m.sender, m])).values()])
  const feedback = $derived(item.verdicts.find((verdict) => verdict.run_id === item.latest_run?.id && verdict.action === 'reject'))
  let budget = $state<Budget | null>(null)
  let manual = $state(untrack(() => handwrite || (item.status === 'in_progress' && item.artifacts.at(-1)?.author === 'user' && !item.final)))
  const progress = $derived(itemState(item))
  const initial = untrack(() => item.artifacts.at(-1))
  const names = $derived([...new Set(item.artifacts.map((artifact) => artifact.name))])
  let name = $state(initial?.name ?? '回复草稿')
  let body = $state(initial?.body ?? '')
  const current = $derived(item.artifacts.filter((entry) => entry.name === name.trim()).at(-1))
  const accepted = $derived(item.verdicts.some((entry) => current && entry.artifact_ids.includes(current.id) && entry.action !== 'reject'))
  const changed = $derived(body !== (current?.body ?? '') || (!current && name !== '回复草稿'))
  const showEditor = $derived(item.kind === 'task' && !editing && !budget && !item.active_run &&
    ((writable && !stale && (manual || (!canDelegate && !canReview))) || changed))
  const staleHandwriting = $derived(current?.author === 'user' && !accepted && current.context_version !== item.context_version)
  const ready = $derived(item.status === 'in_progress' && current?.author === 'user' && !accepted && !changed && !staleHandwriting)
  let revealed = $state(false)
  const source = $derived(item.messages.find((message) => message.role === 'primary') ?? item.messages[0])
  const repeatsTitle = $derived(item.kind === 'task' && !item.sensitive && item.messages.length === 1 &&
    source?.role === 'primary' && !source.html && !source.attachments?.length && source.content.trim() === item.title)
  let expandedOriginal = $state(false)
  let skipping = $state(false)
  let cancelling = $state(false)
  let choice = $state<Learning>({ learn: 'once' })
  let invalidChoice = $state(false)
  let proposal = $state<Proposal | null>(null)
  let message = $state('')
  let pendingLearning = $state(false)
  let error = $state<Error | null>(null)
  let validation = $state('')
  let copyError = $state(false)
  let comparing = $state(false)
  let editor = $state<HTMLTextAreaElement>()
  let finalText = $state<HTMLTextAreaElement>()
  let selectedFinal = $state<string>()
  const final = $derived(item.finals.find((entry) => entry.id === selectedFinal) ?? item.final)
  let editorName = $state<HTMLInputElement>()
  let lastAction: () => Promise<void>
  const notify = toast()
  $effect(() => { if (!editing && !budget) dirty = showEditor && changed })

  function selectArtifact(artifact: Artifact | undefined) {
    name = artifact?.name ?? '回复草稿'
    body = artifact?.body ?? ''
    comparing = false
    error = null
    validation = ''
  }

  function changeName(value: string) {
    if (changed && !window.confirm('放弃未保存的交付物修改？')) return
    selectArtifact(item.artifacts.filter((entry) => entry.name === value).at(-1))
  }

  export function collapse() {
    if (busy || proposal) return true
    if (skipping || cancelling) { skipping = cancelling = false; return true }
    if (waiting || more) { waiting = more = false; return true }
    if (budget) { closeBrief(); return true }
    if (editing) { cancelEdit(); return true }
    if (revealed) { revealed = false; return true }
    if (expandedOriginal) { expandedOriginal = false; return true }
    return false
  }

  function cancelEdit() {
    if (dirty && !window.confirm('放弃未保存的修改？')) return
    editing = false
    dirty = false
  }

  function closeBrief() {
    if (dirty && !window.confirm('放弃未保存的委托单修改？')) return false
    budget = null
    dirty = false
    error = null
    return true
  }

  function openBrief() {
    budget = item.brief?.constraints ?? item.default_budget
  }

  function delegate() {
    if (item.active_run || busy || dirty) return
    if (!item.brief || newContext || !available) return openBrief()
    return perform(startSaved)
  }

  async function startSaved() {
    if (!item.brief || item.active_run) return
    try {
      await startRun(item.id, item.version, item.brief.version)
    } catch (cause) {
      await reload()
      lastAction = startSaved
      throw cause
    }
    manual = false
    await reload()
  }

  function submitBrief(form: Contract, start: boolean) {
    return perform(async () => {
      const saved = await saveBrief(item, form)
      budget = null
      dirty = false
      manual = false
      if (start) {
        try {
          await startRun(item.id, saved.version, saved.brief_version)
        } catch (cause) {
          await reload()
          lastAction = startSaved
          throw cause
        }
      }
      await reload()
    })
  }

  function stopRun(handwrite = false) {
    return perform(async () => {
      if (item.active_run) await cancelRun(item.active_run.id)
      manual = handwrite
      await reload()
    })
  }

  function writeManually() {
    if (item.active_run) return stopRun(true)
    manual = true
    error = null
    void tick().then(() => editor?.focus())
  }

  async function perform(action: () => Promise<void>) {
    if (busy) return
    busy = true
    error = null
    lastAction = action
    try {
      await action()
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  async function reload(preserve = false, saved?: string) {
    // 写入已经提交。读取失败时只重试读取，避免再次写入。
    lastAction = () => reload(preserve, saved)
    const fresh = await getItem(item.id)
    onchange(fresh)
    selectedFinal = undefined
    copyError = false
    if (preserve) comparing = true
    else selectArtifact(saved ? fresh.artifacts.find((entry) => entry.id === saved) : fresh.artifacts.at(-1))
  }

  function repair(action: string) {
    if (action === 'confirm_merge') return attach(mergeId, true)
    if (action === 'retry') return perform(lastAction)
    if (action === 'open_models') return onsettings('模型')
    if (action === 'open_sensitive') return onsettings('涉密与来源')
    if (action === 'open_agent') return onsettings('本地 Agent')
    if (action === 'edit_brief') return budget ? undefined : openBrief()
    if (action === 'edit_input') return editor?.focus()
    if (budget && !closeBrief()) return
    return perform(() => reload(dirty))
  }

  function editWait() {
    const sender = senders.length === 1 ? senders[0] : null
    who = item.waiting_who ?? sender?.sender ?? ''
    identity = item.waiting_who ? item.waiting_who_id : sender?.sender_id ?? null
    what = item.waiting_what ?? ''
    more = false
    waiting = true
  }

  function saveWait(mode: 'set' | 'continue' | 'stop') {
    return perform(async () => {
      await setWaiting(item, mode === 'stop' ? 'stop_waiting' : 'wait', mode === 'set' ? {
        waiting_who: who.trim(), waiting_who_id: identity, waiting_what: what.trim(),
      } : undefined)
      waiting = more = false
      await reload()
    })
  }

  function chooseMessage(more = false) {
    return perform(async () => {
      const page = await listMessages('all', more ? cursor : null)
      const choices = page.items.filter((row) => !item.messages.some((entry) => entry.id === row.id))
      options = more && options ? [...options, ...choices] : choices
      cursor = page.next_cursor
    })
  }

  function attach(id: string, confirm = false) {
    return perform(async () => {
      mergeId = id
      await linkMessage(item, id, confirm)
      options = null
      await reload()
    })
  }

  function detach(id: string) {
    return perform(async () => {
      await unlinkMessage(item, id)
      await reload()
    })
  }

  function repairRun(action: string) {
    if (action === 'open_agent') return onsettings('本地 Agent')
    if (action !== 'retry') return repair(action)
    if (agent) return delegate()
    if (!endpoint) return onsettings('模型')
    return delegate()
  }

  function answerRun(seq: number, answer: string) {
    return perform(async () => {
      if (!item.latest_run) return
      await answerCheckpoint(item.latest_run.id, seq, answer)
      await reload()
    })
  }

  function resumeLatest() {
    return perform(async () => {
      if (!item.latest_run) return
      await resumeRun(item.latest_run.id)
      await reload()
    })
  }

  function act(action: ItemAction) {
    return perform(async () => {
      const result = await actOnItem(item, action, action === 'skip' ? choice : undefined)
      skipping = false
      cancelling = false
      if (action === 'cancel') notify('已取消', (text) => message = text)
      else if (result.learning === 'pending') notify('已跳过，偏好等待同步', (text) => message = text)
      await reload()
    })
  }

  function save() {
    if (!name.trim()) {
      validation = '请填写交付物名称。'
      editorName?.focus()
      return
    }
    if (!body.trim() || Array.from(body).length > 20000) {
      validation = body.trim() ? '交付物不能超过 20,000 字。' : '请输入交付物正文。'
      editor?.focus()
      return
    }
    return perform(async () => {
      const saved = await saveArtifact(item, name, body)
      pendingLearning = saved.learning === 'pending'
      await reload(false, saved.artifact_id)
    })
  }

  function decide(closed: boolean) {
    const target = current
    if (!ready || !target || proposal) return
    return perform(async () => { proposal = await propose(item, target, closed) })
  }

  function shortcut(event: KeyboardEvent, closed = true) {
    if (event.key !== 'Enter' || (!event.ctrlKey && !event.metaKey) || event.isComposing || proposal) return
    event.preventDefault()
    if (ready) void decide(closed)
  }

  function finish(result: 'done' | 'cancelled' | 'refresh') {
    proposal = null
    if (result === 'cancelled') return
    void perform(async () => {
      await reload()
      if (result === 'done') {
        notify('定稿已保存', (text) => message = text)
        await tick()
        finalText?.focus()
      }
    })
  }

  async function copy() {
    if (!final?.body) return
    copyError = false
    try {
      await navigator.clipboard.writeText(final.body)
      notify('已复制', (text) => message = text)
    } catch {
      message = ''
      copyError = true
      finalText?.focus()
      finalText?.select()
    }
  }
</script>

<div class="toolbar">
  <div class="row muted">
    <button class="text-button back" disabled={busy} onclick={onback}>返回{kinds[item.kind]}</button>
    <span>{sourceName(item.source)}{item.source ? ' · 收件箱' : kinds[item.kind]}</span>
  </div>
  <div class="row">
  {#if active && !editing && !budget && !waiting}
    <button class="text-button" disabled={busy || dirty} onclick={() => { editing = true; error = null }}>编辑</button>
  {/if}
  {#if (writable || item.waiting_who) && !editing && !budget && !waiting}
    <button class="icon-button" aria-label="更多" aria-expanded={more} disabled={busy || dirty} onclick={() => more = !more}>{@html icons.more}</button>
  {/if}
  </div>
</div>
<div class="sheet wide">
  <div class="split">
    <div class="split-main">
      {#if more}
        <div class="actions">
          {#if writable}<button class="text-button" onclick={editWait}>{@html icons.wait}标记在等谁</button>{/if}
          {#if item.waiting_who && !wake}<button class="text-button" disabled={busy} onclick={() => saveWait('stop')}>结束等待</button>{/if}
        </div>
      {/if}
      {#if wake && !waiting}
        <div class="banner between">
          <span>{item.status === 'done' ? senderName(wake) : item.waiting_who} {shortTime(wake.msg_time)} 回复了</span>
          <div class="row">
            {#if item.status === 'done'}
              <button class="text-button" disabled={busy || editing || dirty} onclick={() => saveWait('stop')}>知道了</button>
              <button class="text-button" disabled={busy || editing || dirty} onclick={() => act('reopen')}>重新打开</button>
            {:else}
            <button class="text-button" disabled={busy || editing || dirty || !!budget} onclick={() => saveWait('stop')}>结束等待</button>
            {#if writable}<button class="text-button" disabled={busy || editing || dirty || !!budget} onclick={() => saveWait('continue')}>继续等</button>{/if}
            {/if}
          </div>
        </div>
      {/if}
      <div class="stack">
        <div class="title-row">
          {#if item.kind === 'todo'}
            {#if active}
              <button type="button" class="todo-check" role="checkbox" aria-checked="false" aria-label="完成待办"
                disabled={busy || editing || dirty || !!budget || waiting || !!proposal}
                onclick={() => act('complete')}></button>
            {:else if item.status === 'done'}
              <span class="todo-check done" aria-hidden="true">{@html icons.check}</span>
            {:else if item.status === 'skipped' || item.status === 'cancelled'}
              <span class="todo-check idle" aria-hidden="true"><span class="dash"></span></span>
            {/if}
          {/if}
          <h1 class:struck={item.kind === 'todo' && item.status === 'done'}>{item.title}</h1>
        </div>
        <div class="status">
          <span class="dot {progress.tone}" aria-hidden="true"></span>
          <span><span class="state-label {progress.tone}">{progress.label}</span> · {kinds[item.kind]}
            {#if item.due_at}
              · <time datetime={item.due_at} class:overdue={progress.overdue}>{shortTime(item.due_at, true)} 截止{progress.overdue ? ' · 已逾期' : ''}</time>
            {/if}
            {item.sensitive ? ' · 涉密' : ''}
          </span>
        </div>
      </div>
      {#if item.issue?.closed}
        <p class="banner" role="status">{item.issue.key} 已在 GitHub 关闭。请核对进展后决定是否完成本地事项。</p>
      {/if}
      {#if waiting}
        <form class="stack" onsubmit={(event) => { event.preventDefault(); if (who.trim()) void saveWait('set') }}>
          <label>在等谁<input bind:value={who} disabled={busy} oninput={(event) => {
            const matches = senders.filter((m) => m.sender === event.currentTarget.value.trim())
            identity = matches.length === 1 ? matches[0].sender_id : null
          }} /></label>
          {#if senders.length > 1}
            <div class="row">
              {#each senders as person}
                <button class="text-button" type="button" onclick={() => { who = person.sender!; identity = person.sender_id }}>
                  {person.sender}{person.sender_id ? ' · ' + person.sender_id : ''}
                </button>
              {/each}
            </div>
          {/if}
          <label>等什么<input bind:value={what} disabled={busy} /></label>
          <div class="actions">
            <button class="secondary" type="button" disabled={busy} onclick={() => waiting = false}>取消</button>
            <button class="primary" disabled={busy || !who.trim()}>保存等待</button>
          </div>
        </form>
      {/if}
      {#if editing}
        <ItemForm {item} kind={item.kind} bind:busy bind:dirty oncancel={cancelEdit} onsaved={() => {
          editing = false
          dirty = false
          void perform(() => reload())
        }} />
      {:else if item.note}
        <section class="stack"><h2 class="section-title">说明</h2><p class="reading">{item.note}</p></section>
      {/if}
      {#if item.messages.length}
        <section class="stack">
          <h2 class="section-title">
            原文　{item.messages.length}
            {#if item.sensitive}
              <button class="text-button" aria-expanded={revealed} onclick={() => revealed = !revealed}>{revealed ? '隐藏正文' : '显示正文'}</button>
            {:else if repeatsTitle}
              <button class="text-button" aria-expanded={expandedOriginal} onclick={() => expandedOriginal = !expandedOriginal}>
                {expandedOriginal ? '收起原文' : '展开原文'}
              </button>
            {/if}
          </h2>
          {#if !item.sensitive || revealed}
            {#if !item.sensitive}
              {#each item.messages.filter((m, i, rows) => rows.findIndex(row => row.source === m.source &&
                row.account_id === m.account_id && row.chat_id === m.chat_id) === i) as messageThread (messageThread.id)}
                <ThreadSummary thread={messageThread} />
              {/each}
            {/if}
            <div class="originals block" hidden={repeatsTitle && !expandedOriginal}>
              {#each item.messages as original (original.id)}
                <div class="stack">
                  <div class="between muted">
                    <span>{senderName(original)} · <time datetime={original.msg_time}>{shortTime(original.msg_time)}</time>{original.material ? '' : ' · 无新内容'}</span>
                    {#if writable && original.role === 'related' && !editing && !budget}
                      <button class="text-button" disabled={busy || dirty} onclick={() => detach(original.id)}>解除关联</button>
                    {/if}
                  </div>
                  <MessageBody content={original.content} html={original.html} attachments={original.attachments} />
                </div>
              {/each}
            </div>
          {/if}
        </section>
      {/if}
      {#if !editing && final}
        <section class="stack">
          {#if item.finals.length > 1}
            <div class="row" aria-label="本次全部定稿">
              <span class="muted">全部定稿 · {item.finals.length} 份</span>
              {#each item.finals as entry (entry.id)}
                <button class="text-button" aria-pressed={final.id === entry.id} onclick={() => {
                  selectedFinal = entry.id
                  copyError = false
                }}>{entry.name}</button>
              {/each}
            </div>
          {/if}
          <h2 class="section-title">
            <span class="truncate">定稿 · {final.name} · 第 {final.version} 版</span>
            {#if final.body !== null}<button class="text-button" onclick={copy}>复制定稿</button>{/if}
          </h2>
          {#if final.body !== null}
            <textarea class="final-copy" readonly aria-label="定稿" rows="4" bind:this={finalText} value={final.body}></textarea>
            {#if copyError}<p class="banner" role="alert">无法访问剪贴板，请选中定稿文字手动复制。</p>{/if}
          {:else if final.run_id}
            {#key final.id}<RunFile runId={final.run_id} artifact={final} />{/key}
          {:else}
            <p class="muted">文件交付物　{final.path}</p>
          {/if}
        </section>
      {/if}
      {#if item.kind === 'task' && !editing && !item.sensitive}
        {#if budget}
          <Brief {item} {endpoint} {busy} initialBudget={budget} bind:dirty oncancel={closeBrief} onsave={submitBrief} />
        {:else if item.brief}
          <section class="stack">
            <h2 class="section-title">委托单 · 第 {item.brief.version} 版
              {#if writable && canDelegate}
                <button class="text-button" disabled={busy || dirty} onclick={openBrief}>编辑委托单</button>
              {/if}
            </h2>
            {#if item.brief.goal !== item.title}<p class="reading">{item.brief.goal}</p>{/if}
            {#if projectInput}
              <p class="muted">修改项目代码　{projectReady ? currentProject?.name + ' · ' + (currentProject?.default_branch || 'HEAD') : '项目已变更，请重新确认委托单'}</p>
            {/if}
            {#if inputFiles.length}<p class="muted">输入文件　{inputFiles.length} 份</p>{/if}
            <p class="muted">交付物　{item.brief.deliverables.map((entry) => entry.name).join(' · ')}{projectInput ? ' · 代码补丁' : ''}</p>
            <p class="muted">运行预算　{budgetSummary(item.brief.constraints)}</p>
            <p class="muted">验收标准　{item.brief.acceptance.length} 条，其中 {item.brief.acceptance.filter((entry) => entry.type === 'auto').length} 条由程序核对</p>
            {#if agent}
              <span class="row muted">执行方式　交给 {agentLabels[agent]} · {available ? '可读本机文件、可联网' : '当前不可用'}{@html icons.external}</span>
            {:else if endpoint}
              <span class="row muted">权限　模型　内容发往 {destination(endpoint)}{#if endpoint.external}{@html icons.external}{/if}</span>
            {:else}
              <span class="row muted">权限　模型　内容发往 未配置的模型端点</span>
            {/if}
          </section>
        {/if}
        {#if item.latest_run}
          {#key item.latest_run.id + item.latest_run.state}
            <RunStatus initial={item.latest_run} busy={busy || !!budget || dirty} retryable={item.status === 'rejected' && !showEditor}
              onfinish={() => perform(() => reload())} oncancel={() => stopRun()} onfix={repairRun}
              onanswer={answerRun} onresume={resumeLatest} onrestart={delegate} />
          {/key}
        {/if}
        {#if feedback && item.status === 'rejected'}<p class="banner">打回理由　{feedback.reason}</p>{/if}
        {#if stale}<p class="banner">委托单已修改，请重跑或打回。</p>{/if}
        {#if newContext}<p class="banner">关联消息有更新，重跑前请核对委托单输入。</p>{/if}
        {#if writable && !canDelegate}
          <p class="row muted">要委托任务，请先配置执行方式。
            <button class="text-button" onclick={() => onsettings('本地 Agent')}>本地 Agent 设置</button>
            <button class="text-button" onclick={() => onsettings('模型')}>模型设置</button>
          </p>
        {/if}
      {/if}
      {#if showEditor}
        <section class="stack">
          <h2 class="section-title">
            <span>手写交付物{#if current} · 第 {current.version} 版 · {current.author === 'agent' ? 'Agent' : '你'} · 上下文第 {current.context_version} 版{/if}</span>
            {#if current && !changed && accepted}<span>已定稿</span>{/if}
          </h2>
          {#if staleHandwriting}<p class="banner">关联消息有更新，请核对原文后重新保存交付物。</p>{/if}
          {#if item.sensitive}<p class="muted">涉密事项只能手写</p>
          {:else if preferences.length}<p class="muted">写作偏好　{preferences.join('、')}</p>{/if}
          {#if names.length > 1}
            <div class="row">
              {#each names as option}
                <button class="text-button" disabled={busy || name === option} onclick={() => changeName(option)}>{option}</button>
              {/each}
            </div>
          {/if}
          {#if comparing && current}
            <p class="muted">最新交付物 · 第 {current.version} 版，请核对后再保存。</p>
            <blockquote>{current.body ?? ''}</blockquote>
          {/if}
          <input aria-label="交付物名称" onkeydown={shortcut} placeholder="交付物名称" disabled={busy || !writable} bind:this={editorName} bind:value={name}
            aria-invalid={!!validation && !name.trim()} oninput={() => validation = ''} />
          {#if validation && !name.trim()}<p class="field-error" role="alert">{validation}</p>{/if}
          <textarea class="artifact" aria-label="交付物正文" onkeydown={shortcut} rows="5" placeholder="写下交付物正文" readonly={!writable}
            disabled={busy} bind:this={editor} bind:value={body} aria-invalid={!!validation && !!name.trim()}
            oninput={() => validation = ''}></textarea>
          {#if validation && name.trim()}<p class="field-error" role="alert">{validation}</p>{/if}
          {#if pendingLearning}<p class="banner" role="alert">修正已保存，偏好等待同步。请打开偏好设置检查文件。</p>{/if}
        </section>
      {/if}
      {#if error}<Failure {error} {busy} onfix={repair} />{/if}
      {#if cancelling && !editing && !waiting}
        <section class="block" aria-labelledby="cancel-title">
          <h2 id="cancel-title" class="section-title">取消{kinds[item.kind]}</h2>
          <p class="reading">「{item.title}」将标为已取消{#if item.active_run}，正在进行的运行会被停止{/if}，之后不能再修改或委托。可在{kinds[item.kind]}的「全部」中查看。</p>
          <div class="actions">
            <button class="secondary" disabled={busy} onclick={() => cancelling = false}>返回</button>
            <button class="secondary" disabled={busy} onclick={() => act('cancel')}>确认取消</button>
          </div>
        </section>
      {:else if skipping && !editing && !waiting}
        <section class="block" aria-labelledby="skip-title">
          <h2 id="skip-title" class="section-title">跳过待办</h2>
          <p class="reading">「{item.title}」将标为已跳过，可在待办的「全部」中查看。</p>
          <div class="learning-save">
            <LearningChoice bind:choice bind:invalid={invalidChoice} {busy} content={source?.content} category="info"
              hasSource={!!source} sensitive={item.sensitive} />
            <div class="actions">
              <button class="secondary" disabled={busy} onclick={() => skipping = false}>取消</button>
              <button class="secondary" disabled={busy || invalidChoice} onclick={() => act('skip')}>确认跳过</button>
            </div>
          </div>
        </section>
      {:else if writable && !editing && !budget && !waiting}
        <div class="actions">
          <button class="secondary" disabled={busy} onclick={() => { cancelling = true; error = null }}>取消{kinds[item.kind]}</button>
          {#if item.status === 'pending' && (item.kind === 'todo' || showEditor)}
            <button class="secondary" disabled={busy || dirty} onclick={() => act('start')}>开始处理</button>
          {/if}
          {#if showEditor && (canDelegate || canReview)}
            <button class="text-button" disabled={busy || dirty} onclick={() => manual = false}>退出手写</button>
          {/if}
          {#if item.kind === 'todo'}
            <button class="secondary" disabled={busy} onclick={() => {
              choice = { learn: 'once', term: source?.suggested_term ?? '' }
              skipping = true
            }}>跳过</button>
            <button class="secondary" disabled={busy} onclick={() => act('promote')}>转为任务</button>
          {:else if !showEditor}
            {#if !stale}
              <button class="secondary" disabled={busy} onclick={writeManually}>{item.active_run ? '取消运行并改为手写' : '改为手写'}</button>
            {/if}
            {#if canReview && (stale || newContext) && canDelegate}<button class="secondary" disabled={busy} onclick={delegate}>重跑</button>{/if}
            {#if canReview}
              <button class="primary" disabled={busy} onclick={() => onreview(item.id)}>去验收</button>
            {:else if !item.active_run && canDelegate}
              <button class="primary" disabled={busy} onclick={delegate}>{item.status === 'rejected' ? '重做' : '委托'}</button>
            {/if}
          {:else if ready}
            <button class="secondary" onkeydown={(event) => shortcut(event, false)} disabled={busy} onclick={() => decide(false)}>通过</button>
            <button class:primary={!proposal} class:secondary={!!proposal} onkeydown={shortcut} disabled={busy} onclick={() => decide(true)}>通过并完成</button>
          {:else}
            {#if changed && item.artifacts.length}
              <button class="secondary" disabled={busy} onclick={() => selectArtifact(item.artifacts.at(-1))}>撤销修改</button>
            {/if}
            <button class="primary" disabled={busy || (!changed && !staleHandwriting && current?.author !== 'agent' && item.status !== 'rejected')}
              aria-busy={busy} onclick={save}><span>保存交付物</span></button>
          {/if}
        </div>
      {/if}
    </div>
    <aside class="split-side" aria-label="事项信息">
      <section class="stack" aria-label="基本信息">
        <h2 class="section-title">基本信息</h2>
        <dl class="facts">
          <dt>优先级</dt><dd><span class="channel priority {item.priority}">{priorityState(item.priority).label}</span></dd>
          {#if !item.due_at}<dt>截止</dt><dd class="muted">没有设置</dd>{/if}
          {#if item.waiting_who && item.waiting_since}
            <dt>等待</dt><dd><span class="state-label wait">等{item.waiting_who}回复 · 自 {shortTime(item.waiting_since)}</span>
              {#if item.waiting_what}<div>{item.waiting_what}</div>{/if}</dd>
          {/if}
          <dt>来源</dt><dd>{sourceName(item.source)}</dd>
          <dt>创建</dt><dd>{shortTime(item.created_at, true)}</dd>
          <dt>更新</dt><dd>{shortTime(item.updated_at, true)}</dd>
        </dl>
      </section>
      <ProjectPicker {item} readonly={!writable} disabled={busy || editing || dirty || !!budget || waiting}
        onchoose={(id, remember) => perform(async () => {
          await setProject(item, id, remember)
          await reload()
        })} />
      {#if !item.project.registered && !item.project.current}
        <section class="stack" aria-label="所属项目">
          <h2 class="section-title">项目</h2>
          <p class="muted">登记项目后，来信会对应到本机文件夹。</p>
          <div class="row"><button class="text-button" disabled={busy || editing || dirty} onclick={() => onsettings('项目')}>登记项目</button></div>
        </section>
      {/if}
      {#if writable && !editing && !budget && (!item.sensitive || revealed || !item.messages.length)}
        <section class="stack" aria-label="关联消息">
          {#if options}
            <h2 class="section-title">关联一条消息<button class="text-button" onclick={() => { options = null; error = null }}>取消</button></h2>
            {#each options as row}
              <button class="text-button truncate" disabled={busy || dirty} onclick={() => attach(row.id)}
                aria-label={'关联「' + row.summary + '」'}>{shortTime(row.msg_time)} · {senderName(row)} · {row.summary}</button>
            {:else}<p class="muted">本页没有其他消息。</p>{/each}
            {#if cursor}<button class="text-button" disabled={busy} onclick={() => chooseMessage(true)}>加载更多</button>{/if}
          {:else}
            <h2 class="section-title">关联消息<span>{item.messages.length}</span></h2>
            {#if !item.messages.length}<p class="muted">还没有关联的消息。</p>{/if}
            <div class="row"><button class="text-button" disabled={busy || dirty} onclick={() => chooseMessage()}>{@html icons.link}关联一条消息</button></div>
          {/if}
        </section>
      {/if}
    </aside>
  </div>
</div>
{#if proposal}<Confirm {proposal} title={item.title} onclose={finish} />{/if}
{#if message}
  <div class="toast row" role="status">{message}{#if message === '定稿已保存'}<button class="text-button" onclick={copy}>复制</button>{/if}</div>
{/if}

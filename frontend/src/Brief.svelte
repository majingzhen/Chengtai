<script lang="ts">
  import { untrack } from 'svelte'
  import { agentLabels, agentNames, assignedAgent, budgetSummary, uploadInput, validBudget, type Budget, type Contract, type Criterion,
    type Destination, type ExecutionMode, type Item, type UploadedInput } from './api'
  import BudgetFields from './BudgetFields.svelte'
  import { asError, destination, senderName, shortTime } from './display'
  import { icons } from './icons'

  let { item, initialBudget, endpoint, busy, dirty = $bindable(), oncancel, onsave }: {
    item: Item
    initialBudget: Budget
    endpoint: Destination | null
    busy: boolean
    dirty: boolean
    oncancel: () => void
    onsave: (contract: Contract, delegate: boolean) => void
  } = $props()

  const initial = untrack(() => item.brief)
  const issue = untrack(() => item.issue)
  const initialMode = untrack((): ExecutionMode => initial?.permissions[0] ??
    ((endpoint && !issue) || !item.enabled_agents.length ? 'model' : `agent.${item.enabled_agents[0]}`))
  let mode = $state<ExecutionMode>(initialMode)
  const agent = $derived(assignedAgent(mode))
  const available = $derived(agent ? item.enabled_agents.includes(agent) : !!endpoint)
  let goal = $state(initial?.goal ?? (issue
    ? '修复 ' + issue.key + ' · ' + issue.title + '。如缺少复现条件，请先提问。' : untrack(() => item.title)))
  const messages = $derived(item.messages.filter((message) => !message.bulk && !message.sensitive))
  let inputs = $state(untrack(() => messages.filter((message) => {
    if (!initial) return !issue || issue.message_id === message.id
    return initial.inputs.some((entry) => entry.kind === 'message' && entry.id === message.id) ||
      (!issue && message.new_material && initial.version === item.latest_run?.brief_version)
  }).map((entry) => entry.id)))
  let files = $state(untrack(() => (initial?.inputs ?? [])
    .filter((entry): entry is { kind: 'file'; path: string } => entry.kind === 'file')
    .map((entry) => ({ id: crypto.randomUUID(), path: entry.path }))))
  let budget = $state<Budget>(untrack(() => ({ ...initialBudget, max_file_bytes: initialBudget.max_file_bytes ?? null })))
  let budgetOpen = $state(untrack(() => item.latest_run?.failure?.code === 'budget_exceeded'))
  let uploads = $state<UploadedInput[]>(initial?.inputs.filter((entry) => entry.kind === 'upload') ?? [])
  let picker = $state<HTMLInputElement>()
  let uploading = $state(false)
  let uploadError = $state('')
  const linked = $derived(messages.flatMap((message) => message.attachments))
  let attachmentIds = $state(untrack(() => linked.filter((file) =>
    initial?.inputs.some((entry) => entry.kind === 'attachment' && entry.id === file.id)).map((file) => file.id)))
  const project = $derived(item.project.current)
  const originalProject = initial?.inputs.find((entry) => entry.kind === 'project')
  let changeCode = $state(untrack(() => !!originalProject && originalProject.id === project?.id &&
    originalProject.version === project.version && project.git && project.available))

  async function chooseFiles(picker: HTMLInputElement) {
    const chosen = Array.from(picker.files ?? [])
    picker.value = ''
    uploadError = ''
    uploading = true
    try {
      for (const file of chosen) {
        const saved = await uploadInput(item.id, file)
        if (!uploads.some((entry) => entry.sha256 === saved.sha256 && entry.filename === saved.filename)) {
          uploads.push(saved)
        }
      }
    } catch (cause) {
      uploadError = asError(cause).message
    } finally {
      uploading = false
    }
  }

  const suggested = (issue ? ['原因说明', '回复草稿'] : ['回复草稿']).map((name) => ({ kind: 'text' as const, name }))
  let outputs = $state((initial?.deliverables ?? suggested)
    .map(({ name, kind }) => ({ name, kind, id: crypto.randomUUID() })))

  function criterion(entry?: Criterion) {
    const auto = entry?.type === 'auto' ? entry : null
    const target = outputs.find((row) => row.name === auto?.target) ?? outputs[0]
    const fallback = target?.kind === 'file' ? 'file_nonempty' : 'max_chars'
    return {
      id: entry?.id ?? crypto.randomUUID(), text: entry?.text ?? '', automatic: !!auto,
      target: target?.id ?? '',
      check: auto?.check ?? fallback, value: auto && auto.check !== 'file_nonempty' ? String(auto.value ?? '') : '',
    }
  }
  let criteria = $state(untrack(() => {
    if (initial) return initial.acceptance.map(criterion)
    if (issue) return ['已复现原问题', '修复后测试通过', '没有无关改动'].map((text) => ({ ...criterion(), text }))
    return [criterion()]
  }))
  const names = $derived(outputs.map((row) => row.name.trim()))
  const missing = $derived(!criteria.length || criteria.some((row) => !row.text.trim()))
  function kindOf(id: string) {
    return outputs.find((row) => row.id === id)?.kind ?? 'text'
  }
  function syncCheck(row: { target: string; check: string; value: string }) {
    if (kindOf(row.target) === 'file') {
      row.check = 'file_nonempty'
      row.value = ''
    } else if (row.check === 'file_nonempty') {
      row.check = 'max_chars'
      row.value = ''
    }
  }
  const invalid = $derived(!available || uploading || !validBudget(budget) ||
    (agent && changeCode && (!project?.available || !project.git || names.includes('代码补丁'))) || missing || !goal.trim() || names.includes('') || new Set(names).size !== names.length ||
    files.some((row) => !row.path.trim()) ||
    (mode === 'model' && outputs.some((row) => row.kind === 'file')) ||
    criteria.some((row) => {
      if (!row.automatic) return false
      const kind = kindOf(row.target)
      if (!outputs.some((output) => output.id === row.target)) return true
      if (row.check === 'file_nonempty') return kind !== 'file'
      if (kind !== 'text') return true
      return row.check === 'max_chars' ? !positive(Number(row.value)) : !row.value.trim()
    }))
  const original = untrack(() => serialize())
  $effect(() => { dirty = serialize() !== original })

  function serialize() {
    return JSON.stringify([mode, goal, inputs, attachmentIds, uploads, changeCode, budget, files.map((row) => row.path), outputs, criteria])
  }

  function positive(value: number) {
    return Number.isSafeInteger(value) && value > 0
  }

  function setMode(next: ExecutionMode) {
    if (next === 'model') {
      files = []
      attachmentIds = []
      uploads = []
      changeCode = false
      uploadError = ''
      outputs = outputs.filter((row) => row.kind === 'text')
      if (!outputs.length) outputs = [{ id: crypto.randomUUID(), name: '回复草稿', kind: 'text' }]
      for (const row of criteria) {
        if (!outputs.some((output) => output.id === row.target)) row.target = outputs[0].id
        syncCheck(row)
      }
    }
    mode = next
  }

  function removeOutput(index: number) {
    const [removed] = outputs.splice(index, 1)
    if (!outputs.length) outputs.push({ id: crypto.randomUUID(), name: '', kind: 'text' })
    for (const row of criteria) {
      if (row.target === removed.id) row.target = outputs[0].id
      syncCheck(row)
    }
  }

  function save(delegate: boolean) {
    if (busy || invalid || (delegate && item.active_run)) return
    const acceptance = criteria.map((row): Criterion => {
      const fields = { id: row.id, text: row.text.trim() }
      if (!row.automatic) return { ...fields, type: 'manual' }
      const target = outputs.find((output) => output.id === row.target)!.name.trim()
      if (row.check === 'file_nonempty') return { ...fields, type: 'auto', check: 'file_nonempty', target }
      return { ...fields, type: 'auto', check: row.check as 'max_chars' | 'contains' | 'not_contains', target,
        value: row.check === 'max_chars' ? Number(row.value) : row.value.trim() }
    })
    const inputList: Contract['inputs'] = [
      ...inputs.map((id) => ({ kind: 'message' as const, id })),
    ]
    if (agent) {
      for (const row of files) inputList.push({ kind: 'file', path: row.path.trim() })
      for (const id of attachmentIds) inputList.push({ kind: 'attachment', id })
      inputList.push(...uploads)
      if (changeCode && project) inputList.push({ kind: 'project', id: project.id, version: project.version })
    }
    const deliverables = outputs.map((row) => ({ name: row.name.trim(), kind: agent ? row.kind : 'text' as const }))
    onsave({
      goal: goal.trim(), inputs: inputList, deliverables, acceptance,
      permissions: [mode], constraints: { ...budget },
    }, delegate)
  }
</script>

<section class="block brief" aria-label="委托单">
  <h2 class="section-title">委托单{initial ? ' · 第 ' + initial.version + ' 版' : ''}</h2>
  <fieldset class="block" disabled={busy || uploading}>
    <div class="stack">
      <label>执行方式
        <select aria-label="执行方式" value={mode} onchange={(event) => setMode(event.currentTarget.value as ExecutionMode)}>
          <option value="model" disabled={!endpoint}>模型直接写{endpoint ? '' : '（未配置）'}</option>
          {#each agentNames as name}
            <option value={'agent.' + name} disabled={!item.enabled_agents.includes(name)}>
              交给 {agentLabels[name]}{item.enabled_agents.includes(name) ? '' : '（未启用）'}
            </option>
          {/each}
        </select>
      </label>
      {#if !available}
        <p class="field-error">原执行方式当前不可用，请更换执行方式或在设置中重新启用。</p>
      {:else}
        <p class="muted">{agent ? '适合要读文件、跑代码、产出文件的工作' : '适合回复、方案这类纯文本'}</p>
      {/if}
    </div>
    <label>目标<textarea aria-label="目标" rows="3" bind:value={goal}></textarea></label>
    {#if messages.length || agent}
      <div class="stack">
        <h3 class="section-title">
          输入
          {#if agent}
            <button type="button" class="text-button" onclick={() => files.push({ id: crypto.randomUUID(), path: '' })}>添加本机文件</button>
          {/if}
        </h3>
        {#each messages as message (message.id)}
          <label class="switch">
            <input type="checkbox" value={message.id} bind:group={inputs} />
            <span class="truncate">{senderName(message)} · {shortTime(message.msg_time)}　{message.content}</span>
          </label>
          {#if agent}
            {#each message.attachments as attachment (attachment.id)}
              <label class="switch attachment">
                <input type="checkbox" value={attachment.id} bind:group={attachmentIds} />
                <span class="truncate">附件 · {attachment.filename} · {attachment.size.toLocaleString()} 字节</span>
              </label>
            {/each}
          {/if}
        {/each}
        {#if agent}
          <div class="row">
            <input hidden type="file" multiple aria-label="选择输入文件" bind:this={picker} onchange={(event) => chooseFiles(event.currentTarget)} />
            <button type="button" class="secondary" onclick={() => picker?.click()}>选择文件</button>
            <span class="muted">{uploading ? '正在保存副本…' : '单个文件最多 20 MB，副本保存在本机'}</span>
          </div>
          {#if uploadError}<p class="field-error" role="alert">{uploadError}</p>{/if}
          {#each uploads as upload, i}
            <div class="between">
              <span class="truncate">{upload.filename}</span>
              <button type="button" class="icon-button" aria-label="移除 {upload.filename}" onclick={() => uploads.splice(i, 1)}>{@html icons.close}</button>
            </div>
          {/each}
          {#each files as file, i (file.id)}
            <div class="row">
              <input class="grow" aria-label="本机文件路径 {i + 1}" placeholder="本机文件路径" spellcheck="false" bind:value={file.path} />
              <button type="button" class="icon-button" aria-label="移除本机文件 {i + 1}"
                onclick={() => files.splice(i, 1)}>{@html icons.close}</button>
            </div>
          {/each}
          {#if files.some((row) => !row.path.trim())}<p class="field-error">请填写本机文件路径，或移除空白行。</p>{/if}
        {/if}
      </div>
    {/if}
    {#if agent && (item.project.registered || originalProject || issue)}
      <div class="stack">
        <label class="switch">
          <input type="checkbox" bind:checked={changeCode} disabled={!project?.available || !project.git} />
          修改项目代码{project ? ' · ' + project.name : ''}
        </label>
        {#if !project?.available || !project.git}
          <p class="muted">请先在事项中关联一个可用的 Git 仓库。</p>
        {:else if changeCode}
          <p class="muted">从 {project.default_branch || 'HEAD'} 的本地提交创建独立副本。未提交的改动、依赖和环境文件需另行准备。验收补丁后创建本地分支。</p>
          <p class="muted reading">{project.path}</p>
          {#if names.includes('代码补丁')}<p class="field-error">代码补丁会自动添加，请更换同名交付物。</p>{/if}
        {:else if issue}
          <p class="muted">勾选后加入仓库副本，验收时会同时核对代码补丁。</p>
        {:else if originalProject && (project.id !== originalProject.id || project.version !== originalProject.version)}
          <p class="muted">项目已变更，请重新确认是否允许修改代码。</p>
        {/if}
      </div>
    {/if}
    <div class="stack">
      <h3 class="section-title">交付物<button type="button" class="text-button"
        onclick={() => outputs.push({ id: crypto.randomUUID(), name: '', kind: 'text' })}>添加交付物</button></h3>
      {#each outputs as output, i (output.id)}
        <div class="row">
          <input class="grow" aria-label="交付物名称 {i + 1}" placeholder="交付物名称" bind:value={output.name} />
          {#if agent}
            <select aria-label="交付物类型 {i + 1}" bind:value={output.kind}
              onchange={() => { for (const row of criteria) syncCheck(row) }}>
              <option value="text">文本</option>
              <option value="file">文件</option>
            </select>
          {:else}
            <span class="muted">文本</span>
          {/if}
          <button type="button" class="icon-button" aria-label="移除交付物 {i + 1}" disabled={outputs.length === 1}
            onclick={() => removeOutput(i)}>{@html icons.close}</button>
        </div>
      {/each}
      {#if new Set(names).size !== names.length}<p class="field-error">每份交付物需要不同的名称。</p>{/if}
    </div>
    <div class="stack">
      <h3 class="section-title">验收标准<button type="button" class="text-button" onclick={() => criteria.push(criterion())}>添加标准</button></h3>
      {#each criteria as row, i (row.id)}
        <div class="row">
          <div class="segments">
            <button type="button" aria-pressed={!row.automatic} onclick={() => row.automatic = false}>人工</button>
            <button type="button" aria-pressed={row.automatic} onclick={() => row.automatic = true}>程序</button>
          </div>
          <input class="grow" aria-label="验收标准 {i + 1}" placeholder="写下验收标准" bind:value={row.text} />
          <button type="button" class="icon-button" aria-label="移除标准 {i + 1}" onclick={() => criteria.splice(i, 1)}>{@html icons.close}</button>
        </div>
        {#if row.automatic}
          <div class="row">
            <select class="grow" aria-label="核对对象 {i + 1}" bind:value={row.target} onchange={() => syncCheck(row)}>
              {#each outputs as output (output.id)}<option value={output.id}>{output.name}</option>{/each}
            </select>
            <select aria-label="核对方式 {i + 1}" bind:value={row.check} onchange={() => syncCheck(row)}>
              {#if kindOf(row.target) === 'file'}
                <option value="file_nonempty">文件非空</option>
              {:else}
                <option value="max_chars">字数上限</option>
                <option value="contains">包含</option>
                <option value="not_contains">不包含</option>
              {/if}
            </select>
            {#if row.check !== 'file_nonempty'}
              <input class="grow" aria-label="核对参数 {i + 1}" inputmode={row.check === 'max_chars' ? 'numeric' : 'text'}
                placeholder={row.check === 'max_chars' ? '正整数' : '核对文字'} bind:value={row.value} />
            {/if}
          </div>
        {/if}
      {/each}
      {#if missing}<p class="muted">请填写至少一条验收标准，并移除空白行。</p>{/if}
      {#if !initial && item.acceptance_suggestions?.length}
        {#each item.acceptance_suggestions as suggestion}
          {#if !criteria.some((entry) => entry.text === suggestion)}
            <div class="between muted">建议　{suggestion}
              <button type="button" class="text-button" onclick={() => {
                const blank = criteria.find((row) => !row.text && !row.automatic)
                if (blank) blank.text = suggestion
                else criteria.push({ ...criterion(), text: suggestion })
              }}>加入</button>
            </div>
          {/if}
        {/each}
      {/if}
    </div>
    <details bind:open={budgetOpen}>
      <summary>运行预算 · {budgetSummary(budget)}</summary>
      <BudgetFields bind:budget />
    </details>
  </fieldset>
  <footer class="between">
    {#if agent}
      <span class="row muted">交给 {agentLabels[agent]} · 可读本机文件、可联网{@html icons.external}</span>
    {:else}
      <span class="row muted">内容发往 {endpoint ? destination(endpoint) : '未配置的模型端点'}{#if endpoint?.external}{@html icons.external}{/if}</span>
    {/if}
    <div class="actions">
      <button type="button" class="text-button" disabled={busy || uploading} onclick={oncancel}>取消</button>
      <button type="button" class:primary={!!item.active_run} class:secondary={!item.active_run} disabled={busy || invalid}
        onclick={() => save(false)}>保存委托单</button>
      {#if !item.active_run}<button type="button" class="primary" disabled={busy || invalid}
        onclick={() => save(true)}>保存并委托</button>{/if}
    </div>
  </footer>
</section>

<style>
  .attachment { margin-inline-start: var(--sp-5); }
  summary { cursor: pointer; margin-block-end: var(--sp-2); }
</style>

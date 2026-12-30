<script lang="ts">
  import { untrack } from 'svelte'
  import { ApiError, createItem, editItem, getItem, kinds, priorities, type Item, type ItemFields, type Priority } from './api'
  import { asError, localTime, shortTime } from './display'
  import Failure from './failure.svelte'

  let { kind, item, busy = $bindable(), dirty = $bindable(), oncancel, onsaved }: {
    item?: Item
    kind: Item['kind']
    busy: boolean
    dirty: boolean
    oncancel: () => void
    onsaved: (id: string) => void
  } = $props()
  // 编辑期间保留最初看到的字段，核对冲突后只提交自己改过的字段。
  const original = untrack(() => item)
  const originalTime = localTime(original?.due_at ?? null)
  let title = $state(original?.title ?? '')
  let note = $state(original?.note ?? '')
  let due = $state(originalTime)
  const priorityOptions = Object.entries(priorities) as [Priority, string][]
  let priority = $state<Priority>(original?.priority ?? 'medium')
  let sensitive = $state(original?.sensitive ?? false)
  let titleInput: HTMLInputElement
  let error = $state<Error | null>(null)
  let latest = $state<Item>()
  let validation = $state('')
  let readingLatest = false
  let submission: { id: string; payload: string } | undefined
  const blocked = $derived(latest?.status === 'done' || latest?.status === 'skipped')
  const changes = $derived.by(() => {
    const fields: Partial<ItemFields> = {}
    if (title !== (original?.title ?? '')) fields.title = title
    if (note !== (original?.note ?? '')) fields.note = note === '' ? null : note
    if (due !== originalTime) fields.due_at = due ? new Date(due).toISOString() : null
    if (priority !== (original?.priority ?? 'medium')) fields.priority = priority
    if (sensitive !== (original?.sensitive ?? false)) fields.sensitive = sensitive
    return fields
  })
  $effect(() => { dirty = Object.keys(changes).length > 0 })

  async function save() {
    if (busy || blocked || readingLatest) return
    if (!title.trim()) {
      validation = '请填写事项标题。'
      titleInput.focus()
      return
    }
    busy = true
    error = null
    try {
      if (original) {
        await editItem(latest ?? original, changes)
        busy = false
        onsaved(original.id)
      } else {
        const fields = { title, note: note === '' ? null : note, due_at: changes.due_at ?? null, sensitive, priority }
        const payload = JSON.stringify([kind, fields])
        if (submission?.payload !== payload) submission = { id: crypto.randomUUID(), payload }
        const result = await createItem(submission.id, kind, fields)
        busy = false
        onsaved(result.id)
      }
    } catch (cause) {
      error = asError(cause)
      busy = false
    }
  }

  async function repair(action: string) {
    if (action === 'retry' && !readingLatest) return save()
    if (action === 'edit_input') return titleInput.focus()
    const id = original?.id ?? submission?.id
    if (!id) return
    readingLatest = true
    busy = true
    try {
      latest = await getItem(id)
      readingLatest = false
      error = null
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }
</script>

<form class="block" onsubmit={(event) => { event.preventDefault(); void save() }}>
  {#if latest}
    <div class="stack">
      <h3 class="section-title">最新记录</h3>
      <p class="reading">{latest.title}</p>
      {#if latest.note}<p class="reading">{latest.note}</p>{/if}
      <p class="muted">{latest.due_at ? shortTime(latest.due_at, true) + ' 截止' : '无截止时间'} · 优先级{priorities[latest.priority]}{latest.sensitive ? ' · 涉密' : ''}</p>
      <p class="muted">{blocked ? '事项已结束，可复制下方修改。' : '请核对下方修改后再保存。'}</p>
    </div>
  {/if}
  <label>标题
    <input aria-label="事项标题" bind:this={titleInput} bind:value={title} disabled={busy} aria-invalid={!!validation}
      oninput={() => validation = ''} />
    {#if validation}<span class="field-error" role="alert">{validation}</span>{/if}
  </label>
  <label>说明<textarea aria-label="事项说明" rows="3" bind:value={note} disabled={busy}></textarea></label>
  <label>截止时间<input type="datetime-local" aria-label="截止时间" bind:value={due} disabled={busy} /></label>
  <label>优先级
    <select aria-label="优先级" bind:value={priority} disabled={busy}>
      {#each priorityOptions as [value, text]}
        <option {value}>{text}</option>
      {/each}
    </select>
  </label>
  <label class="switch">
    <input type="checkbox" role="switch" checked={sensitive || latest?.sensitive}
      disabled={busy || original?.sensitive || latest?.sensitive} onchange={(event) => sensitive = event.currentTarget.checked} />
    标为涉密
  </label>
  {#if error}<Failure {error} {busy} onfix={repair} />{/if}
  <div class="actions">
    <button type="button" class="secondary" disabled={busy} onclick={oncancel}>取消</button>
    <button class="primary" aria-busy={busy} disabled={busy || blocked || (!!original && !dirty) || (error instanceof ApiError && error.code === 'stale_version')}>
      <span>{original ? '保存修改' : '新建' + kinds[kind]}</span>
    </button>
  </div>
</form>

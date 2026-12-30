<script lang="ts">
  import { onMount } from 'svelte'
  import { kinds, listItems, listProjects, projectMessages, type Summary, type ItemKind, type ItemSummary, type Project } from './api'
  import { asError, itemState, shortTime, withoutLabel } from './display'
  import Failure from './failure.svelte'
  import { icons } from './icons'

  let { id, onitem, onmessage, onreview, onsettings }: {
    id: string
    onitem: (kind: ItemKind, id: string) => void
    onmessage: (id: string) => void
    onreview: (id: string) => void
    onsettings: () => void
  } = $props()
  const unassigned = $derived(id === 'unassigned')
  let project = $state<Project>()
  let open = $state<ItemSummary[]>([])
  let closed = $state<ItemSummary[]>([])
  let letters = $state<Summary[]>([])
  let cursor = $state<string | null>(null)
  let total = $state(0)
  let loaded = $state(false)
  let loading = $state(false)
  let error = $state<Error | null>(null)
  const review = $derived(open.filter((row) => row.status === 'review'))
  const rest = $derived(open.filter((row) => row.status !== 'review'))

  onMount(() => { void load() })

  export async function load(more = false) {
    if (loading) return
    loading = true
    error = null
    try {
      const options = { project: id, sort: 'updated' as const }
      const page = await listItems(null, 'open', more ? cursor : null, undefined, options)
      if (!more) {
        const [history, all, recent] = await Promise.all([
          unassigned ? null : listItems(null, 'history', null, 8, options), unassigned ? null : listProjects(),
          unassigned ? null : projectMessages(id, 5),
        ])
        closed = history?.items ?? []
        letters = recent?.items ?? []
        project = all?.projects.find((row) => row.id === id)
      }
      open = more ? [...open, ...page.items] : page.items
      cursor = page.next_cursor
      total = page.total
      loaded = true
    } catch (cause) {
      error = asError(cause)
    } finally {
      loading = false
    }
  }
</script>

{#snippet entry(row: ItemSummary, finished = false)}
  {@const progress = itemState(row)}
  <button class="today-row" onclick={() => row.status === 'review' && !row.sensitive ? onreview(row.id) : onitem(row.kind, row.id)}>
    <span class="today-main"><span class="dot {progress.tone}" aria-hidden="true"></span><span class="today-name">{row.title}</span></span>
    <span class="today-action">{row.status === 'review' && !row.sensitive ? '去验收' : '打开'}</span>
    <span class="today-meta muted" class:overdue={progress.overdue && !!row.due_at}>{[kinds[row.kind], progress.label,
      row.waiting_who ? '等' + row.waiting_who + '回复' : '',
      row.due_at && !finished ? '截止 ' + shortTime(row.due_at, true) : shortTime(row.updated_at) + ' 更新'].filter(Boolean).join(' · ')}</span>
  </button>
{/snippet}

<div class="detail today">
  <div class="sheet">
    <header class="between">
      <h1>{unassigned ? '待确认项目' : project?.name ?? '项目'}</h1>
      {#if !unassigned}<div class="row muted"><button class="text-button" onclick={onsettings}>编辑项目</button></div>{/if}
    </header>
    {#if error}<Failure {error} busy={loading} onfix={() => load()} />{/if}
    {#if loaded}
      <div class="board">
        <div class="today-list board-main">
          {#if review.length}
            <section class="block" aria-label="待验收">
              <h3 class="section-title">待验收<span>{review.length}</span></h3>
              {#each review as row (row.id)}{@render entry(row)}{/each}
            </section>
          {/if}
          <section class="block" aria-label="未结束的事项">
            <h3 class="section-title">未结束的事项<span>{total - review.length}</span></h3>
            {#each rest as row (row.id)}{@render entry(row)}
            {:else}<div class="blank">{@html icons.todo}<p>{unassigned ? '所有事项都已归到项目' : '没有未结束的事项，来信归到这个项目后会出现在这里'}</p></div>{/each}
            {#if cursor}<button class="text-button more" disabled={loading} onclick={() => load(true)}>加载更多</button>{/if}
          </section>
        </div>
        {#if project}
          <div class="today-list board-side">
            <section class="block" aria-label="项目信息">
              <h3 class="section-title">项目信息</h3>
              <dl class="facts">
                <dt>文件夹</dt><dd class="path-text">{project.path}</dd>
                {#if project.remotes.length}<dt>仓库</dt><dd>{#each project.remotes as row}<div class="path-text">{row.remote}</div>{/each}</dd>{/if}
                {#if project.default_branch}<dt>默认分支</dt><dd class="path-text">{project.default_branch}</dd>{/if}
                {#if project.aliases.length}<dt>别名</dt><dd>{project.aliases.join('，')}</dd>{/if}
              </dl>
              {#if !project.available}<p class="field-error">这个文件夹现在不可用，可能已移动或删除。</p>{/if}
            </section>
            <section class="block" aria-label="最近来信">
              <h3 class="section-title">最近来信</h3>
              {#each letters as row (row.id)}
                <button class="today-row" onclick={() => onmessage(row.id)}>
                  <span class="today-main"><span class="today-name">{row.sensitive ? '涉密内容' : withoutLabel(row.summary)}</span></span>
                  {#if !row.sensitive}<span class="today-meta muted">{[row.sender, row.chat_name, shortTime(row.msg_time)].filter(Boolean).join(' · ')}</span>{/if}
                </button>
              {:else}<div class="blank">{@html icons.inbox}<p>还没有归到这个项目的来信</p></div>{/each}
            </section>
            <section class="block" aria-label="最近结束">
              <h3 class="section-title">最近结束</h3>
              {#each closed as row (row.id)}{@render entry(row, true)}
              {:else}<div class="blank">{@html icons.check}<p>还没有结束的事项</p></div>{/each}
            </section>
          </div>
        {:else if unassigned}
          <div class="today-list board-side">
            <section class="block" aria-label="怎样归到项目">
              <h3 class="section-title">怎样归到项目</h3>
              <p class="muted">打开事项，在右侧「项目」里选择它属于哪一个。勾选记住发件人后，以后的来信会自动归过去。</p>
              <p class="muted">给项目补充别名，来信提到时会推荐对应的项目。</p>
              <div class="row"><button class="text-button" onclick={onsettings}>管理项目</button></div>
            </section>
          </div>
        {/if}
      </div>
    {/if}
  </div>
</div>

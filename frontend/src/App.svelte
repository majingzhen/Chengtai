<script lang="ts">
  import { onMount, tick } from 'svelte'
  import {
    ApiError, BAD_TOKEN_EVENT, clearPanelToken, getProjectSummary, getSettings, hasPanelToken, kinds, listItems, setPanelToken,
    unfinishedCount, type ItemKind, type Plugin, type ProjectSummary,
  } from './api'
  import { asError, toast } from './display'
  import Failure from './failure.svelte'
  import Inbox from './Inbox.svelte'
  import Today from './Today.svelte'
  import Items from './Items.svelte'
  import ProjectPage from './ProjectPage.svelte'
  import Review from './Review.svelte'
  import Search from './Search.svelte'
  import Settings from './Settings.svelte'
  import { icons } from './icons'
  import { notificationsEnabled, watchNotifications, watchNotificationSettings } from './notifications'

  const systemTheme = window.matchMedia('(prefers-color-scheme: dark)')
  type Page = 'today' | 'inbox' | ItemKind | 'review' | 'settings' | 'search' | 'project'
  const searchKey = /Mac/.test(navigator.platform) ? '⌘K' : 'Ctrl K'
  const itemPages = Object.keys(kinds) as ItemKind[]
  let theme = $state<'system' | 'light' | 'dark'>('system')
  let page = $state<Page>(location.hash ? 'inbox' : 'today')
  let previous: Page = 'inbox'
  let unread = $state<number | null>(null)
  let plugins = $state<Plugin[]>([])
  const batchSources = $derived(plugins.filter(plugin => plugin.triage === 'batch'))
  const configuredBatch = $derived(batchSources.filter((plugin) => plugin.configured))
  const batchSource = $derived(configuredBatch.length === 1 ? configuredBatch[0] :
    configuredBatch.length ? undefined : batchSources.find((plugin) => plugin.default_source))
  let visited = $state({ todo: false, task: false })
  let counts = $state<Record<ItemKind | 'review', number> | null>(null)
  let projects = $state<ProjectSummary>({ projects: [], unassigned: 0 })
  let projectId = $state('')
  let allProjects = $state(false)
  let projectPage = $state<ProjectPage>()
  // 平时只列有未结束事项的项目，正在查看的始终保留。
  const listed = $derived(allProjects ? projects.projects
    : projects.projects.filter((row) => row.open || (page === 'project' && row.id === projectId)).slice(0, 8))
  let review = $state<Review>()
  let reviewId = $state<string>()
  let countError = $state<Error | null>(null)
  let countRequest = 0
  let visitedSettings = $state(false)
  let inbox = $state<Inbox>() as Inbox
  let panes = $state<Partial<Record<ItemKind, Items>>>({})
  let settings = $state<Settings>()
  let search = $state<Search>()
  let searchInput = $state<HTMLInputElement>()
  let searchText = $state('')
  let writing = $state<string[]>([])
  let saved = $state<{ id: string; body: string }>()
  let notice = $state('')
  let expired = $state(!hasPanelToken())
  let tokenInput = $state('')
  let gateBusy = $state(false)
  let gateError = $state(false)
  const notify = toast()

  onMount(watchNotificationSettings)

  $effect(() => {
    if (expired || !$notificationsEnabled) return
    return watchNotifications(row => {
      if (row.kind === 'source') void openSettings('消息来源')
      else if (row.item_id) void navigate(row.kind === 'review' && !row.sensitive ? 'review' : 'task', row.item_id)
    })
  })

  onMount(() => {
    const invalid = () => {
      clearPanelToken()
      expired = true
    }
    window.addEventListener(BAD_TOKEN_EVENT, invalid)
    if (!expired) void refreshCounts()
    return () => window.removeEventListener(BAD_TOKEN_EVENT, invalid)
  })

  async function openPanel(event: SubmitEvent) {
    event.preventDefault()
    if (gateBusy) return
    const raw = tokenInput.trim()
    if (!raw) return
    const match = /[#&?]k=([^&\s]+)/.exec(raw)
    let token = raw
    if (match) {
      try { token = decodeURIComponent(match[1]) } catch { token = match[1] }
    }
    gateBusy = true
    gateError = false
    setPanelToken(token)
    try {
      await getSettings()
      location.reload()
    } catch (cause) {
      if (cause instanceof ApiError && cause.code === 'bad_token') {
        clearPanelToken()
        gateError = true
      }
    } finally {
      gateBusy = false
    }
  }

  async function refreshCounts() {
    const request = ++countRequest
    try {
      const [todo, task, queue, summary] = await Promise.all([
        unfinishedCount('todo'), unfinishedCount('task'), listItems('task', 'review', null, 1), getProjectSummary(),
      ])
      if (request !== countRequest) return
      counts = { todo, task, review: queue.total }
      projects = summary
      countError = null
    } catch (cause) {
      if (request === countRequest) countError = asError(cause)
    }
  }

  function itemsChanged(moved?: { kind: ItemKind; id: string }) {
    inbox.refresh()
    if (moved) void navigate(moved.kind, moved.id)
    else void refreshCounts()
  }

  function reviewed(final?: { id: string; body: string }) {
    itemsChanged()
    saved = final
    if (saved) notify('定稿已保存', (text) => notice = text)
  }

  async function copyFinal() {
    if (!saved?.body) return
    try {
      await navigator.clipboard.writeText(saved.body)
      notify('已复制', (text) => notice = text)
    } catch {
      notify('无法访问剪贴板，请选中定稿文字手动复制。', (text) => notice = text)
      await navigate('task', saved.id)
    }
  }

  $effect(() => {
    function syncTheme() {
      document.documentElement.dataset.theme = theme === 'system' ? (systemTheme.matches ? 'dark' : 'light') : theme
    }
    syncTheme()
    systemTheme.addEventListener('change', syncTheme)
    return () => systemTheme.removeEventListener('change', syncTheme)
  })

  async function openSettings(group: '模型' | '涉密与来源' | '偏好学习' | '消息来源' | '本地 Agent' | '项目') {
    if (!await navigate('settings')) return
    await tick()
    settings?.showGroup(group)
  }

  async function navigate(next: Page, itemId?: string, manual = false) {
    if (page === 'review' && !review?.allowLeave()) return false
    if (next === 'review') {
      reviewId = itemId
      void refreshCounts()
      if (page === 'review') void review?.refresh(itemId)
    }
    if (next === 'settings' && page !== 'settings') previous = page
    if (next === 'todo' || next === 'task') {
      const existing = visited[next]
      visited[next] = true
      void refreshCounts()
      await tick()
      const pane = panes[next]
      if (!pane) return false
      if (itemId && !pane.show(itemId, manual)) return false
      if (existing) pane.refresh(!!itemId)
    }
    if (next === 'project' && itemId) {
      if (page === 'project' && projectId === itemId) void projectPage?.load()
      projectId = itemId
      void refreshCounts()
    }
    if (next === 'settings') {
      settings?.refresh()
      visitedSettings = true
    }
    if (next === 'inbox' && page !== next) inbox.refresh()
    page = next
    return true
  }

  async function openMessage(id: string) {
    if (!await navigate('inbox')) return
    await tick()
    await inbox.show(id)
  }

  async function submitSearch() {
    const value = searchText.trim()
    if (!value) {
      searchInput?.focus()
      return
    }
    if (!await navigate('search')) return
    await tick()
    await search?.run(value)
  }

  async function shortcut(event: KeyboardEvent) {
    if (expired || event.isComposing || event.defaultPrevented || document.querySelector('dialog[open]')) return
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault()
      searchInput?.focus()
      searchInput?.select()
    } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'n') {
      event.preventDefault()
      if (!await navigate('inbox')) return
      await tick()
      void inbox.compose()
    } else if (event.key === 'Escape') {
      if (page === 'todo' || page === 'task') panes[page]?.escape()
      if (page === 'inbox') inbox.escape()
      if (page === 'review') review?.escape()
      if (page === 'settings') settings?.escape()
    }
  }
</script>

<svelte:window onkeydown={shortcut} />
{#if expired}
  <main class="gate" aria-label="输入面板令牌">
    <form onsubmit={openPanel}>
      <input type="password" aria-label="面板令牌" placeholder="面板令牌" autocomplete="off" spellcheck="false"
        aria-invalid={gateError} disabled={gateBusy} bind:value={tokenInput} oninput={() => gateError = false} />
      <button type="submit" class="primary" disabled={gateBusy || !tokenInput.trim()}>打开面板</button>
    </form>
  </main>
{:else}
<nav class="sidebar" aria-label="主导航">
  <div class="brand">
    <span class="brand-mark" aria-hidden="true">{@html icons.today}</span>
    <div class="brand-copy"><h2>澄台</h2><span class="brand-sub">本地 AI 工作伙伴</span></div>
  </div>
  <form class="sidebar-search" role="search" onsubmit={(event) => { event.preventDefault(); void submitSearch() }}>
    <span class="search-icon">{@html icons.search}</span>
    <input bind:this={searchInput} bind:value={searchText} type="search" aria-label="搜索" placeholder="搜索"
      autocomplete="off" spellcheck="false" />
    <kbd>{searchKey}</kbd>
  </form>
  <span class="nav-label" aria-hidden="true">工作台</span>
  <button aria-label="今日" title="今日" aria-current={page === 'today' ? 'page' : undefined} onclick={() => navigate('today')}>
    {@html icons.today}<span>今日</span>
  </button>
  <button aria-label="收件箱" title="收件箱" aria-current={page === 'inbox' ? 'page' : undefined} onclick={() => navigate('inbox')}>
    {@html icons.inbox}<span>收件箱</span>
    {#if unread}<span class="muted" title="未读">{unread}</span>{/if}
  </button>
  {#each itemPages as kind}
    <button aria-label={kinds[kind]} title={kinds[kind]} aria-current={page === kind ? 'page' : undefined} onclick={() => navigate(kind)}>
      {@html icons[kind]}<span>{kinds[kind]}</span>
      {#if counts?.[kind]}<span class="muted" title="未结束">{counts[kind]}</span>{/if}
    </button>
  {/each}
  <button aria-label="验收" title="验收" aria-current={page === 'review' ? 'page' : undefined} onclick={() => navigate('review')}>
    {@html icons.review}<span>验收</span>
    {#if counts?.review}<span class="muted" title="待验收">{counts.review}</span>{/if}
  </button>
  <div class="nav-projects" role="group" aria-label="项目导航">
    <div class="nav-head"><span class="nav-label" aria-hidden="true">项目</span>
      <button class="icon-button" aria-label="登记项目" title="登记项目" onclick={() => openSettings('项目')}>{@html icons.create}</button></div>
    <div class="nav-scroll">
      {#each listed as row (row.id)}
        <button aria-label={'打开项目 ' + row.name} title={row.name}
          aria-current={page === 'project' && projectId === row.id ? 'page' : undefined} onclick={() => navigate('project', row.id)}>
          {@html icons.project}<span class="truncate">{row.name}</span>
          {#if row.open}<span class="muted" title="未结束">{row.open}</span>{/if}
        </button>
      {/each}
      {#if projects.unassigned}
        <button aria-label="打开待确认项目" title="待确认项目"
          aria-current={page === 'project' && projectId === 'unassigned' ? 'page' : undefined} onclick={() => navigate('project', 'unassigned')}>
          {@html icons.wait}<span class="truncate">待确认</span><span class="muted" title="未结束">{projects.unassigned}</span>
        </button>
      {/if}
      {#if allProjects || listed.length < projects.projects.length}
        <button aria-expanded={allProjects} onclick={() => allProjects = !allProjects}>
          {@html icons.more}<span>{allProjects ? '只看有事项的' : '全部项目'}</span></button>
      {:else if !projects.projects.length}
        <button onclick={() => openSettings('项目')}>{@html icons.project}<span>登记项目</span></button>
      {/if}
    </div>
  </div>
  {#if countError}<Failure error={countError} onfix={refreshCounts} />{/if}
  <button aria-label="设置" title="设置" aria-current={page === 'settings' ? 'page' : undefined} onclick={() => navigate('settings')}>
    {@html icons.settings}<span>设置</span>
  </button>
</nav>
{#if page === 'today'}
  <main>
    <Today {batchSource} {plugins} {projects} onsettings={openSettings} onproject={(id) => navigate('project', id)}
      onitem={(kind, id) => navigate(kind, id)} onreview={(id) => navigate('review', id)} onmessage={openMessage}
      onchanged={itemsChanged}
      oninbox={async (filter) => { if (await navigate('inbox')) inbox.fromDigest(filter) }}
      onpaste={async (example) => { if (await navigate('inbox')) { await tick(); await inbox.compose(example) } }}
      oncreate={async () => { if (await navigate('todo')) await panes.todo?.create() }} />
  </main>
{/if}
{#if page === 'project'}
  <main>
    {#key projectId}
      <ProjectPage bind:this={projectPage} id={projectId} onmessage={openMessage} onitem={(kind, id) => navigate(kind, id)}
        onreview={(id) => navigate('review', id)} onsettings={() => openSettings('项目')} />
    {/key}
  </main>
{/if}
{#if page === 'search'}
  <main>
    <Search bind:this={search} {plugins} onmessage={openMessage} onitem={(kind, id) => navigate(kind, id)} />
  </main>
{/if}
<main hidden={page !== 'inbox'}>
  <Inbox bind:this={inbox} bind:unread bind:plugins onsettings={() => openSettings('偏好学习')} onchanged={refreshCounts}
    onwriting={(preferences) => writing = preferences} onitem={(item) => navigate(item.kind, item.id)} />
</main>
{#each itemPages as kind}
  {#if visited[kind]}
    <main hidden={page !== kind}>
      <Items bind:this={panes[kind]} {kind} preferences={writing} onchanged={itemsChanged}
        onreview={(id) => navigate('review', id)} onsettings={openSettings} />
    </main>
  {/if}
{/each}
{#if page === 'review'}
  <main>
    <Review bind:this={review} itemId={reviewId} onitem={(id, manual) => navigate('task', id, manual)} onchanged={reviewed} />
  </main>
{/if}
{#if visitedSettings}
  <main hidden={page !== 'settings'}>
    <Settings bind:this={settings} bind:theme {batchSource}
      onread={(prefs) => writing = prefs.writing_preferences} onprojects={refreshCounts}
      onclose={() => navigate(previous, previous === 'project' ? projectId : undefined)} />
  </main>
{/if}
{#if saved && notice}
  <div class="toast row" role="status">{notice}{#if notice === '定稿已保存' && saved?.body}<button class="text-button" onclick={copyFinal}>复制</button>{/if}</div>
{/if}
{/if}

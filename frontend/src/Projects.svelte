<script lang="ts">
  import { onMount } from 'svelte'
  import FolderGit from '@lucide/svelte/icons/folder-git-2'
  import { icons } from './icons'
  import { addProject, listProjects, removeBinding, removeProject, saveProject, scanProjects,
    type Project, type Repository } from './api'
  import { asError, toast } from './display'
  import Failure from './failure.svelte'

  let { busy = $bindable(), dirty = $bindable(), onchanged }: {
    busy: boolean
    dirty: boolean
    onchanged: () => void
  } = $props()

  let projects = $state<Project[]>()
  let folder = $state('')
  let found = $state<Repository[] | null>(null)
  let omitted = $state(0)
  let chosen = $state<string[]>([])
  let active = $state<Project | null>(null)
  let form = $state({ name: '', aliases: '', default_branch: '', setup_command: '', test_command: '', primary: false })
  let original = ''
  let error = $state<Error | null>(null)
  let notice = $state('')
  let last = () => refresh()
  const notify = toast()
  const changed = $derived(!!active && JSON.stringify(form) !== original)
  const shared = $derived(!!active?.remotes.some((row) => !row.is_default))
  $effect(() => { dirty = changed })
  onMount(() => { void refresh() })

  async function run(action: () => Promise<void>) {
    if (busy) return
    busy = true
    error = null
    notice = ''
    last = () => run(action)
    try {
      await action()
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  const load = async () => {
    projects = (await listProjects()).projects
    onchanged()
  }
  const reset = () => { found = null; chosen = []; error = null }

  export function refresh() {
    return run(load)
  }

  const scan = () => run(async () => {
    const result = await scanProjects(folder.trim())
    found = result.repositories
    omitted = result.omitted
    chosen = []
  })

  const register = (paths: string[]) => run(async () => {
    try {
      for (const path of paths) await addProject(path)
      reset()
      folder = ''
      notify('已登记 ' + paths.length + ' 个项目', (text) => notice = text)
    } finally {
      await load()
    }
  })

  function edit(project: Project) {
    active = project
    form = {
      name: project.name, aliases: project.aliases.join('，'), default_branch: project.default_branch ?? '',
      setup_command: project.setup_command ?? '', test_command: project.test_command ?? '', primary: false,
    }
    original = JSON.stringify(form)
    error = null
  }

  function close() {
    if (changed && !window.confirm('放弃未保存的修改？')) return
    active = null
    error = null
  }

  const save = () => run(async () => {
    if (!active) return
    await saveProject(active, {
      name: form.name, aliases: form.aliases.split(/[,，、\n]/).filter((word) => word.trim()),
      default_branch: form.default_branch || null, setup_command: form.setup_command || null,
      test_command: form.test_command || null, primary: form.primary,
    })
    active = null
    await load()
    notify('项目已保存', (text) => notice = text)
  })

  const toggle = (project: Project) => run(async () => {
    await saveProject(project, { enabled: !project.enabled })
    await load()
  })

  function remove(project: Project) {
    if (!window.confirm('移除项目「' + project.name + '」的登记？本机文件夹不会被改动。')) return
    void run(async () => {
      await removeProject(project.id)
      await load()
    })
  }

  const forget = (id: string) => run(async () => {
    await removeBinding(id)
    await load()
  })
</script>

<div class="sheet projects" class:compact={!!active}>
  {#if active}
    <form class="group block" onsubmit={(event) => { event.preventDefault(); void save() }}>
      <h3 class="section-title">编辑项目<button type="button" class="text-button" disabled={busy} onclick={close}>取消</button></h3>
      <code class="path-code" title={active.path}>{active.path}</code>
      <label>名称<input required maxlength="60" disabled={busy} bind:value={form.name} /></label>
      <label>别名
        <input placeholder="例如：订单，订单系统" disabled={busy} bind:value={form.aliases} />
        来信提到名称或别名时会推荐这个项目，用逗号分开。
      </label>
      {#if active.git}
        <label>默认分支<input spellcheck="false" disabled={busy} bind:value={form.default_branch} /></label>
        <label>准备命令<input placeholder="例如：pnpm install" spellcheck="false" disabled={busy} bind:value={form.setup_command} /></label>
        <label>测试命令
          <input placeholder="例如：pnpm test" spellcheck="false" disabled={busy} bind:value={form.test_command} />
          勾选「修改项目代码」后，Agent 可在独立副本中按这两条命令准备环境、运行测试。
        </label>
        {#if shared}
          <label class="switch"><input type="checkbox" disabled={busy} bind:checked={form.primary} />设为这个仓库的默认文件夹</label>
        {/if}
      {/if}
      <div class="actions">
        <button class="primary" disabled={busy || !changed || !form.name.trim()}>保存项目</button>
      </div>
    </form>
  {:else}
    <form class="group block" onsubmit={(event) => { event.preventDefault(); void scan() }}>
      <h3 class="section-title">添加项目</h3>
      <div class="folder-tools">
        <label>本机文件夹
          <input placeholder="例如 D:\code，或某个项目的文件夹" spellcheck="false" disabled={busy} bind:value={folder} oninput={reset} />
        </label>
        <div class="actions">
          <button type="button" class="secondary" disabled={busy || !folder.trim()} onclick={() => register([folder.trim()])}>直接登记这个文件夹</button>
          <button class={found?.length ? 'secondary' : 'primary'} disabled={busy || !folder.trim()}>{@html icons.search}查找仓库</button>
        </div>
      </div>
      <p class="muted">查找这个文件夹和下一级里的 Git 仓库。普通文件夹可以直接登记，用于归集消息和事项。</p>
      {#if found}
        {#each found as row (row.path)}
          <label class="switch">
            <input type="checkbox" value={row.path} disabled={busy || row.added} bind:group={chosen} />
            <span class="truncate" title={row.path}>{row.name}<span class="muted">　{row.added ? '已登记' : row.remotes.join('，') || '没有远端地址'}</span></span>
          </label>
        {:else}<p class="muted">没有找到 Git 仓库。普通文件夹可以直接登记，但不能用来改代码。</p>{/each}
        {#if omitted}<p class="muted">还有 {omitted} 个仓库未列出，请选择更具体的文件夹。</p>{/if}
        {#if found.length}
          <div class="actions"><button type="button" class="primary" disabled={busy || !chosen.length}
            onclick={() => register([...chosen])}>登记选中的 {chosen.length} 个</button></div>
        {/if}
      {/if}
    </form>
    {#if projects}
      <div class="group block">
        <h3 class="section-title">已登记项目<span class="muted">{projects.length} 个</span></h3>
        {#each projects as project (project.id)}
          <div class="between" role="group" aria-label={project.name}>
            {#if project.git}<FolderGit aria-hidden="true" />{:else}{@html icons.project}{/if}
            <div class="stack grow">
              <span>{project.name}{#if project.aliases.length}<span class="muted">　{project.aliases.join('，')}</span>{/if}</span>
              <span class="muted truncate" title={project.path}>{project.path}</span>
              {#each project.remotes as row}
                <span class="muted truncate">{row.remote}{row.is_default ? '' : ' · 默认使用另一个文件夹'}</span>
              {/each}
              <span class="status">
                <span class="dot {!project.available ? 'bad' : project.enabled ? 'ok' : 'idle'}"></span>
                {!project.available ? '文件夹不可用' : project.enabled ? '使用中' : '已停用'}{project.git || !project.available ? '' : ' · 普通文件夹'}
              </span>
              {#each project.bindings as binding (binding.id)}
                <span class="row muted">已记住{binding.kind === 'sender' ? '发件人' : '域名'}　{binding.label}
                  <button type="button" class="text-button" disabled={busy} onclick={() => forget(binding.id)}>取消记住</button></span>
              {/each}
            </div>
            <div class="row">
              <button type="button" class="text-button" disabled={busy} onclick={() => edit(project)}>编辑</button>
              <button type="button" class="text-button" disabled={busy} onclick={() => remove(project)}>移除</button>
              <button type="button" class="secondary" disabled={busy} onclick={() => toggle(project)}>{project.enabled ? '停用' : '启用'}</button>
            </div>
          </div>
        {:else}<p class="muted">还没有登记项目。登记后，来信会按仓库链接、发件人或名称对应到本机文件夹。</p>{/each}
      </div>
    {/if}
  {/if}
  {#if error}<Failure {error} {busy} onfix={() => last()} />{/if}
</div>
{#if notice}<div class="toast" role="status">{notice}</div>{/if}

<style>
  .folder-tools { display: flex; gap: var(--sp-3); flex-wrap: wrap; align-items: end; }
  .folder-tools label { flex: 1 1 var(--sidebar); }
  .folder-tools .actions { min-height: var(--field); }
  .between .grow { flex: 1 1 var(--sidebar); gap: var(--sp-1); }
  .between > :global(svg) { align-self: flex-start; }
  .between > .row { margin-inline-start: auto; }
</style>

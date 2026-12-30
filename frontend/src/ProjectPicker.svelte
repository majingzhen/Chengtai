<script lang="ts">
  import { listProjects, type Clue, type Item, type Project } from './api'
  import { asError } from './display'
  import Failure from './failure.svelte'

  let { item, disabled, readonly, onchoose }: {
    item: Item
    disabled: boolean
    readonly: boolean
    onchoose: (project: string | null, remember?: Clue['kind']) => Promise<void>
  } = $props()
  const info = $derived(item.project)
  let projects = $state<Project[] | null>(null)
  let selected = $state('')
  let remember = $state<Clue['kind'] | ''>('')
  let error = $state<Error | null>(null)

  async function open() {
    error = null
    try {
      projects = (await listProjects()).projects.filter((project) => project.enabled)
      selected = info.current?.id ?? info.candidates[0]?.id ?? ''
      remember = ''
    } catch (cause) {
      error = asError(cause)
    }
  }

  async function save() {
    await onchoose(selected || null, selected && remember ? remember : undefined)
    projects = null
  }
</script>

{#if info.current || info.registered}
  <section class="stack" aria-label="所属项目">
    <h2 class="section-title">项目
      {#if !readonly && !projects}
        <button class="text-button" {disabled} onclick={open}>{info.current ? '更换' : '选择项目'}</button>
      {/if}
    </h2>
    {#if info.current}
      <p>{info.current.name}<span class="muted">　{info.basis}</span></p>
      <p class="muted truncate" title={info.current.path}>{info.current.path}</p>
      {#if !info.current.available}<p class="field-error">这个文件夹现在不可用，可能已移动或删除。</p>{/if}
    {:else if info.origin === 'user'}
      <p class="muted">不属于任何已登记项目</p>
    {:else}
      <p class="muted">{info.origin === 'conflict' ? '合并的两个事项属于不同项目，请选择一个' : info.candidates.length ? '待确认，可能是：' : '待确认'}</p>
      {#if !readonly && !projects}
        {#each info.candidates as candidate (candidate.id)}
          <div class="between">
            <span>{candidate.name}<span class="muted">　{candidate.basis}</span></span>
            <button class="secondary" {disabled} onclick={() => onchoose(candidate.id)}>归到 {candidate.name}</button>
          </div>
        {/each}
      {/if}
    {/if}
    {#if projects}
      <form class="stack" onsubmit={(event) => { event.preventDefault(); void save() }}>
        <select aria-label="选择项目" {disabled} bind:value={selected}>
          <option value="">不属于任何项目</option>
          {#each projects as project (project.id)}<option value={project.id}>{project.name}</option>{/each}
        </select>
        {#if selected}
          {#each info.remember as clue (clue.kind)}
            <label class="switch">
              <input type="checkbox" {disabled} checked={remember === clue.kind}
                onchange={(event) => remember = event.currentTarget.checked ? clue.kind : ''} />
              以后{clue.kind === 'sender' ? '「' + clue.label + '」' : '来自 ' + clue.label + ' '}的来信都归到这里
            </label>
          {/each}
        {/if}
        <div class="actions">
          <button type="button" class="text-button" {disabled} onclick={() => projects = null}>取消</button>
          <button class="primary" {disabled}>确认项目</button>
        </div>
      </form>
    {/if}
    {#if error}<Failure {error} busy={disabled} onfix={open} />{/if}
  </section>
{/if}

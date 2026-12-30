<script lang="ts">
  import { onMount } from 'svelte'
  import { FREE_BUDGET, getSettings, saveSettings, validBudget, type Budget, type Settings } from './api'
  import { asError, toast } from './display'
  import Failure from './failure.svelte'
  import BudgetFields from './BudgetFields.svelte'

  let { busy = $bindable(), dirty = $bindable() }: { busy: boolean; dirty: boolean } = $props()
  let saved = $state<Settings>()
  let budget = $state<Budget>({ ...FREE_BUDGET })
  let error = $state<Error | null>(null)
  let notice = $state('')
  const notify = toast()
  const changed = $derived(!!saved && JSON.stringify(budget) !== JSON.stringify(saved.default_budget))
  $effect(() => { dirty = changed })
  onMount(() => { void update(false) })

  async function update(save: boolean) {
    if (busy || (save && !validBudget(budget))) return
    busy = true
    error = null
    try {
      saved = save && saved ? await saveSettings({ version: saved.version, default_budget: budget }) : await getSettings()
      budget = { ...saved.default_budget }
      if (save) notify('默认预算已保存', (text) => notice = text)
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }
</script>

<div class="sheet compact">
  <section class="group block" aria-label="默认运行预算">
    <h3 class="section-title">默认上限</h3>
    {#if saved}
      <BudgetFields bind:budget disabled={busy} rows />
      <div class="actions">
        <button class="text-button" disabled={busy} onclick={() => budget = { ...FREE_BUDGET, max_file_bytes: null }}>全部不限</button>
        <button class="primary" disabled={busy || !changed || !validBudget(budget)} onclick={() => update(true)}>保存默认预算</button>
      </div>
    {/if}
    {#if error}<Failure {error} {busy} onfix={(action) => update(action === 'retry' && changed)} />{/if}
  </section>
</div>
{#if notice}<div class="toast" role="status">{notice}</div>{/if}

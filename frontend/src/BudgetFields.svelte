<script lang="ts">
  import { budgetFields, validBudget, type Budget } from './api'

  let { budget = $bindable(), disabled = false, rows = false }: { budget: Budget; disabled?: boolean; rows?: boolean } = $props()
</script>

<div class="limits" class:rows>
  {#each budgetFields as field}
    <label><span>{field.label}{rows ? '' : '（' + field.unit + '）'}</span>
      <input type="number" placeholder="不限" aria-label={field.label} min="1" step="1" {disabled}
        value={budget[field.key] ?? ''}
        oninput={(event) => {
          const input = event.currentTarget
          budget[field.key] = input.validity.badInput ? NaN : input.value ? input.valueAsNumber : null
        }} />
      {#if rows}<span class="muted">{field.unit}</span>{/if}
    </label>
  {/each}
</div>
{#if !validBudget(budget)}
  <p class="field-error">运行上限请填正整数，留空表示不限。</p>
{:else}
  <p class="muted">留空表示不限。文本与文件在交付时核对，用量以工具上报为准。</p>
{/if}

<style>
  .limits { display: grid; grid-template-columns: repeat(auto-fit, minmax(142px, 1fr)); gap: var(--sp-3); }
  label { min-width: 0; }
  input { width: 100%; }
  .rows { display: flex; flex-direction: column; gap: 0; }
  .rows label {
    display: grid;
    grid-template-columns: minmax(0, 1fr) min(40%, var(--sidebar)) var(--sp-7);
    align-items: center;
    padding-block: var(--sp-3);
    border-top: var(--line-width) solid var(--line);
  }
</style>

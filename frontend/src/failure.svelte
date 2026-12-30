<script lang="ts">
  import { ApiError } from './api'
  import { icons } from './icons'

  let { error, onfix, page = false, busy = false }: {
    error: Error
    onfix: (action: string) => void
    page?: boolean
    busy?: boolean
  } = $props()
  const fix = $derived(error instanceof ApiError ? error.fix : { label: '重试', action: 'retry' })
</script>

<div role="alert" class={page ? 'empty' : 'banner'}>
  {#if page}
    {@html icons.inbox}
    <h2>{error.message}</h2>
  {:else}
    <span>{error.message}</span>
  {/if}
  {#if fix}
    <button type="button" class={page ? 'secondary' : 'text-button'} disabled={busy}
      onclick={() => onfix(fix.action)}>{fix.label}</button>
  {/if}
</div>

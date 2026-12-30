<script lang="ts">
  import { onMount } from 'svelte'
  import { ApiError, getOperation, submitOperation, type Proposal } from './api'
  import { asError } from './display'

  let { proposal, title, onclose }: {
    proposal: Proposal
    title: string
    onclose: (result: 'done' | 'cancelled' | 'refresh') => void
  } = $props()
  const preview = $derived(proposal.preview)
  const edited = $derived(preview.action === 'accept_with_edits')
  const rejected = $derived(preview.action === 'reject')
  let dialog: HTMLDialogElement
  let busy = $state(false)
  let error = $state<Error | null>(null)
  let retry = $state<'cancel' | 'confirm'>('confirm')
  let failed = false
  const fix = $derived(error instanceof ApiError ? error.fix : { action: 'retry', label: '重试' })

  onMount(() => {
    dialog.showModal()
    return () => dialog.close()
  })

  async function submit(action: 'cancel' | 'confirm', refresh = false) {
    if (busy) return
    busy = true
    retry = action
    try {
      // 已执行并返回失败回执的提案可重试，取消接口只接受尚未执行的提案。
      if (failed && action === 'cancel') {
        onclose(refresh ? 'refresh' : 'cancelled')
        return
      }
      let result
      try {
        result = await submitOperation(proposal.id, action)
      } catch (cause) {
        if (action !== 'cancel' || !(cause instanceof ApiError) || cause.code !== 'invalid_state') throw cause
        result = await getOperation(proposal.id)
        if (result.status === 'proposed') throw cause
      }
      if (result.status === 'error') {
        failed = true
        error = new ApiError(result.receipt)
        return
      }
      if (result.status === 'done') onclose('done')
      else onclose(refresh ? 'refresh' : 'cancelled')
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  function keydown(event: KeyboardEvent) {
    if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) event.preventDefault()
  }
</script>

<svelte:window onkeydown={keydown} />
<dialog bind:this={dialog} aria-labelledby="decision-title" oncancel={(event) => {
  event.preventDefault()
  void submit('cancel')
}}>
  <div class="block">
    <h2 id="decision-title">{rejected ? '打回重做' : edited ? '修改后通过' : preview.closed ? '通过并完成' : '通过'}</h2>
    {#if error}
      <p class="banner" role="alert">{error.message}</p>
    {:else}
      <dl>
        <dt>事项</dt><dd>{title}</dd>
        <dt>交付物</dt>
        <dd>
          {#if preview.artifacts && preview.artifacts.length > 1}
            {#each preview.artifacts as artifact}
              <div>{artifact.name} · 第 {artifact.version + (artifact.edited ? 1 : 0)} 版{artifact.edited ? '（你修改过）' : ''}</div>
            {/each}
          {:else}
            {preview.name} · 第 {preview.version} 版{edited ? '（你修改过）' : proposal.pins.brief_version ? '（Agent）' : '（手写）'}
          {/if}
        </dd>
        {#if preview.branch}
          <dt>项目</dt><dd>{preview.project_name} · {preview.base?.slice(0, 10)}</dd>
          <dt>本地分支</dt><dd>创建 <code>{preview.branch}</code> 并提交补丁</dd>
        {/if}
        <dt>依据</dt><dd>{preview.message_count} 条原文 · 上下文第 {proposal.pins.context_version} 版
          {#if proposal.pins.brief_version} · 委托单第 {proposal.pins.brief_version} 版{/if}</dd>
        {#if rejected}
          <dt>打回理由</dt><dd>{proposal.params.reason}</dd>
          <dt>将会</dt><dd>把任务标为需重做，重做时附上这条理由</dd>
        {:else}
          <dt>将会</dt>
          <dd>
            {#if preview.artifacts && preview.artifacts.length > 1}
              一起保存 {preview.artifacts.length} 份定稿
            {:else}
              {edited ? '另存为第 ' + (preview.version + 1) + ' 版并定稿' : '保存为定稿'}
            {/if}
            <br />{preview.closed ? '把事项标为完成' : '事项保持进行中'}
          </dd>
        {/if}
        <dt>不会</dt><dd>向任何人发送</dd>
      </dl>
    {/if}
  </div>
  <footer class="actions">
    <button class="secondary" disabled={busy} onclick={() => submit('cancel')}>取消</button>
    {#if !error}
      <button class="primary" disabled={busy} aria-busy={busy && retry === 'confirm'} onclick={() => submit('confirm')}><span>确认</span></button>
    {:else if fix}
      {#if fix.action === 'retry'}
        <button class="primary" disabled={busy} onclick={() => submit(retry)}>{fix.label}</button>
      {:else}
        <button class="primary" disabled={busy} onclick={() => submit('cancel', true)}>重新查看</button>
      {/if}
    {/if}
  </footer>
</dialog>

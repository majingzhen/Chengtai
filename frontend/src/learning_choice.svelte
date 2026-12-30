<script lang="ts">
  import { categories, type Category, type Learning } from './api'

  let { choice = $bindable(), invalid = $bindable(), busy, content, category, hasSource,
    rejectReason, sensitive = false }: {
    choice: Learning
    invalid: boolean
    busy: boolean
    content?: string
    category?: Category
    hasSource: boolean
    rejectReason?: string
    sensitive?: boolean
  } = $props()
  const scopes = { chat: '这个会话', account: '这个账号', source: '这个来源' }
  let savedTerm = ''
  let savedScope: keyof typeof scopes = 'chat'
  let details = $state<HTMLDetailsElement>()
  let termInput = $state<HTMLInputElement>()
  const term = $derived(choice.term?.trim() ?? '')
  const always = $derived(choice.learn === 'always')
  const invalidTerm = $derived(!!content && !!term && (Array.from(term).length < 2 || Array.from(term).length > 32 ||
    /[|\r\n]/.test(term) || !content.toLowerCase().includes(term.toLowerCase())))
  const badReason = $derived(always && !!rejectReason && /[|\r\n]/.test(rejectReason.trim()))
  $effect(() => {
    invalid = choice.learn !== 'policy' && (invalidTerm || badReason ||
      (always && !!category && !term && !choice.confirm_exact))
  })

  function select(learn: Learning['learn']) {
    if (learn === choice.learn) return
    if (choice.learn !== 'policy') savedTerm = term
    if (choice.scope && always) savedScope = choice.scope
    if (learn === 'policy') choice = { learn, policy: 'collect_only' }
    else if (category) choice = { learn, term: savedTerm, scope: learn === 'always' ? savedScope : 'chat', confirm_exact: false }
    else choice = { learn }
  }

  export function focusTerm() {
    if (details) details.open = true
    termInput?.focus()
  }
</script>

<div class="stack">
  <div class="segments" role="group" aria-label="本次修正的效力">
    <button type="button" disabled={busy} aria-pressed={choice.learn === 'once'} onclick={() => select('once')}>就这一次</button>
    <button type="button" disabled={busy || sensitive || (!!category && !hasSource)} aria-pressed={always}
      onclick={() => select('always')}>以后都这样</button>
    <button type="button" disabled={busy || sensitive || !hasSource} aria-pressed={choice.learn === 'policy'}
      onclick={() => select('policy')}>设置规则</button>
  </div>
  {#if choice.learn === 'policy'}
    <div class="row">
      <label class="switch"><input type="radio" bind:group={choice.policy} value="collect_only" disabled={busy} />该会话只收录</label>
      <label class="switch"><input type="radio" bind:group={choice.policy} value="sensitive" disabled={busy} />该来源一律涉密</label>
    </div>
    {#if choice.policy === 'sensitive'}
      <p class="muted">已有来信和关联事项也会标为涉密，撤销策略后仍保留保护。</p>
    {/if}
  {:else if sensitive}
    <p class="muted">涉密修正仅计次。</p>
  {:else if category && content}
    {#if always}
      <div class="row">
        <input class="grow" aria-label="匹配词" bind:this={termInput} bind:value={choice.term} placeholder="匹配词" disabled={busy}
          oninput={() => choice.confirm_exact = false} aria-invalid={invalidTerm} />
        <select aria-label="作用范围" bind:value={choice.scope} disabled={busy}>
          {#each Object.entries(scopes) as [key, label]}<option value={key}>{label}</option>{/each}
        </select>
      </div>
      {#if !term}
        <label class="switch"><input type="checkbox" bind:checked={choice.confirm_exact} disabled={busy} />确认仅匹配相同原文</label>
      {/if}
      <p class="muted">以后{scopes[choice.scope!]}里{term ? '含「' + term + '」' : '与此同文'}的来信都归为{categories[category]}。</p>
    {:else}
      <details bind:this={details}>
        <summary>{term ? '本次匹配词「' + term + '」' : '本次仅匹配相同原文'}</summary>
        <input aria-label="匹配词" bind:this={termInput} bind:value={choice.term} disabled={busy} aria-invalid={invalidTerm} placeholder="留空只匹配同文" />
      </details>
    {/if}
    {#if invalidTerm}<p class="field-error">请从原文选取 2–32 个连续字符，避开竖线。</p>{/if}
  {:else if always && rejectReason !== undefined}
    {#if badReason}<p class="field-error">请用一行写明缺少的验收标准，避开竖线。</p>
    {:else}<p class="muted">将这条打回理由记为新委托单的验收标准建议。</p>{/if}
  {:else if always}
    <p class="muted">将修改后的篇幅、排版、称呼和句末习惯记为写作偏好。</p>
  {/if}
</div>

<script lang="ts">
  import { saveMessage, type Receipt } from './api'
  import { asError } from './display'
  import Failure from './failure.svelte'

  let { onsaved, busy = $bindable(), hasDraft = $bindable() }: {
    onsaved: (receipt: Receipt) => void
    busy: boolean
    hasDraft: boolean
  } = $props()
  let content = $state('')
  let sender = $state('')
  let chat = $state('')
  let sensitive = $state(false)
  let editor: HTMLTextAreaElement
  let error = $state<Error | null>(null)
  let validation = $state('')
  let submissionId: string | undefined
  const length = $derived(Array.from(content).length)
  $effect(() => { hasDraft = !!content || !!sender || !!chat || sensitive })

  export function focus() { editor.focus() }

  function changed() {
    submissionId = undefined
    error = null
    validation = ''
  }

  export function sample() {
    content = '请确认新版上线清单，今天 16 点前给我回复。'
    changed()
    focus()
  }

  async function submit() {
    if (busy) return
    if (!content.trim() || content.includes('\0') || length > 20000) {
      validation = length > 20000 ? '消息超过 20,000 字，请分段保存。' : '请输入有效的消息内容。'
      focus()
      return
    }
    busy = true
    error = null
    try {
      submissionId ??= crypto.randomUUID()
      const receipt = await saveMessage({
        submission_id: submissionId, content, sensitive,
        sender: sender === '' ? null : sender, chat_name: chat === '' ? null : chat,
      })
      content = ''
      sender = ''
      chat = ''
      sensitive = false
      changed()
      onsaved(receipt)
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  function shortcut(event: KeyboardEvent) {
    if ((event.ctrlKey || event.metaKey) && event.key === 'Enter' && !event.isComposing) {
      event.preventDefault()
      void submit()
    }
  }
</script>

<svelte:window onbeforeunload={(event) => { if (hasDraft) event.preventDefault() }} />
<form class="stack" oninput={changed} onsubmit={(event) => { event.preventDefault(); void submit() }}>
  <textarea aria-label="消息原文" placeholder="粘贴消息或输入原文" aria-invalid={!!validation || length > 20000}
    bind:this={editor} bind:value={content} rows="4" disabled={busy} onkeydown={shortcut}></textarea>
  {#if validation}<p class="field-error" role="alert">{validation}</p>{/if}
  <div class="between muted">
    {#if !content}<button class="text-button" type="button" disabled={busy} onclick={sample}>填入示例</button>
    {:else}<span>{length.toLocaleString('zh-CN')} / 20,000</span>{/if}
    <span>Ctrl / ⌘ + Enter</span>
  </div>
  <div class="row">
    <input class="grow" aria-label="发送者" placeholder="发送者" bind:value={sender} disabled={busy} onkeydown={shortcut} />
    <input class="grow" aria-label="会话" placeholder="会话" bind:value={chat} disabled={busy} onkeydown={shortcut} />
  </div>
  {#if error}<Failure {error} {busy} onfix={(action) => action === 'retry' ? submit() : focus()} />{/if}
  <div class="between">
    <label class="switch"><input type="checkbox" role="switch" bind:checked={sensitive} disabled={busy} />标为涉密</label>
    <button class="primary" disabled={busy} aria-busy={busy}><span>存入收件箱</span></button>
  </div>
</form>

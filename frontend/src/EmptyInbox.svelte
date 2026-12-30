<script lang="ts">
  import { icons } from './icons'
  let { filtered, onreset }: { filtered: boolean; onreset: () => void } = $props()
</script>

<div class="empty">
  {@html icons.inbox}
  <h2>{filtered ? '暂无符合条件的消息' : '收件箱还是空的'}</h2>
  <p>{filtered ? '切换筛选条件查看其他消息。' : '粘贴的消息会按时间排列在这里。'}</p>
  {#if filtered}<button class="secondary" onclick={onreset}>查看全部消息</button>{/if}
</div>

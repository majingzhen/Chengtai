<script lang="ts">
  import { onMount } from 'svelte'
  import Inbox from '@lucide/svelte/icons/inbox'
  import FolderGit from '@lucide/svelte/icons/folder-git-2'
  import BookOpen from '@lucide/svelte/icons/book-open'
  import ShieldCheck from '@lucide/svelte/icons/shield-check'
  import BrainCircuit from '@lucide/svelte/icons/brain-circuit'
  import Bot from '@lucide/svelte/icons/bot'
  import Gauge from '@lucide/svelte/icons/gauge'
  import Bell from '@lucide/svelte/icons/bell'
  import Palette from '@lucide/svelte/icons/palette'
  import DatabaseBackup from '@lucide/svelte/icons/database-backup'
  import ClipboardCheck from '@lucide/svelte/icons/clipboard-check'
  import Unplug from '@lucide/svelte/icons/unplug'
  import { icons } from './icons'
  import { ApiError, createBackup, getPreferences, getSettings, resolveHypothesis, savePreferences, saveSettings,
    type BackupReceipt, type Plugin, type Preferences, type Settings } from './api'
  import { asError, shortTime, toast } from './display'
  import Failure from './failure.svelte'
  import AgentSettings from './AgentSettings.svelte'
  import BudgetSettings from './BudgetSettings.svelte'
  import ModelSettings from './model_settings.svelte'
  import Projects from './Projects.svelte'
  import Sources from './Sources.svelte'
  import Storage from './Storage.svelte'
  import { showTrace, setShowTrace } from './preferences'
  import { notificationError, notificationPermission, notificationsEnabled, requestingPermission, setNotifications } from './notifications'

  let { theme = $bindable(), batchSource, onread, onclose, onprojects }: {
    batchSource?: Plugin
    theme: 'system' | 'light' | 'dark'
    onread: (prefs: Preferences) => void
    onclose: () => void
    onprojects: () => void
  } = $props()
  const groups = [
    { title: '工作空间', items: [
      { name: '消息来源', icon: Inbox, hint: '添加收信渠道，查看各账号的连接状态和上次同步时间。' },
      { name: '项目', icon: FolderGit, hint: '登记本机文件夹或 Git 仓库，将来信和委托关联到对应项目。' },
      { name: '涉密与来源', icon: ShieldCheck, hint: '匹配涉密词的消息仅在本机由你处理。' },
    ] },
    { title: '智能与委托', items: [
      { name: '偏好学习', icon: BookOpen, hint: '管理分诊、写作和委托规则，确认从日常修正中发现的偏好。' },
      { name: '模型', icon: BrainCircuit, hint: '连接模型服务，分别选择分诊、汇总和委托使用的端点。' },
      { name: '本地 Agent', icon: Bot, hint: '管理这台电脑上的执行工具，每份委托单可以单独选择。' },
      { name: '运行预算', icon: Gauge, hint: '设置新委托的上限，重做时沿用委托单保存的数值。' },
    ] },
    { title: '通用', items: [
      { name: '通知', icon: Bell, hint: '选择是否在这台设备上接收浏览器提醒。' },
      { name: '外观', icon: Palette, hint: '调整工作台主题和运行详情的显示方式。' },
      { name: '备份', icon: DatabaseBackup, hint: '查看本机数据占用，备份工作台或单独导出运行材料。' },
    ] },
  ] as const
  const pages = groups.flatMap(({ items }) => [...items])
  const themes = { system: '跟随系统', light: '浅色', dark: '深色' }
  const modes = Object.keys(themes) as (keyof typeof themes)[]
  let group = $state<typeof pages[number]['name']>('偏好学习')
  const page = $derived(pages.find((entry) => entry.name === group)!)
  let panel: HTMLElement
  let open = $state(false)
  let prefs = $state<Preferences>()
  let settings = $state<Settings>()
  let content = $state('')
  let keywords = $state('')
  let latest = $state<string | null>(null)
  let editor = $state<HTMLTextAreaElement>()
  let busy = $state(false)
  let models = $state<ModelSettings>()
  let agentSettings = $state<AgentSettings>()
  let sources = $state<Sources>()
  let projects = $state<Projects>()
  let groupDirty = $state(false)
  let requested: typeof group | undefined
  let error = $state<Error | null>(null)
  let notice = $state('')
  let retrySave = $state(false)
  let folder = $state('')
  let backing = $state(false)
  let backupError = $state<Error | null>(null)
  let backupDone = $state<BackupReceipt | null>(null)
  const notify = toast()
  const correctionNames: Record<string, string> = {
    triage: '分诊修正', task: '任务改类', artifact: '交付物编辑', verdict: '打回', skip: '跳过',
  }
  const learning = $derived(group === '偏好学习')
  const dirty = $derived(groupDirty || (!!prefs && content !== prefs.content) ||
    (!!settings && keywords !== settings.sensitive_keywords.join('\n')))
  const invalid = $derived(error instanceof ApiError && ['edit_preferences', 'edit_input'].includes(error.fix?.action ?? ''))

  onMount(() => { void update(false) })

  function toggleNotifications(event: Event & { currentTarget: HTMLInputElement }) {
    const enable = event.currentTarget.checked
    event.currentTarget.checked = $notificationsEnabled
    void setNotifications(enable)
  }

  function select(value: typeof group) {
    if (group !== value) {
      if (dirty && !window.confirm('放弃未保存的修改？')) return
      prefs = undefined
      settings = undefined
      groupDirty = false
      group = value
      panel.scrollTop = 0
      notice = ''
      error = null
      latest = null
      backupError = null
      backupDone = null
      if (learning || value === '涉密与来源') void update(false)
    }
    open = true
  }

  async function update(save: boolean, compare = false) {
    if (busy) return
    busy = true
    retrySave = save
    error = null
    notice = ''
    try {
      if (learning) {
        const next = save && prefs ? await savePreferences(content, prefs.revision) : await getPreferences()
        prefs = next
        onread(next)
        if (compare) latest = next.content
        else content = next.content
      } else {
        const words = keywords.split('\n').filter((word) => word.trim())
        const next = save && settings ? await saveSettings({ version: settings.version, sensitive_keywords: words }) : await getSettings()
        settings = next
        if (compare) latest = next.sensitive_keywords.join('\n')
        else keywords = next.sensitive_keywords.join('\n')
      }
      if (!compare) latest = null
      if (save) notify(learning ? '偏好已保存' : '涉密词已保存', (text) => notice = text)
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
      if (requested) {
        select(requested)
        requested = undefined
      }
    }
  }

  function repair(action: string) {
    if (action === 'retry') return update(retrySave, !retrySave && dirty)
    if (action === 'reload_preferences' || action === 'show_latest') return update(false, true)
    editor?.focus()
  }

  async function resolve(key: string, action: 'promote' | 'discard') {
    if (!prefs || dirty || busy) return
    busy = true
    error = null
    retrySave = false
    try {
      prefs = await resolveHypothesis(key, action, prefs.revision)
      content = prefs.content
      onread(prefs)
      notify(action === 'promote' ? '已设为亲口规则' : '假设已作废', (text) => notice = text)
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  async function revoke(scope: string) {
    if (!settings || busy) return
    busy = true
    error = null
    retrySave = false
    try {
      const policies = { ...settings.policies }
      delete policies[scope]
      settings = await saveSettings({ version: settings.version, policies })
      notify('策略已撤销', (text) => notice = text)
    } catch (cause) {
      error = asError(cause)
    } finally {
      busy = false
    }
  }

  async function runBackup() {
    const target = folder.trim()
    if (!target || backing) return
    backing = true
    backupError = null
    backupDone = null
    try {
      backupDone = await createBackup(target)
      notify('备份已保存', (text) => notice = text)
    } catch (cause) {
      backupError = asError(cause)
    } finally {
      backing = false
    }
  }

  export function showGroup(value: typeof group) {
    if (busy && (learning || group === '涉密与来源')) requested = value
    else select(value)
  }

  export function refresh() {
    if (!dirty && (learning || group === '涉密与来源')) void update(false)
    if (!dirty && group === '模型') void models?.refresh()
    if (!dirty && group === '本地 Agent') void agentSettings?.refresh()
    if (!dirty && group === '消息来源') void sources?.refresh()
    if (!dirty && group === '项目') void projects?.refresh()
  }

  export function escape() {
    if (busy) return
    if (models?.collapse()) return
    if (open && window.matchMedia('(width < 1200px)').matches) open = false
    else onclose()
  }
</script>

<svelte:window onbeforeunload={(event) => { if (dirty) event.preventDefault() }} />
<div class="workspace settings" class:open>
  <section class="list-pane" aria-label="设置分组">
    <header class="toolbar"><h2>设置</h2></header>
    {#each groups as section}
      <div class="settings-links" role="group" aria-label={section.title}>
        <h3>{section.title}</h3>
        {#each section.items as entry}
          <button disabled={busy} aria-label={entry.name} aria-pressed={group === entry.name} onclick={() => select(entry.name)}>
            <entry.icon aria-hidden="true" strokeWidth={1.7} />
            <span class="grow">{entry.name}</span>
            <span class="link-arrow">{@html icons.next}</span>
          </button>
        {/each}
      </div>
    {/each}
  </section>
  <section class="detail" aria-label="设置内容" bind:this={panel}>
    <header class="settings-title">
      <button class="secondary back" onclick={() => open = false}>{@html icons.previous}返回设置</button>
      <div class="title-copy">
        <span class="title-symbol" aria-hidden="true"><page.icon strokeWidth={1.7} /></span>
        <h2>{group}</h2>
        <p>{page.hint}</p>
      </div>
      <button class="secondary exit-settings" disabled={busy} onclick={onclose}>{@html icons.close}关闭设置</button>
    </header>
    {#if group === '消息来源'}
      <Sources bind:this={sources} bind:busy bind:dirty={groupDirty} />
    {:else if group === '项目'}
      <Projects bind:this={projects} bind:busy bind:dirty={groupDirty} onchanged={onprojects} />
    {:else if group === '模型'}
      <ModelSettings bind:this={models} bind:busy bind:dirty={groupDirty} {batchSource} onprotected={() => select('涉密与来源')} />
    {:else if group === '本地 Agent'}
      <AgentSettings bind:this={agentSettings} bind:busy bind:dirty={groupDirty} />
    {:else if group === '运行预算'}
      <BudgetSettings bind:busy bind:dirty={groupDirty} />
    {:else if group === '通知'}
      <div class="sheet compact">
        <section class="group stack">
          <label class="switch setting-switch">
            <span>浏览器系统通知</span>
            <input type="checkbox" role="switch" aria-label="浏览器系统通知" checked={$notificationsEnabled}
              disabled={$requestingPermission || $notificationPermission === 'unsupported' || $notificationPermission === 'denied'}
              onchange={toggleNotifications} />
          </label>
          <div role="status" class="muted">
            {#if $notificationPermission === 'unsupported'}当前浏览器不支持系统通知。
            {:else if $notificationPermission === 'denied'}浏览器已阻止通知。请在地址栏的网站设置中允许通知后再开启。
            {:else if $requestingPermission}正在更新通知设置…
            {:else if $notificationError}{$notificationError}
            {:else if $notificationsEnabled}已开启，请保持澄台页面打开，窗口可以最小化。
            {:else}已关闭。开启后需保持澄台页面打开，窗口可以最小化。{/if}
          </div>
        </section>
        <section class="group block">
          <h3 class="section-title">提醒内容</h3>
          <ul class="notice-types">
            <li><ClipboardCheck aria-hidden="true" /><span>委托已交付<small>点击通知，查看并验收交付物。</small></span></li>
            <li><Bot aria-hidden="true" /><span>Agent 等待回答<small>回到暂停的任务，补充信息后继续执行。</small></span></li>
            <li><Unplug aria-hidden="true" /><span>消息来源连接失败<small>打开消息来源，检查账号及连接状态。</small></span></li>
          </ul>
          <p class="muted">涉密事项只显示「有一条新提醒」。</p>
        </section>
      </div>
    {:else if group === '外观'}
      <div class="sheet compact">
        <div class="group block">
          <h3 class="section-title">主题</h3>
          <div class="theme-grid" role="group" aria-label="主题">
            {#each modes as value}
              <button type="button" class="theme-option" aria-pressed={theme === value} data-preview={value} onclick={() => theme = value}>
                <span class="theme-thumb" aria-hidden="true">
                  {#if value === 'system'}
                    <span class="system-preview">
                      <span class="half light">
                        <span class="preview-window"><i class="preview-side"></i><i class="preview-title"></i><i class="preview-line"></i><i class="preview-line short"></i></span>
                      </span>
                      <span class="half dark">
                        <span class="preview-window"><i class="preview-side"></i><i class="preview-title"></i><i class="preview-line"></i><i class="preview-line short"></i></span>
                      </span>
                    </span>
                  {:else}
                    <span class="mini-side">
                      <i class="mini-brand"></i><i class="mini-pill on"></i><i class="mini-pill"></i><i class="mini-pill short"></i>
                    </span>
                    <span class="mini-main">
                      <i class="mini-heading"></i>
                      <i class="mini-card"><b></b><b></b></i>
                      <i class="mini-line"></i>
                      <i class="mini-line short"></i>
                    </span>
                  {/if}
                </span>
                <span class="theme-name">{themes[value]}</span>
              </button>
            {/each}
          </div>
          <p class="muted">跟随系统时，界面会随系统的浅色或深色外观自动切换。</p>
        </div>
        <div class="group stack">
          <label class="switch setting-switch">
            <span>显示运行轨迹</span>
            <input type="checkbox" role="switch" aria-label="显示运行轨迹" checked={$showTrace}
              onchange={(event) => setShowTrace(event.currentTarget.checked)} />
          </label>
          <p class="muted">在运行状态和验收页展示每条命令、输出摘要、耗时与模型用量。</p>
        </div>
      </div>
    {:else if group === '备份'}
      <Storage />
      <div class="sheet pair">
        <div class="group stack">
          <h3 class="section-title">完整备份</h3>
          <p class="reading">把数据库、偏好文件 <code>LEARNED.md</code> 、运行材料和附件复制到指定文件夹。</p>
          <label>备份文件夹
            <input placeholder="例如 D:/chengtai-backup" bind:value={folder} disabled={backing} spellcheck="false"
              oninput={() => { backupError = null; backupDone = null }} />
          </label>
          <p class="backup-warn" role="note">备份中含有消息原文、来源授权码、模型密钥和推送密钥，请妥善保管，不要发送给他人。恢复到其他电脑或系统账号后，需要重新填写密钥。建议先停止运行中的任务再备份。</p>
          {#if backupError}<Failure error={backupError} busy={backing} onfix={() => void runBackup()} />{/if}
          {#if backupDone}<p class="backup-done" role="status">已备份到 {backupDone.target}</p>{/if}
          <div class="actions">
            <button class="primary" disabled={backing || !folder.trim()} onclick={() => void runBackup()}>
              <span>{backing ? '正在备份' : '备份到该文件夹'}</span>
            </button>
          </div>
        </div>
        <div class="group stack">
          <h3 class="section-title">恢复</h3>
          <p class="reading">恢复前先停止澄台服务，把备份恢复到新的数据目录。数据库、偏好文件和运行目录中的交付物文件会一并恢复。</p>
          <p class="muted">Windows 单文件版在程序所在目录执行</p>
          <div class="cmd-block"><code>.\Chengtai.exe restore "&lt;备份文件夹&gt;"</code></div>
          <p class="muted">源码版使用安装澄台的 Python 环境执行</p>
          <div class="cmd-block"><code>python -m chengtai restore "&lt;备份文件夹&gt;"</code></div>
          <p class="muted">单文件版默认写入 %LOCALAPPDATA%\Chengtai\data，源码版默认写入 backend/data。可用 CHENGTAI_DB_PATH 指定数据库文件。覆盖已有数据需加 --force。</p>
        </div>
      </div>
    {:else if prefs || settings}
      <div class="sheet pair policy-settings">
        <div class="group block">
          {#if latest !== null}
            <p class="muted">最新记录，请核对后合并下方修改。</p>
            <blockquote>{latest}</blockquote>
          {/if}
          {#if learning && prefs}
            <h3 class="section-title">偏好规则<button class="secondary" disabled={busy} onclick={() => update(false, dirty)}>重新读取</button></h3>
            <div class="row muted">
              <label for="learned" class="monospace">{prefs.filename}</label>
              <span>{prefs.count} 条规则</span><span>亲口 {prefs.effects.亲口}</span><span>印证 {prefs.effects.印证}</span>
            </div>
            <textarea id="learned" class="monospace" rows="9" bind:this={editor} spellcheck="false" disabled={busy}
              placeholder="例如 - 写作 | 称呼 | 您好 | 亲口"
              aria-invalid={invalid} bind:value={content} oninput={() => { notice = ''; if (invalid) error = null }}></textarea>
            {#if prefs.invalid_line !== null}
              <p class="banner" role="alert">{prefs.invalid_line ? '第 ' + prefs.invalid_line + ' 行格式有误。' : '文件格式有误。'}修复后保存即可恢复学习。待同步 {prefs.pending} 次修正。</p>
            {/if}
            <p class="muted">每行一条规则。删除整行即可取消偏好。以 # 开头的标题和以 &gt; 开头的备注会保留。</p>
            <details>
              <summary>查看规则格式与匹配顺序</summary>
              <code>- 分诊 | manual | 项目周报 | 无需处理 | 亲口</code>
              <code>- 写作 | 称呼 | 您好 | 印证</code>
              <code>- 委托 | 验收 | 上线清单必须含回滚项 | 亲口</code>
              <p>作用范围可以写来源、来源/账号或来源/账号/会话。省略来历时按亲口规则处理。</p>
              <p>分诊关键词为 2–32 个字符。类别可选需要处理、可等待、无需处理。「同文」利用指纹识别相同内容。多类规则冲突时交给你判断。</p>
              <p>写作可选篇幅（简短、适中、详细）、排版（单段、分段、分行列点）、称呼（你好、您好、省略称呼）和句末（句号、感叹号、问号、省略标点）。</p>
              <p>普通消息优先匹配同文、关键词偏好，再使用内置规则。{prefs.model_enabled ? '未匹配时由所选模型补充分诊。' : '模型分诊已关闭。'}涉密消息跳过偏好和模型。</p>
            </details>
          {:else if settings}
            <h3 class="section-title">涉密词<span class="muted">已保存 {settings.sensitive_keywords.length} 个</span></h3>
            <label>每行一个词，保存后对新消息生效。
              <textarea aria-label="涉密词" bind:this={editor} rows="8" aria-invalid={invalid} bind:value={keywords} disabled={busy}
                oninput={() => { notice = ''; if (invalid) error = null }}></textarea>
            </label>
          {/if}
          {#if error}<Failure {error} {busy} onfix={repair} />{/if}
          <div class="actions">
            <button class="primary" aria-busy={busy && retrySave} disabled={busy || !dirty} onclick={() => update(true)}>
              <span>{learning ? '保存偏好' : '保存涉密词'}</span>
            </button>
          </div>
        </div>
        {#if !learning && settings}
          <section class="group block">
            <h3 class="section-title">来源与会话策略</h3>
            {#each Object.entries(settings.policies) as [scope, policy]}
              <div class="between">
                <span>{scope} · {policy === 'sensitive' ? '一律涉密' : '只收录'}</span>
                <button class="secondary" disabled={busy} onclick={() => revoke(scope)}>撤销策略</button>
              </div>
            {:else}<p class="muted">没有单独设置策略的来源或会话。改判来信时可以选择按会话保存策略。</p>{/each}
          </section>
        {/if}
        {#if learning && prefs}
          <div class="block">
            <section class="group block">
              <h3 class="section-title">待确认的偏好<span class="muted">{prefs.hypotheses.length} 条假设</span></h3>
              {#each prefs.hypotheses as row (row.key)}
                <div class="stack">
                  <div class="between">
                    <span>{row.kind === '写作' ? '写作 · ' + row.term : row.source + (row.kind === '同文' ? ' · 同文' : ' · 含「' + row.term + '」')} → {row.value} · {row.count} / {prefs.threshold}</span>
                    <div class="row">
                      <button class="text-button" disabled={busy || dirty || prefs.invalid_line !== null} onclick={() => resolve(row.key, 'promote')}>设为规则</button>
                      <button class="text-button" disabled={busy || dirty || prefs.invalid_line !== null} onclick={() => resolve(row.key, 'discard')}>作废</button>
                    </div>
                  </div>
                  <details class="muted">
                    <summary>来源修正</summary>
                    {#each row.sources as evidence}
                      <p>{shortTime(evidence.created_at)} · {correctionNames[evidence.kind]} · {evidence.direction === 'support' ? '支持' : '相反'} · {evidence.id.slice(0, 8)}</p>
                    {/each}
                  </details>
                </div>
              {:else}<p class="muted">暂无假设。你改判来信或修改交付物后，可以在这里核对学习到的偏好。</p>{/each}
            </section>
            <section class="group block">
              <h3 class="section-title">修正记录</h3>
              <dl class="corrections">
                <dt>分诊修正</dt><dd>{prefs.corrections.triage ?? 0}</dd>
                <dt>任务改类</dt><dd>{prefs.corrections.task ?? 0}</dd>
                <dt>交付物编辑</dt><dd>{prefs.corrections.draft ?? 0}</dd>
                <dt>打回</dt><dd>{prefs.corrections.verdict ?? 0}</dd>
                <dt>跳过</dt><dd>{prefs.corrections.skip ?? 0}</dd>
              </dl>
            </section>
          </div>
        {/if}
      </div>
    {:else if error}
      <Failure {error} page onfix={repair} />
    {/if}
  </section>
</div>
{#if notice}<div class="toast" role="status">{notice}</div>{/if}

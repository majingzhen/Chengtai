export type Filter = 'all' | 'ordinary' | 'sensitive'
export const categories = { action: '需要处理', wait: '可等待', info: '无需处理' } as const
export type Category = keyof typeof categories

export interface Attachment {
  id: string
  filename: string
  content_type: string
  size: number
}

export interface Origin {
  source: string
  sender: string | null
  chat_name: string | null
  msg_time: string
  received_at: string
}

interface Message extends Origin {
  read: boolean
  id: string
  sensitive: boolean
  category: Category | null
}

export interface Summary extends Message {
  summary: string
  item_status: ItemStatus | null
}

export interface Detail extends Message {
  hint: string | null
  builtin_term: string | null
  material: boolean
  direction: 'in' | 'out' | 'system'
  account_id: string
  chat_id: string
  candidates: Pick<ItemSummary, 'id' | 'version' | 'title' | 'kind'>[]
  content: string
  html: string | null
  attachments: Attachment[]
  reason: string
  version: number
  matched_term: string | null
  suggested_term: string
  learning_pending: boolean
  writing_preferences: string[]
  item: {
    id: string
    kind: ItemKind
    title: string
    due_at: string | null
    status: ItemStatus
    version: number
    revision: number | null
    body: string | null
  } | null
}

export interface Settings {
  policies: Record<string, Policy>
  version: number
  sensitive_keywords: string[]
  default_budget: Budget
  triage_endpoint_id: string | null
  summary_endpoint_id: string | null
  'digest.min_interval_minutes': number
  delegate_endpoint_id: string | null
}

export interface EndpointFields {
  name: string
  base_url: string
  model: string
}

export interface ModelEndpoint extends EndpointFields {
  id: string
  version: number
  external: boolean
  has_key: boolean
  supports_tools: boolean | null
  last_ok_at: string | null
  failure: Failure | null
}

export interface Preferences {
  effects: { 亲口: number; 印证: number }
  hypotheses: Hypothesis[]
  threshold: number
  content: string
  revision: string
  filename: string
  count: number
  pending: number
  invalid_line: number | null
  corrections: Partial<Record<'triage' | 'draft' | 'task' | 'skip' | 'verdict', number>>
  model_enabled: boolean
  writing_preferences: string[]
}

export interface Hypothesis {
  key: string
  kind: '分诊' | '同文' | '写作'
  source: string
  term: string
  value: string
  count: number
  sources: { kind: string; id: string; direction: 'support' | 'against'; created_at: string }[]
}

export type Policy = 'collect_only' | 'sensitive'
export interface Learning {
  learn: 'once' | 'always' | 'policy'
  policy?: Policy
  scope?: 'source' | 'account' | 'chat'
  term?: string
  confirm_exact?: boolean
}

export interface Change {
  id: string
  learning: 'saved' | 'protected' | 'unchanged' | 'pending'
}

interface Page<T> {
  items: T[]
  next_cursor: string | null
  total: number
}

interface Submission {
  sender: string | null
  chat_name: string | null
  submission_id: string
  content: string
  sensitive: boolean
}

export interface Receipt {
  id: string
  replayed: boolean
  sensitive: boolean
}

interface Failure {
  code: string
  message: string
  retryable: boolean
  fix: { label: string; action: string } | null
  detail: Record<string, string | number>
}

export class ApiError extends Error implements Failure {
  readonly code: string
  readonly retryable: boolean
  readonly fix: Failure['fix']
  readonly detail: Failure['detail']

  constructor(failure: Failure) {
    super(failure.message)
    this.code = failure.code
    this.retryable = failure.retryable
    this.fix = failure.fix
    this.detail = failure.detail
  }
}

export function retryLabel(error: unknown, connectionLabel: string) {
  if (!(error instanceof ApiError)) return connectionLabel
  return error.retryable && error.fix?.action === 'retry' ? error.fix.label : null
}

const TOKEN_KEY = 'chengtai.panel_token'
export const BAD_TOKEN_EVENT = 'chengtai:bad-token'

function captureToken() {
  if (typeof window === 'undefined') return ''
  const match = /(?:^#|&)k=([^&]+)/.exec(window.location.hash)
  if (match) {
    try { sessionStorage.setItem(TOKEN_KEY, decodeURIComponent(match[1])) } catch { /* 存储不可用时仍可继续 */ }
    history.replaceState(null, '', window.location.pathname + window.location.search)
    return decodeURIComponent(match[1])
  }
  try { return sessionStorage.getItem(TOKEN_KEY) ?? '' } catch { return '' }
}

let panelToken = captureToken()

export function hasPanelToken() {
  return panelToken !== ''
}

export function setPanelToken(value: string) {
  panelToken = value
  try { sessionStorage.setItem(TOKEN_KEY, value) } catch { /* 存储不可用时仍可继续 */ }
}

export function clearPanelToken() {
  panelToken = ''
  try { sessionStorage.removeItem(TOKEN_KEY) } catch { /* 存储不可用时仍可继续 */ }
}

if (typeof window !== 'undefined') {
  // 同一标签页里打开新的令牌链接只改变地址片段，浏览器不会重新加载页面。
  window.addEventListener('hashchange', () => {
    if (/(?:^#|&)k=[^&]+/.test(window.location.hash)) window.location.reload()
  })
}

async function request<T>(url: string, options: RequestInit = {}, timeoutMs = 12000): Promise<T> {
  let response: Response
  const headers = new Headers(options.headers)
  if (panelToken) headers.set('X-Chengtai-Token', panelToken)
  try {
    response = await fetch(url, { cache: 'no-store', signal: AbortSignal.timeout(timeoutMs), ...options, headers })
  } catch {
    throw new Error('连接超时或服务已断开，请检查本地服务后重试。')
  }
  const data = await response.json().catch(() => null)
  if (data === null || (!response.ok && typeof data.message !== 'string')) {
    throw new Error('本地服务未返回有效响应，请稍后重试。')
  }
  if (!response.ok) {
    if (data.code === 'bad_token') window.dispatchEvent(new CustomEvent(BAD_TOKEN_EVENT))
    throw new ApiError(data)
  }
  return data
}

export function listMessages(filter: Filter, cursor: string | null, category = '', source = '', unread = false,
    account?: string, chat?: string, digestFilter?: string) {
  const query = new URLSearchParams()
  if (filter !== 'all') query.set('sensitive', String(filter === 'sensitive'))
  if (cursor) query.set('cursor', cursor)
  if (category) query.set('category', category)
  if (source) query.set('source', source)
  if (account) query.set('account_id', account)
  if (chat) query.set('chat_id', chat)
  if (digestFilter) query.set('digest_filter', digestFilter)
  if (unread) query.set('unread', 'true')
  return request<Page<Summary>>('/api/messages?' + query)
}

export function projectMessages(project: string, limit: number) {
  return request<Page<Summary>>('/api/messages?' + new URLSearchParams({ project, limit: String(limit) }))
}

export function getMessage(id: string) {
  return request<Detail>('/api/messages/' + encodeURIComponent(id))
}

function write<T>(url: string, data: object, method = 'POST') {
  return request<T>(url, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(data),
  })
}

export function saveMessage(data: Submission) {
  return write<Receipt>('/api/messages/manual', data)
}

export function markRead(id: string) {
  return write<{ id: string; read: true }>('/api/messages/' + encodeURIComponent(id) + '/read', {}, 'PUT')
}

export function classify(message: Detail, category: Category, choice: Learning,
                         target: ItemKind | null, confirmSkip: boolean) {
  return write<Change>('/api/messages/' + encodeURIComponent(message.id) + '/classify', {
    version: message.version, category, ...choice, confirm_skip: confirmSkip,
    as_todo: target === 'todo', as_task: target === 'task',
  })
}

export function relabel(message: Detail) {
  return write<Change>('/api/messages/' + message.id + '/classify', {
    version: message.version, material: !message.material,
  })
}

export function linkMessage(item: ItemReceipt, id: string, confirm = false) {
  return write<ItemReceipt>('/api/items/' + item.id + '/messages', {
    version: item.version, message_id: id, confirm_merge: confirm,
  })
}

export function unlinkMessage(item: Item, id: string) {
  return request<ItemReceipt>('/api/items/' + item.id + '/messages/' + id + '?version=' + item.version, { method: 'DELETE' })
}

export const kinds = { todo: '待办', task: '任务' } as const
export type ItemKind = keyof typeof kinds
export const statuses = {
  pending: '待处理', in_progress: '进行中', review: '待验收', rejected: '需重做', done: '已完成', skipped: '已跳过',
  cancelled: '已取消',
} as const
export type ItemStatus = keyof typeof statuses
export type ItemFilter = 'all' | 'pending' | 'in_progress' | 'waiting' | 'review' | 'rejected' | 'done'
export type ItemAction = 'promote' | 'start' | 'complete' | 'skip' | 'cancel' | 'reopen'
export const priorities = { high: '高', medium: '中', low: '低' } as const
export type Priority = keyof typeof priorities
export type DueFilter = 'overdue' | 'today' | 'week' | 'none'
export type ItemSort = 'created' | 'updated' | 'due' | 'priority'

export interface ItemFields {
  title: string
  note: string | null
  sensitive: boolean
  due_at: string | null
  priority: Priority
}

export interface ItemSummary extends Omit<ItemFields, 'note'> {
  id: string
  version: number
  kind: ItemKind
  waiting_who: string | null
  status: ItemStatus
  source: string | null
  project_name: string | null
  created_at: string
  updated_at: string
}

export interface Clue {
  kind: 'sender' | 'domain'
  label: string
}

export interface ItemProject {
  registered: boolean
  current: { id: string; name: string; path: string; available: boolean; git: boolean; default_branch: string | null; version: number } | null
  origin: 'auto' | 'user' | 'conflict' | null
  basis: string | null
  candidates: { id: string; name: string; basis: string }[]
  remember: Clue[]
}

export interface ProjectFields {
  name: string
  aliases: string[]
  default_branch: string | null
  setup_command: string | null
  test_command: string | null
  enabled: boolean
}

export interface Project extends ProjectFields {
  id: string
  path: string
  version: number
  available: boolean
  git: boolean
  remotes: { remote: string; is_default: boolean }[]
  bindings: (Clue & { id: string; source: string })[]
}

export interface Repository {
  path: string
  name: string
  remotes: string[]
  added: boolean
}

export interface Artifact {
  id: string
  author: 'agent' | 'user'
  kind: 'text' | 'file' | 'summary'
  version: number
  name: string
  body: string | null
  path?: string | null
  sha256?: string
  context_version: number
  run_id?: string | null
}

export interface Budget {
  max_steps: number | null
  max_minutes: number | null
  max_output_chars: number | null
  max_tokens: number | null
  max_file_bytes?: number | null
}

// 空值表示该项不限。
export const FREE_BUDGET: Budget = {
  max_steps: null, max_minutes: null, max_output_chars: null, max_tokens: null,
}

export const budgetFields = [
  { key: 'max_steps', label: '执行步数', unit: '步' },
  { key: 'max_minutes', label: '运行时长', unit: '分钟' },
  { key: 'max_tokens', label: '模型用量', unit: 'Token' },
  { key: 'max_output_chars', label: '文本输出', unit: '字' },
  { key: 'max_file_bytes', label: '文件总量', unit: '字节' },
] as const

export function validBudget(budget: Budget) {
  return budgetFields.every(({ key }) => {
    const value = budget[key]
    return value == null || (Number.isSafeInteger(value) && value > 0)
  })
}

export function budgetSummary(budget: Budget) {
  return budgetFields.filter(({ key }) => budget[key] != null)
    .map(({ key, unit }) => budget[key]!.toLocaleString() + ' ' + unit).join(' · ') || '不限'
}

export type Criterion = { id: string; text: string } & (
  { type: 'manual' } |
  { type: 'auto'; target: string; check: 'max_chars' | 'contains' | 'not_contains'; value: string | number } |
  { type: 'auto'; target: string; check: 'file_nonempty' }
)

export const agentLabels = { codex: 'Codex', workbuddy: 'WorkBuddy', claude: 'Claude Code', opencode: 'OpenCode' } as const
export type AgentName = keyof typeof agentLabels
export const agentNames = Object.keys(agentLabels) as AgentName[]
export type ExecutionMode = 'model' | `agent.${AgentName}`

export function assignedAgent(mode?: ExecutionMode) {
  return agentNames.find((name) => mode === 'agent.' + name)
}

export interface Contract {
  goal: string
  inputs: ({ kind: 'message'; id: string } | { kind: 'file'; path: string } | { kind: 'attachment'; id: string } |
    { kind: 'upload'; filename: string; sha256: string } | { kind: 'project'; id: string; version: number })[]
  deliverables: { kind: 'text' | 'file'; name: string }[]
  acceptance: Criterion[]
  permissions: [ExecutionMode]
  constraints: Budget
}

export interface AgentInfo {
  name: AgentName
  path: string | null
  source: 'saved' | 'detected' | null
  enabled: boolean
  acknowledged_at: string | null
  acknowledged: boolean
  version: number
}

export interface AgentProbe {
  version: string | null
  available: boolean
  failure: Failure | null
}

export type Destination = Pick<ModelEndpoint, 'id' | 'version' | 'model' | 'base_url' | 'external'>
export interface CodeChange {
  project_id: string
  project_name: string
  base: string
  branch: string
  commit?: string
}

export interface PatchFile {
  path: string
  status: 'A' | 'D' | 'M'
  binary: boolean
  diff: string
}

export interface Run {
  code_change?: CodeChange
  last_event_seq: number
  panel_warning_seq: number | null
  id: string
  agent: AgentName | null
  state: 'queued' | 'running' | 'waiting_human' | 'failed' | 'interrupted' | 'cancelled' | 'succeeded'
  attempt: number
  context_version: number
  brief_version: number
  started_at: string | null
  endpoint: Destination | null
  budget: Budget
  usage: {
    steps: number; seconds: number; output_chars: number; file_bytes?: number; tokens: number; estimated: boolean
    session_id?: string; checkpoint?: { seq: number; questions: string[] }
  }
  summary: string | null
  checks: { id: string; passed: boolean; reason: string }[]
  open_questions: string[]
  failure: Failure | null
}

export interface RunEvent {
  seq: number
  type: 'model' | 'artifact' | 'tool_call' | 'tool_result' | 'note' | 'checkpoint' | 'denied'
  payload: {
    seconds?: number; tokens?: number; error_code?: string | null; failed?: boolean
    command?: string; exit_code?: number | null; output_summary?: string
    message?: string; summary?: string; path?: string; kind?: string | null; chars?: number
    open_questions?: string[]; checks?: { id: string; passed: boolean; reason: string }[]
    self_check?: string[]; waiting_on?: string | null; sha256?: string
  }
  ref?: string | null
  detail?: {
    item?: { command?: string }
    request?: unknown; response?: unknown; error_code?: string
    command?: string; exit_code?: number | null; output?: string; text?: string
    type?: string; id?: string; tool?: string; status?: string
    changes?: { path: string; kind?: string; status?: string }[]
  }
}

export interface Item extends Omit<ItemSummary, 'project_name'> {
  project: ItemProject
  issue?: { key: string; title: string; closed: boolean; message_id: string }
  acceptance_suggestions: string[]
  context_version: number
  waiting_who_id: string | null
  waiting_what: string | null
  waiting_since: string | null
  woke_message_id: string | null
  note: string | null
  brief: (Contract & { version: number }) | null
  delegate_endpoint: Destination | null
  enabled_agents: AgentName[]
  default_budget: Budget
  active_run: Run | null
  latest_run: Run | null
  messages: (Origin & Conversation & { id: string; content: string; html: string | null; attachments: Attachment[]
    sensitive: boolean; bulk: boolean; sender_id: string | null; role: 'primary' | 'related'; material: boolean; new_material: boolean
    direction: 'in' | 'out' | 'system'; suggested_term: string })[]
  artifacts: Artifact[]
  verdicts: { artifact_id: string; artifact_ids: string[]; action: string; reason: string | null; run_id: string | null }[]
  final: Artifact | null
  finals: Artifact[]
}

export interface ReviewCard {
  has_source: boolean
  id: string
  title: string
  context_version: number
  brief: NonNullable<Item['brief']>
  run: Run
  stale: ('brief_changed' | 'context_changed')[]
  changed_messages: ({ removed: number } | {
    sender: string | null; chat_name: string | null; content: string; html: string | null; attachments: Attachment[]
    msg_time: string; material: boolean
  })[]
  artifacts: Artifact[]
}

interface Decision extends Partial<Learning> {
  artifacts?: { artifact_id: string; version: number; sha256: string; body?: string }[]
  branch?: string
  action: 'accept' | 'reject' | 'accept_with_edits'
  artifact_id: string
  run_id: string
  closed: boolean
  checklist: string[]
  body?: string
  reason?: string
  acknowledged_context?: number
}

export interface Proposal {
  id: string
  params: { reason?: string }
  pins: { context_version: number; brief_version: number | null }
  preview: {
    action: Decision['action'] | 'manual'; name: string; version: number; message_count: number; closed: boolean
    artifacts?: { name: string; version: number; edited: boolean }[]
    branch?: string
    project_name?: string
    base?: string
  }
}

type ItemReceipt = Pick<ItemSummary, 'id' | 'version'>

export interface ItemListOptions {
  priority?: Priority | 'all'
  due?: DueFilter | 'all'
  sort?: ItemSort
  project?: string
}

export function listItems(kind: ItemKind | null, filter: ItemFilter | 'history' | 'open', cursor: string | null,
                          limit?: number, options: ItemListOptions = {}) {
  const query = new URLSearchParams()
  if (kind) query.set('kind', kind)
  if (filter === 'waiting') query.set('waiting', 'true')
  else if (filter !== 'all') query.set('status', filter)
  if (options.priority && options.priority !== 'all') query.set('priority', options.priority)
  if (options.due && options.due !== 'all') query.set('due', options.due)
  if (options.project && options.project !== 'all') query.set('project', options.project)
  if (options.sort && options.sort !== 'created') query.set('sort', options.sort)
  if (cursor) query.set('cursor', cursor)
  if (limit !== undefined) query.set('limit', String(limit))
  return request<Page<ItemSummary>>('/api/items?' + query)
}

export async function unfinishedCount(kind: ItemKind) {
  const [all, history] = await Promise.all([listItems(kind, 'all', null, 1), listItems(kind, 'history', null, 1)])
  return all.total - history.total
}

export function getItem(id: string) {
  return request<Item>('/api/items/' + encodeURIComponent(id))
}

export function createItem(id: string, kind: Item['kind'], fields: ItemFields) {
  return write<ItemReceipt>('/api/items', { id, kind, ...fields })
}

export function editItem(item: Item, fields: Partial<ItemFields>) {
  return write<ItemReceipt>('/api/items/' + item.id + '/actions', { action: 'edit', version: item.version, ...fields })
}

export function actOnItem(item: Pick<Item, 'id' | 'version'>, action: ItemAction, choice?: Learning) {
  return write<ItemReceipt & { learning?: Change['learning'] }>('/api/items/' + item.id + '/actions', {
    version: item.version, action, ...choice,
  })
}

export function setWaiting(item: Item, action: 'wait' | 'stop_waiting', fields?: {
  waiting_who: string; waiting_who_id: string | null; waiting_what: string
}) {
  return write<ItemReceipt>('/api/items/' + item.id + '/actions', { version: item.version, action, ...fields })
}

export function setProject(item: Item, projectId: string | null, remember?: Clue['kind']) {
  return write<ItemReceipt>('/api/items/' + item.id + '/actions', {
    version: item.version, action: 'set_project', project_id: projectId, ...(remember ? { remember } : {}),
  })
}

export function listProjects() {
  return request<{ projects: Project[] }>('/api/settings/projects')
}

export function scanProjects(path: string) {
  return write<{ repositories: Repository[]; omitted: number }>('/api/settings/projects/scan', { path })
}

export function addProject(path: string) {
  return write<Project>('/api/settings/projects', { path })
}

export function saveProject(project: Project, changes: Partial<ProjectFields> & { primary?: boolean }) {
  const { version, name, aliases, default_branch, setup_command, test_command, enabled } = project
  return write<Project>('/api/settings/projects/' + project.id,
    { version, name, aliases, default_branch, setup_command, test_command, enabled, ...changes }, 'PUT')
}

export function removeProject(id: string) {
  return request<{ id: string }>('/api/settings/projects/' + id, { method: 'DELETE' })
}

export function removeBinding(id: string) {
  return request<{ id: string }>('/api/settings/projects/bindings/' + id, { method: 'DELETE' })
}

export function saveArtifact(item: Item, name: string, body: string) {
  return write<{ artifact_id: string; version: number; learning: Change['learning'] }>(
    '/api/items/' + item.id + '/artifacts', { version: item.version, name, body },
  )
}

export type UploadedInput = Extract<Contract['inputs'][number], { kind: 'upload' }>

export function uploadInput(itemId: string, file: File) {
  return request<UploadedInput>('/api/items/' + itemId + '/inputs?filename=' + encodeURIComponent(file.name), {
    method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file,
  }, 60000)
}

export function saveBrief(item: Item, brief: Contract) {
  return write<ItemReceipt & { brief_version: number }>('/api/items/' + item.id + '/brief',
    { ...brief, version: item.version }, 'PUT')
}

export function startRun(itemId: string, version: number, briefVersion: number) {
  return write<{ run_id: string; version: number }>('/api/items/' + itemId + '/runs',
    { version, brief_version: briefVersion })
}

export function getPatch(id: string) {
  return request<{ files: PatchFile[] }>('/api/runs/' + id + '/patch')
}

export function getRun(id: string) {
  return request<Run>('/api/runs/' + id)
}

export function cancelRun(id: string) {
  return request<Run>('/api/runs/' + id + '/cancel', { method: 'POST' })
}

export function resumeRun(id: string) {
  return request<Run>('/api/runs/' + id + '/resume', { method: 'POST' })
}

export function answerCheckpoint(id: string, seq: number, answer: string) {
  return write<Run & { answer: string; recorded: boolean; seq: number }>(
    '/api/runs/' + id + '/checkpoints/' + seq, { answer })
}

export async function getRunFile(id: string, path: string) {
  const encoded = path.split('/').map(encodeURIComponent).join('/')
  const headers = new Headers()
  if (panelToken) headers.set('X-Chengtai-Token', panelToken)
  let response: Response
  try {
    response = await fetch('/api/runs/' + id + '/files/' + encoded,
      { cache: 'no-store', signal: AbortSignal.timeout(12000), headers })
  } catch {
    throw new Error('连接超时或服务已断开，请检查本地服务后重试。')
  }
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    if (data === null || typeof data.message !== 'string') {
      throw new Error('本地服务未返回有效响应，请稍后重试。')
    }
    if (data.code === 'bad_token') window.dispatchEvent(new CustomEvent(BAD_TOKEN_EVENT))
    throw new ApiError(data)
  }
  return await response.blob()
}

export function listEvents(id: string, after: number, limit = 100) {
  return request<Page<RunEvent>>('/api/runs/' + id + '/events?after_seq=' + after + '&limit=' + limit)
}

export function getEvent(id: string, seq: number) {
  return request<RunEvent>('/api/runs/' + id + '/events/' + seq)
}

export function getReview(cursor: number, limit = 1) {
  return request<Page<ReviewCard>>('/api/review?cursor=' + cursor + '&limit=' + limit)
}

export function propose(item: Item, artifact: Artifact, closed: boolean) {
  return proposeDecision(item.id, { action: 'manual', artifact_id: artifact.id, closed })
}

export function proposeDecision(id: string, params: Decision | { action: 'manual'; artifact_id: string; closed: boolean }) {
  return write<Proposal>('/api/operations', {
    kind: 'verdict.decide', target_kind: 'item', target_id: id, params,
  })
}

type OperationResult = { status: 'done' | 'proposed' | 'cancelled' } | { status: 'error'; receipt: Failure }

export function getOperation(id: string) {
  return request<OperationResult>('/api/operations/' + id)
}

export function submitOperation(id: string, action: 'confirm' | 'cancel') {
  return request<OperationResult>('/api/operations/' + id + '/' + action, { method: 'POST' })
}

export function getNotifications() {
  return request<{ items: { id: string; kind: 'review' | 'checkpoint' | 'source'; item_id?: string; sensitive: boolean }[] }>(
    '/api/notifications',
  )
}

export function getSettings() {
  return request<Settings>('/api/settings')
}

export function listAgents() {
  return request<AgentInfo[]>('/api/settings/agents')
}

export function saveAgent(name: AgentName, data: { path?: string; enabled: boolean; acknowledge_risk: boolean; version: number }) {
  return write<AgentInfo>('/api/settings/agents/' + name, data, 'PUT')
}

export function testAgent(name: AgentName) {
  return request<AgentProbe>('/api/settings/agents/' + name + '/test', { method: 'POST' }, 75000)
}

export function saveSettings(settings: Partial<Settings> & Pick<Settings, 'version'>) {
  return write<Settings>('/api/settings', settings, 'PUT')
}

export interface Conversation {
  source: string
  account_id: string
  chat_id: string
}

export interface DigestEntry extends Conversation {
  thread: string
  chat_name: string | null
  sender: string | null
  msg_time: string
  count: number
  category: Category | null
  needs_you?: boolean
  headline?: string
  ask?: string
  due_text?: string
  quote?: string
  message_ids?: string[]
  suggestion_id?: string
  anchor_message_id?: string
}

type SummaryState = 'queued' | 'running' | 'done' | 'failed'
type SummaryEndpoint = Destination & {name: string}
export interface DailyDigest {
  mode: 'list' | 'digest'
  day: string
  first_use: boolean
  entries: DigestEntry[]
  counts: Record<'threads' | 'sensitive' | 'bulk' | 'other' | 'aside' | 'omitted' | 'discarded', number>
  task: {id: string, state: SummaryState, failure: Failure | null} | null
  endpoint: SummaryEndpoint | null
  finished_at: string | null
}

export interface ThreadData {
  body: string | null
  state: SummaryState | null
  stale: boolean
  count: number
  configured: boolean
  failure: Failure | null
  endpoint: SummaryEndpoint | null
  created_at: string | null
  discarded: number
  open_points: {text: string, quote: string}[]
}

export function readDigest() {
  return request<DailyDigest>('/api/digest')
}

export function refreshDigest() {
  return write<{id: string}>('/api/digest', {})
}

export interface TodayReview {
  item_id: string
  title: string
  artifact_version: number
  stale: ('brief_changed' | 'context_changed')[]
}

export interface TodayCheckpoint {
  item_id: string
  item_kind: ItemKind
  run_id: string
  title: string
  question: string
  questions: string[]
  sensitive: boolean
}

export interface TodayPending {
  message_id: string
  source: string
  sensitive: boolean
  summary: string
  sender?: string | null
  chat_name?: string | null
  msg_time?: string | null
}

export interface TodayDue {
  item_id: string
  item_kind: ItemKind
  source: string | null
  sensitive: boolean
  title: string
  status: ItemStatus | null
  due_at: string | null
  priority: Priority | null
  waiting_who: string | null
  version: number
}

export interface TodayWoke extends TodayDue {
  woke_message_id: string | null
  woke_time: string | null
  woke_sender: string | null
}

export interface TodayRunning {
  item_id: string
  item_kind: ItemKind
  title: string
  state: 'queued' | 'running'
  started_at: string | null
  sensitive: boolean
}

export interface ProjectSummary {
  projects: { id: string; name: string; open: number; review: number; overdue: number }[]
  unassigned: number
}

export function getProjectSummary() {
  return request<ProjectSummary>('/api/projects/summary')
}

export interface TodayData {
  day: string
  tz: number
  review: TodayReview[]
  checkpoints: TodayCheckpoint[]
  pending: TodayPending[]
  due: TodayDue[]
  woke: TodayWoke[]
  running: TodayRunning[]
  upcoming: TodayDue[]
  counts: { decide: number; review: number; checkpoint: number; pending: number; due: number; woke: number }
}

export function getToday(tz: number) {
  return request<TodayData>('/api/today?tz=' + tz)
}

export type SearchResult =
  | {
      type: 'message'
      id: string
      source: string
      sensitive: boolean
      summary: string
      sender?: string | null
      chat_name?: string | null
      msg_time?: string
      category?: Category | null
      item_status?: ItemStatus | null
      read?: boolean
    }
  | {
      type: 'item'
      id: string
      item_kind: ItemKind
      source: string | null
      sensitive: boolean
      title: string
      status?: ItemStatus
      due_at?: string | null
      priority?: Priority
      waiting_who?: string | null
    }

export function searchContent(query: string, cursor: string | null = null) {
  return write<Page<SearchResult>>('/api/search', cursor ? { query, cursor } : { query })
}

export interface StorageSummary {
  database_bytes: number
  attachment_bytes: number
  run_bytes: number
  archivable_bytes: number
  archivable_runs: number
}

export interface ArchiveReceipt {
  target: string
  runs: number
  files: number
  bytes: number
}

export function getStorage() {
  return request<StorageSummary>('/api/storage', {}, 60000)
}

export function createArchive(target: string) {
  return request<ArchiveReceipt>('/api/storage/archive', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ target }),
  }, 300000)
}

export interface BackupReceipt {
  target: string
  database: string
  preferences: boolean
  runs: boolean
  attachments: boolean
  created_at: string
}

export function createBackup(target: string) {
  return write<BackupReceipt>('/api/backup', { target })
}

export function acceptSuggestion(id: string, kind: ItemKind, title: string, due_at: string | null) {
  return write<{item_id: string}>('/api/suggestions/' + id + '/accept', { kind, title, due_at })
}

export function dismissSuggestion(id: string, choice: Learning) {
  return write<{status: string, learning: string}>('/api/suggestions/' + id + '/dismiss', choice)
}

export function threadSummary({source, account_id, chat_id}: Conversation, generate: boolean) {
  const data = {source, account_id, chat_id}
  return generate ? write<ThreadData>('/api/threads/summary', data)
    : request<ThreadData>('/api/threads/summary?' + new URLSearchParams(data))
}

export async function originals(thread: Conversation) {
  type Original = Summary & {content: string; html: string | null; attachments: Attachment[]}
  const rows: Original[] = []
  let after: string | null = null
  do {
    const query = new URLSearchParams({source:thread.source, account_id:thread.account_id,
      chat_id:thread.chat_id, digest_filter:'originals', limit:'100'})
    if (after) query.set('cursor', after)
    const page: Page<Original> = await request<Page<Original>>('/api/messages?' + query)
    rows.push(...page.items)
    after = page.next_cursor
  } while (after)
  return rows
}


export interface SourceField {
  name: string
  type: 'integer' | 'text' | 'select'
  multiline?: boolean
  options?: { value: string; label: string }[]
  label: string
  placeholder?: string
  initial?: string | number
  min?: number
  max?: number
  advanced?: boolean
  required: boolean
}

export interface ServerAlternative {
  protocol: string
  label: string
  example: string
  reason: string
}

export interface Plugin {
  id: string
  name: string
  fields: SourceField[]
  category?: string
  icon?: 'inbox' | 'project' | 'link'
  repo_host?: string
  default_source?: boolean
  configured?: boolean
  builtin?: boolean
  account_field?: string
  server?: {
    protocol: string
    security: string
    host_field: string
    port_field: string
    hint: string
    alternatives: ServerAlternative[]
  }
  description: string
  triage: 'each' | 'batch'
  requires_secret: boolean
  generated_secret?: boolean
  secret_label?: string
  notice?: string
  add_label?: string
  bulk_label?: string
  bulk_unit?: string
}

export type SourceConfig = Record<string, string | number>
export interface Source {
  id: string
  version: number
  plugin: string
  account_id: string
  config: SourceConfig
  enabled: boolean
  has_secret: boolean
  secret?: string
  state: 'running' | 'stopped' | 'error'
  last_ok_at: string | null
  failure: Failure | null
}

const sourceUrl = '/api/settings/sources'
export function getSources() {
  return request<{plugins: Plugin[], sources: Source[]}>(sourceUrl)
}

export function saveSource(data: {plugin: string, account_id: string, config: SourceConfig, secret?: string}) {
  return write<Source>(sourceUrl, data)
}

export function editSource(row: Source, changes: {enabled?: boolean, secret?: string, config?: SourceConfig}) {
  return write<Source>(sourceUrl + '/' + row.id, {version: row.version, ...changes}, 'PUT')
}

export function probeSource(data: {id: string} | {plugin: string, config: SourceConfig, secret?: string}) {
  return request<{ok: true}>(sourceUrl + '/test', { method: 'POST', headers: {'Content-Type':'application/json'},
    body: JSON.stringify(data), signal: AbortSignal.timeout(90000) })
}

const modelUrl = '/api/settings/models'

export async function listEndpoints() {
  const endpoints: ModelEndpoint[] = []
  let url = modelUrl
  while (true) {
    const page = await request<Page<ModelEndpoint>>(url)
    endpoints.push(...page.items)
    if (page.next_cursor === null) return endpoints
    url = modelUrl + '?cursor=' + encodeURIComponent(page.next_cursor)
  }
}

export function saveEndpoint(endpoint: ModelEndpoint | null,
                             fields: EndpointFields & { api_key?: string; acknowledge_external: boolean }) {
  if (endpoint === null) return write<ModelEndpoint>(modelUrl, fields)
  return write<ModelEndpoint>(modelUrl + '/' + endpoint.id, { ...fields, version: endpoint.version }, 'PUT')
}

export function testEndpoint(id: string) {
  return request<ModelEndpoint & { ok: boolean }>(modelUrl + '/' + id + '/test', { method: 'POST' })
}

export function deleteEndpoint(endpoint: ModelEndpoint) {
  return request<{ id: string }>(modelUrl + '/' + endpoint.id + '?version=' + endpoint.version, { method: 'DELETE' })
}

export function getPreferences() {
  return request<Preferences>('/api/settings/learned')
}

export function resolveHypothesis(key: string, action: 'promote' | 'discard', revision: string) {
  return write<Preferences>('/api/settings/learned/hypotheses', { key, action, revision })
}

export function savePreferences(content: string, revision: string) {
  return write<Preferences>('/api/settings/learned', { content, revision }, 'PUT')
}

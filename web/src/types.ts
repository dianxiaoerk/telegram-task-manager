export type Mode = 'demo' | 'live'
export type TaskKind = 'sign' | 'monitor' | 'reply'
export type ActivityKind = 'red_packet' | 'giveaway'
export type RunStatus =
  'queued' | 'running' | 'submitted' | 'succeeded' | 'failed' | 'cancelled' | 'unknown'
export interface Session {
  authenticated: boolean
  csrf_token?: string
  user?: { username: string }
  mode: Mode
  version: string
}
export interface Account {
  id: string
  name: string
  username: string
  enabled: boolean
  status: 'online' | 'offline' | 'connecting' | 'error'
  revision: number
  created_at: string
  updated_at: string
  mode: Mode
}
export interface PacketRule {
  mode: 'quiz' | 'mini_app' | 'auto'
  private_only?: boolean
  ai?: 'off' | 'text' | 'vision'
  bot: string
  timeout: number
  questions: number
  join_text: string
}
export type Step =
  | { type: 'send'; text: string; at?: string; jitter_seconds?: number }
  | { type: 'send'; choices: string[]; at?: string; jitter_seconds?: number }
  | { type: 'wait'; seconds: number; max_seconds?: number }
  | {
      type: 'click'
      text: string
      activity?: ActivityKind
      packet?: PacketRule
      delay_seconds?: number
      delay_max_seconds?: number
    }
export interface TaskDraft {
  name: string
  kind: TaskKind
  account_id: string
  target: string
  enabled: boolean
  schedule: { time: string; timezone: string } | null
  steps: Step[]
  match: {
    button_mode?: 'exact' | 'contains'
    include: string[]
    exclude: string[]
    buttons: string[]
    sender: string | null
  }
  reply: { text: string; daily_limit: number; retract_after: number | null }
}
export interface Task extends TaskDraft {
  id: string
  revision: number
  created_at: string
  updated_at: string
  last_run?: Run | null
  next_run_at?: string | null
}
export interface RunWave {
  index: number
  total: number
  time: string
}
export interface Run {
  id: string
  task_id: string
  task_name: string
  current_task_name?: string
  account_id: string
  account_name: string
  target: string
  kind: TaskKind
  trigger: 'manual' | 'schedule' | 'event'
  activity?: ActivityKind
  wave?: RunWave
  status: RunStatus
  reason: string
  created_at: string
  started_at: string | null
  finished_at: string | null
  task_revision: number
}
export interface Action {
  id: string
  run_id: string
  step_index: number
  type: string
  status: string
  created_at: string
  finished_at: string | null
  message_id?: number | null
  reason: string
}
export interface Retraction {
  status: 'pending' | 'deleting' | 'failed' | 'done' | 'unknown'
  due_at: string
  finished_at: string | null
  reason: string
  message_id: number
}
export interface AppPrompt {
  opening?: boolean
  run_id: string
  task_name: string
  request_id: string
  bot: string
  username: string
  origin: string
  telegram: boolean
  expires_at: string
}
export interface RunDetail {
  run: Run
  actions: Action[]
  retractions: Retraction[]
  mini_app?: AppPrompt
  source_url?: string
}
export interface PreviewWave {
  index: number
  time: string
  jitter_seconds: number
  message_count: number
  summary: string
  reserved_today: boolean
}
export interface RunPreview {
  token: string
  expires_at: string
  task: Task
  warnings: string[]
  waves?: PreviewWave[]
  default_wave_index?: number
}
export interface MatchResult {
  matched: boolean
  reasons: string[]
  selected_button?: string | null
}
export interface QrChallenge {
  id: string
  status: 'waiting' | 'password' | 'connected' | 'expired' | 'cancelled' | 'error'
  url?: string
  expires_at: string
  account_id?: string
  message?: string
}
export interface Settings {
  ai?: { configured: boolean; host: string; model: string; vision: boolean; timeout: number }
  mode: Mode
  timezone: string
  telegram_configured: boolean
  capabilities: {
    qr_login: boolean
    live_execution: boolean
    ai: boolean
    bot_management: boolean
    backup: boolean
  }
  storage: { engine: 'sqlite'; schema_version: number }
}
export interface Overview {
  stats: {
    total_tasks: number
    enabled_tasks: number
    online_accounts: number
    today_runs: number
    success_runs: number
    attention_runs: number
  }
  recent_runs: Run[]
  upcoming: Task[]
  mode: Mode
}
export interface Items<T> {
  items: T[]
  next_cursor?: string | null
}

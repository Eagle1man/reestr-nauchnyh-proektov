/**
 * Клиент API реестра научных проектов.
 *
 * Токен передаётся в заголовке Authorization, а не в cookie: bearer-токен не
 * подвержен подделке межсайтовых запросов (SEC-04), поэтому отдельный
 * CSRF-токен не требуется. Решение зафиксировано в документации.
 */

import { captureApiFailure } from './errors';
import { requestWithDeadline, safeJson } from './net/request';

// `import.meta.env` в сборке подставляет Vite; в Node (тесты) его нет,
// поэтому обращение через `?.` — иначе модуль падал бы при импорте.
const BASE = ((import.meta as unknown as {
  env?: Record<string, string | undefined>;
}).env?.VITE_API_BASE) ?? '';


const TOKEN_KEY = 'rnp.token';

export class ApiError extends Error {
  status: number;
  problems: { field?: string; reason: string }[];
  detail: unknown;

  constructor(status: number, detail: unknown) {
    super(formatDetail(detail) || `Ошибка ${status}`);
    this.status = status;
    this.detail = detail;
    if (detail && typeof detail === 'object' && 'problems' in detail) {
      this.problems = (detail as { problems: { field?: string; reason: string }[] }).problems;
    } else if (detail && typeof detail === 'object' && 'reasons' in detail) {
      this.problems = (detail as { reasons: string[] }).reasons.map((r) => ({ reason: r }));
    } else if (detail && typeof detail === 'object' &&
               Array.isArray((detail as { detail?: unknown }).detail)) {
      this.problems = ((detail as {
        detail: { loc?: unknown[]; msg?: string }[];
      }).detail).map((item) => ({
        field: Array.isArray(item.loc)
          ? item.loc.filter((part) => part !== 'body').join('.')
          : undefined,
        reason: translateValidationMessage(item.msg ?? 'неверное значение'),
      }));
    } else {
      this.problems = [];
    }
  }
}

function translateValidationMessage(message: string): string {
  const patterns: [RegExp, (m: RegExpMatchArray) => string][] = [
    [/^Field required$/i, () => 'обязательное поле'],
    [/^String should have at least (\d+) characters?$/i,
      (m) => `не короче ${m[1]} символов`],
    [/^String should have at most (\d+) characters?$/i,
      (m) => `не длиннее ${m[1]} символов`],
    [/^Input should be a valid boolean$/i, () => 'должно быть «да» или «нет»'],
    [/^Input should be a valid integer$/i, () => 'должно быть целым числом'],
    [/^Input should be a valid string$/i, () => 'должно быть текстом'],
    [/^String should match pattern/i, () => 'недопустимое значение'],
  ];
  for (const [pattern, format] of patterns) {
    const match = message.match(pattern);
    if (match) return format(match);
  }
  return message;
}

function formatDetail(detail: unknown): string {
  if (typeof detail === 'string') return detail;
  if (!detail || typeof detail !== 'object') return '';
  const root = detail as Record<string, unknown>;

  // FastAPI: {"detail": [{"loc": ["body", "title"], "msg": "..."}]}
  if (Array.isArray(root.detail)) {
    const messages = root.detail.map((item) => {
      if (!item || typeof item !== 'object') return String(item);
      const entry = item as { loc?: unknown[]; msg?: string };
      const field = Array.isArray(entry.loc)
        ? entry.loc.filter((part) => part !== 'body').join('.')
        : '';
      const message = translateValidationMessage(entry.msg ?? 'неверное значение');
      return field ? `${field}: ${message}` : message;
    });
    if (messages.length) return messages.join('; ');
  }

  // Наш обработчик: {"error": "...", "problems": [{field, reason}]}
  // или вложенный {"detail": {"error": "...", "problems": ["A-37: ..."]}}.
  const nested = root.detail && typeof root.detail === 'object'
    ? root.detail as Record<string, unknown>
    : root;
  if (Array.isArray(nested.problems)) {
    const messages = nested.problems.map((item) => {
      if (typeof item === 'string') return item;
      if (!item || typeof item !== 'object') return String(item);
      const entry = item as { field?: string; reason?: string; message?: string };
      const text = translateValidationMessage(
        entry.reason ?? entry.message ?? 'неверное значение',
      );
      return entry.field ? `${entry.field}: ${text}` : text;
    }).filter(Boolean);
    if (messages.length) return messages.join('; ');
  }
  if (typeof nested.error === 'string') {
    if (Array.isArray(nested.reasons) && nested.reasons.length) {
      return `${nested.error}: ${nested.reasons.join('; ')}`;
    }
    return nested.error;
  }
  if (typeof root.detail === 'string') return root.detail;
  if (typeof root.message === 'string') return root.message;
  if (Array.isArray(nested.reasons)) return nested.reasons.join('; ');
  return '';
}

export function getToken(): string | null {
  return localStorage.getItem(TOKEN_KEY);
}

export function setToken(token: string | null): void {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  raw?: boolean;
  anonymous?: boolean;
  /**
   * Сколько ждать ответ. Без значения ожидание не ограничено — так оставлены
   * выгрузки и импорт, которые законно идут долго. Экраны чтения задают
   * предел, чтобы вместо вечной загрузки показать ошибку.
   */
  timeoutMs?: number;
  /** Отмена запроса при уходе со страницы или смене условий. */
  signal?: AbortSignal;
}

export async function api<T = unknown>(path: string, options: RequestOptions = {}): Promise<T> {
  const {
    method = 'GET', body, raw = false, anonymous = false, timeoutMs, signal,
  } = options;
  const headers: Record<string, string> = {};
  if (body !== undefined) headers['Content-Type'] = 'application/json; charset=utf-8';
  const token = getToken();
  if (token && !anonymous) headers.Authorization = `Bearer ${token}`;

  // Предел ожидания охватывает и чтение тела. Иначе таймаут снимался бы, как
  // только пришли заголовки, и ответ на 1.9 МБ мог читаться бесконечно —
  // «Загрузка публикаций…» висела бы, даже когда сервер уже ответил 200.
  const { response, payload } = await requestWithDeadline(
    `${BASE}${path}`,
    {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
    },
    { timeoutMs, signal, raw },
  );

  if (response.status === 401) {
    // Сессия истекла после 60 минут бездействия (п.11.1). Сбрасываем токен,
    // чтобы интерфейс вернул пользователя на форму входа, а не показывал
    // пустые экраны с ошибками на каждой странице.
    setToken(null);
    // Одного localStorage мало: состояние пользователя живёт в AuthProvider,
    // и без события страница оставалась открытой с истёкшей сессией.
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new Event('rnp:unauthorized'));
    }
  }

  if (raw) {
    if (!response.ok) {
      reportFailure(path, response.status, payload);
      throw new ApiError(response.status, payload);
    }
    return payload as T;
  }

  if (!response.ok) {
    reportFailure(path, response.status, payload);
    throw new ApiError(response.status, payload);
  }
  return payload as T;
}

/**
 * Кладёт неудачный запрос в отчёт разработчику.
 *
 * Отдельно выписаны 500 и 422: это единственные коды, по которым видно
 * САМ дефект (сервер назвал код обращения / перечислил проблемные поля).
 * 401 — обычное истечение сессии, 404 на необязательных разделах и 422 при
 * неверном вводе относятся к действиям человека, а не к поломке системы,
 * и в отчёте только засоряли бы разбор.
 */
function reportFailure(path: string, status: number, payload: unknown): void {
  if (status !== 500 && status !== 422) return;
  const body = payload as { reference?: string; error?: string; detail?: string } | null;
  const reference = body?.reference;
  const detail = body?.error ?? body?.detail ?? (typeof payload === 'string' ? payload : undefined);
  captureApiFailure(path, status, reference, detail);
}

/** Скачать файл с маршрутом API (выгрузка XLSX/CSV, шаблон формы). */
export async function download(path: string, fallbackName: string): Promise<void> {
  const token = getToken();
  const response = await fetch(`${BASE}${path}`, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!response.ok) throw new ApiError(response.status, await safeJson(response));

  const disposition = response.headers.get('Content-Disposition') ?? '';
  const match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(disposition);
  const name = match ? decodeURIComponent(match[1]) : fallbackName;

  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}

/** Загрузить файл на маршрут импорта (multipart). */
export async function upload<T = unknown>(
  path: string,
  form: FormData,
): Promise<T> {
  const token = getToken();
  const response = await fetch(`${BASE}${path}`, {
    method: 'POST',
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    body: form,
  });
  const data = await safeJson(response);
  if (!response.ok) throw new ApiError(response.status, data);
  return data as T;
}

export interface RegisterPayload {
  full_name: string;
  position: string;
  department: string;
  person_role: 'teacher' | 'researcher';
  academic_degree: 'none' | 'candidate' | 'doctor';
  academic_title: 'none' | 'docent' | 'professor';
  email: string;
  phone: string;
  login: string;
  password: string;
}

export const auth = {
  login: (login: string, password: string) =>
    api<{ token: string; user: User; password_min_length: number }>('/api/auth/login', {
      method: 'POST',
      body: { login, password },
      anonymous: true,
    }),
  register: (body: RegisterPayload) =>
    api<{ token: string; user: User; password_min_length: number; session_idle_minutes?: number }>(
      '/api/auth/register',
      { method: 'POST', body, anonymous: true },
    ),
  logout: () => api('/api/auth/logout', { method: 'POST' }),
  // Предел ожидания: иначе экран «Проверка учётной записи…» мог остаться
  // навсегда, если /api/auth/me не ответил.
  me: () => api<{ user: User; matrix: Matrix; person: Person | null }>('/api/auth/me', {
    timeoutMs: 15_000,
  }),

  changePassword: (current_password: string, new_password: string) =>
    api('/api/auth/password', {
      method: 'POST',
      body: { current_password, new_password },
    }),
};

// --- Типы ------------------------------------------------------------------

export interface User {
  id: string;
  login: string;
  email: string | null;
  full_name: string;
  is_active: boolean;
  must_reset: boolean;
  last_login_at: string | null;
  person_id: string | null;
  roles: string[];
}

export interface Matrix {
  global_roles: string[];
  is_portfolio: boolean;
  is_admin: boolean;
  can_import: boolean;
  can_export_archive: boolean;
  can_manage_users: boolean;
  can_publish: boolean;
}

export interface Person {
  id: string;
  full_name: string;
  work_place?: string | null;
  position?: string | null;
  department?: string | null;
  phone?: string | null;
  academic_degree?: string | null;
  academic_title?: string | null;
  service_contact?: string | null;
  category: 'staff' | 'student' | 'aspirant';
  projects?: { id: string; code: string; title: string; role: string }[];
  results?: { id: string; code: string; title: string }[];
}

export interface Program {
  id: string;
  code: string;
  title: string;
  short_title?: string | null;
  description?: string | null;
  criteria?: string | null;
  expected_results?: string | null;
  public_allowed: number;
  is_active: number;
  archived_at?: string | null;
  curators?: { id: string; full_name: string; appointed_at: string }[];
  projects_count?: number;
}

export interface TransitionAction {
  action: string;
  title: string;
  to_status: string;
  to_status_title: string;
  condition: string;
  reason_required: boolean;
  switches_to_full: boolean;
  allowed: boolean;
  blocked_reasons: string[];
}

export interface RiskInfo {
  level: 'green' | 'yellow' | 'red';
  title: string;
  reasons: string[];
  max_delay_working_days: number;
  overdue_milestones: {
    id: string;
    title: string;
    planned_date: string;
    delay_working_days: number;
    status: string;
  }[];
  required_response: { action: string; may_suspend: boolean; days: number | null };
}

export interface ProjectCard {
  id: string;
  code: string;
  title: string;
  short_title: string | null;
  public_annotation: string | null;
  program_id: string;
  route: 'simplified' | 'full';
  route_auto: 'simplified' | 'full';
  route_reason_comment: string | null;
  route_fixed_by: string | null;
  status: string;
  status_title: string;
  status_changed_at: string | null;
  risk_level: 'green' | 'yellow' | 'red';
  risk_title: string;
  risk_level_comment: string | null;
  planned_start: string | null;
  planned_end: string | null;
  leader_person_id: string | null;
  publish_mode: 'none' | 'project' | 'results' | 'all';
  publish_mode_title: string;
  public_allowed_at: string | null;
  problem: string | null;
  question: string | null;
  goal: string | null;
  tasks: string | null;
  research_object: string | null;
  research_subject: string | null;
  methods: string | null;
  methods_note: string | null;
  data_basis: string | null;
  planned_result_type: string | null;
  planned_result_note: string | null;
  result_criteria: string | null;
  novelty: string | null;
  applicability: string | null;
  limitations: string | null;
  personal_data: number;
  personal_data_note: string | null;
  human_subjects: number;
  human_subjects_note: string | null;
  legal_basis_status: string | null;
  legal_basis_link: string | null;
  confidentiality: string | null;
  ip_note: string | null;
  resource_request: string | null;
  theme_link: string | null;
  version: number;
  archived_at: string | null;
  created_at: string;
  updated_at: string;
  created_by_login: string | null;
  search_blob?: string;
  flags?: Record<string, number>;
  full_route_reasons: string[];
  full_route_reasons_detail: { code: string; title: string }[];
  program_code: string | null;
  program_title: string;
  counts: {
    team: number; milestones: number; risks: number; results: number;
    reviews: number; decisions: number; partners: number; materials: number;
  };
  risk: RiskInfo;
  validation: {
    missing_required: string[];
    missing_count: number;
    length_problems: string[];
    route: string;
    counts: Record<string, number>;
  };
  actions: TransitionAction[];
  can_edit: boolean;
  can_assign_review: boolean;
  can_decide: boolean;
  decision_level: 'curator' | 'prorector' | 'rector' | 'council' | 'secretary' | null;
  decision_authority_note: string | null;
  dates_fmt: { planned_start: string; planned_end: string };
}

export interface ProjectRow {
  id: string;
  code: string;
  title: string;
  short_title: string | null;
  status: string;
  status_title: string;
  route: 'simplified' | 'full';
  route_title: string;
  risk_level: 'green' | 'yellow' | 'red';
  risk_title: string;
  program_id: string;
  program_title: string | null;
  leader_person_id: string | null;
  leader_name: string | null;
  planned_start: string | null;
  planned_end: string | null;
  planned_start_fmt: string;
  planned_end_fmt: string;
  publish_mode: string;
  overdue_count: number;
  updated_at: string;
  archived_at: string | null;
}

export interface Milestone {
  id: string;
  project_id: string;
  title: string;
  planned_date: string;
  planned_date_fmt: string;
  actual_date: string | null;
  actual_date_fmt: string;
  responsible_person_id: string | null;
  responsible_name: string | null;
  planned_evidence: string | null;
  status: 'planned' | 'in_progress' | 'done' | 'overdue' | 'cancelled';
  confirmation: string | null;
  postpone_reason: string | null;
  is_overdue: boolean;
  delay_working_days: number;
  missing_on_done: string[];
  created_at: string;
  updated_at: string | null;
}

export interface Participation {
  id: string;
  project_id: string;
  person_id: string;
  full_name: string;
  work_place: string | null;
  position: string | null;
  category: string;
  role: 'leader' | 'member' | 'supervisor' | 'curator';
  task: string | null;
  started_at: string | null;
  finished_at: string | null;
  effort_share: number | null;
  contribution_confirmed: number;
  is_public: number;
}

export interface RiskRow {
  id: string;
  project_id: string;
  category: string;
  description: string;
  probability: 'low' | 'medium' | 'high';
  impact: 'low' | 'medium' | 'high';
  measures: string | null;
  owner_person_id: string | null;
  owner_name: string | null;
  review_date: string | null;
  status: 'open' | 'mitigated' | 'closed';
  level: 'green' | 'yellow' | 'red';
  level_comment: string | null;
  created_at: string;
}

export interface Review {
  id: string;
  project_id: string;
  object_type: 'project' | 'result';
  object_id: string | null;
  stage: 'preliminary' | 'final' | 'publication';
  expert_person_id: string | null;
  expert_name: string | null;
  expert_declared_no_conflict: number | null;
  conflict_note: string | null;
  recused_at: string | null;
  block_goal_fit: string | null;
  block_method_data: string | null;
  block_result_quality: string | null;
  block_risks_limits: string | null;
  recommendation: 'support' | 'support_with_conditions' | 'revise' | 'not_support' | null;
  recommendation_title: string | null;
  verdict_text: string | null;
  assigned_at: string;
  due_at: string | null;
  due_at_fmt: string;
  accepted_at: string | null;
  finalized_at: string | null;
  finalized: boolean;
  immutable: boolean;
  version_no: number;
  replaced_by_review_id: string | null;
  blocks_filled: { key: string; title: string; filled: boolean }[];
  project_code?: string;
  project_title?: string;
  overdue?: boolean;
  my_access?: 'expert' | 'authority';
}

export interface Decision {
  id: string;
  project_id: string | null;
  object_type: string;
  object_id: string | null;
  level: string;
  kind: string;
  wording: string;
  basis: string;
  conditions: string | null;
  responsible_person_id: string | null;
  responsible_name: string | null;
  due_at: string | null;
  executed_at: string | null;
  execution_note: string | null;
  decided_at: string;
  decided_by_login: string | null;
}

export interface ResultRecord {
  id: string;
  code: string;
  result_type: string;
  title: string;
  description: string;
  authors: string;
  authors_names: string[];
  readiness_stage: string;
  readiness_title: string;
  planned_date: string | null;
  actual_date: string | null;
  planned_date_fmt: string;
  actual_date_fmt: string;
  acceptance_criterion: string;
  confirmation: string | null;
  review_id: string | null;
  review_status: string | null;
  review_comment: string | null;
  publish_allowed: number;
  is_public: number;
  doi: string | null;
  edn: string | null;
  url: string | null;
  confirmed: boolean;
  projects: { id: string; code: string; title: string; status: string; publish_mode: string }[];
  publication: {
    kind: string | null;
    stage: string;
    stage_title: string;
    target_venue: string | null;
    planned_submit_at: string | null;
    submitted_at: string | null;
    accepted_at: string | null;
    published_at: string | null;
    biblio_volume: string | null;
    biblio_issue: string | null;
    biblio_pages: string | null;
  } | null;
}

export interface AuditEvent {
  id: string;
  happened_at: string;
  happened_at_fmt: string;
  user_id: string | null;
  user_login: string | null;
  group_name: string;
  object_type: string;
  object_id: string | null;
  action: string;
  old_value: string | null;
  new_value: string | null;
  basis: string | null;
  outcome: 'ok' | 'denied' | 'error';
}

export interface Dashboard {
  /** personal — только свои проекты; portfolio — весь портфель. */
  scope?: 'portfolio' | 'personal';
  totals: {
    projects: number;
    active: number;
    completed: number;
    closed: number;
    drafts: number;
    results: number;
    overdue_milestones: number;
  };
  by_status: { code: string; title: string; count: number }[];
  by_route: { code: string; title: string; count: number }[];
  by_risk: { code: string; title: string; count: number }[];
  risk_summary: {
    green: number;
    yellow: number;
    red: number;
    green_note: string;
    yellow_action: string;
    red_action: string;
  };
  questions_for_decision: {
    kind: string;
    severity: 'critical' | 'high' | 'normal';
    project_id: string;
    code: string;
    title: string;
    question: string;
    who: string;
  }[];
  deadlines: {
    overdue: DeadlineItem[];
    upcoming: DeadlineItem[];
  };
  generated_at: string;
}

export interface DeadlineItem {
  milestone_id: string;
  project_id: string;
  code: string;
  project_title: string;
  title: string;
  planned_date: string;
  planned_date_fmt: string;
  responsible: string | null;
  status: string;
  overdue: boolean;
  delay_working_days: number;
  suggested_new_date: string | null;
}

export interface RiskRow {
  id: string;
  project_id: string;
  category: string;
  description: string;
  probability: 'low' | 'medium' | 'high';
  impact: 'low' | 'medium' | 'high';
  measures: string | null;
  owner_person_id: string | null;
  owner_name: string | null;
  review_date: string | null;
  status: 'open' | 'mitigated' | 'closed';
  level: 'green' | 'yellow' | 'red';
  level_comment: string | null;
  created_at: string;
}

export interface PublicResult {
  code: string;
  type: string;
  title: string;
  description: string;
  stage: string;
  year: string | null;
  identifiers: Record<string, string>;
  projects?: { code: string; title: string }[];
}

export interface PublicProject {
  code: string;
  title: string;
  short_title: string | null;
  public_annotation: string | null;
  status: string;
  status_title: string;
  route: string;
  start_year: string | null;
  end_year: string | null;
  start_date: string;
  end_date: string;
  program: {
    code: string;
    title: string;
    short_title: string | null;
    description: string | null;
    expected_results: string | null;
  } | null;
  keywords: string[];
  published: boolean;
  team?: {
    full_name: string;
    role: string;
    role_title: string;
    position?: string;
    work_place?: string;
  }[];
  results?: {
    code: string;
    type: string;
    title: string;
    description: string;
    stage: string;
    year: string | null;
    identifiers: Record<string, string>;
  }[];
  materials?: { title: string; url: string }[];
}

export interface PublicationSourceHealth {
  id: string;
  title: string;
  auth_type: string;
  enabled: number;
  health: 'fresh' | 'stale' | 'never' | 'awaiting_file' | 'error' | 'degraded' | 'disabled' | 'not_configured' | 'paused';
  configuration: string;
  configuration_note: string | null;
  last_attempt_at: string | null;
  last_success_at: string | null;
  last_error_at: string | null;
  last_error: string | null;
  last_http_status: number | null;
  consecutive_errors: number;
  lag_seconds: number | null;
  ttl_remaining_seconds: number | null;
  open_conflicts: number;
}

export interface PublicationSourceRun {
  id: string;
  source_id: string;
  connector: string;
  trigger_type: string;
  status: 'running' | 'success' | 'error' | 'skipped' | 'paused';
  started_at: string;
  finished_at: string | null;
  request_count: number;
  snapshot_count: number;
  claim_count: number;
  diff_count: number;
  error: string | null;
  actor_login: string | null;
  details: Record<string, unknown>;
}

export interface PublicationFileImport {
  id: string;
  source_id: string;
  original_filename: string;
  status: 'success' | 'partial' | 'error';
  row_count: number;
  accepted_count: number;
  rejected_count: number;
  errors: { row: number | string; reason: string }[];
  imported_at: string;
  snapshot_id: string | null;
  idempotent?: boolean;
  run?: PublicationSourceRun;
}

export const publicationSources = {
  health: () => api<{ items: PublicationSourceHealth[]; generated_at: string; total: number }>(
    '/api/publication-cycle/source-health'),
  runs: () => api<{ items: PublicationSourceRun[] }>('/api/publication-cycle/runs?limit=50'),
  imports: () => api<{ items: PublicationFileImport[] }>('/api/publication-cycle/imports?limit=50'),
  run: (sourceId: string, body: Record<string, unknown>) => api<PublicationSourceRun>(
    `/api/publication-cycle/connectors/${encodeURIComponent(sourceId)}/run`,
    { method: 'POST', body }),
  upload: (sourceId: string, form: FormData) => upload<PublicationFileImport>(
    `/api/publication-cycle/imports/${encodeURIComponent(sourceId)}`, form),
};

export interface JournalClaim {
  id: string;
  value: unknown;
  source_id: string;
  source_title: string;
  url: string | null;
  retrieved_at: string;
  freshness: string;
  verified_by: string | null;
}

export interface JournalResolution {
  entity_type: string;
  entity_id: string;
  field: string;
  value: unknown;
  claim_id: string | null;
  source_id?: string;
  source_title?: string;
  url?: string | null;
  retrieved_at?: string;
  method?: string;
  license_note?: string | null;
  status: string;
  freshness: string;
  conflict: boolean;
  conflict_status?: string | null;
  source_count: number;
  sources: string[];
  claims: JournalClaim[];
}

export interface JournalIndexingCell {
  key: string;
  title: string;
  value: unknown;
  status: string;
  freshness: string;
  conflict: boolean;
  source_count: number;
  sources: string[];
  claim_id: string | null;
  claims?: JournalClaim[];
}

export interface JournalSummary {
  id: string;
  title: string;
  issn_primary: string | null;
  issn_electronic: string | null;
  publisher: string | null;
  country: string | null;
  language: string | null;
  updated_at: string;
  indexing: JournalIndexingCell[];
  metrics: Record<string, JournalResolution>;
  apc: {
    resolution: JournalResolution | null;
    parsed: { value: number; currency: string | null } | null;
    selected_field?: string;
    options?: { field: string; value: number; currency: string | null; claim_id: string | null; source_id?: string }[];
    converted?: {
      to: string; usable: boolean;
      options: { field: string; original: { value: number; currency: string | null }; result: Record<string, unknown> }[];
    };
  };
  oa: { is_oa: boolean; evidence?: JournalResolution[]; license?: JournalResolution; waiver?: JournalResolution; is_in_doaj?: JournalResolution };
  review: { resolution: JournalResolution | null; days: number | null; process?: JournalResolution };
  timeline: { publication_time?: JournalResolution };
  risk_signals: { kind: string; evidence: unknown; status: string; source?: string }[];
  badges: string[];
}

export interface JournalDetail extends JournalSummary {
  identifiers: { id: string; scheme: string; value: string; claim_id: string | null }[];
  subjects: { id: string; scheme: string; code: string; label: string; claim_id: string | null }[];
  transparency: Record<string, JournalResolution>;
  fields: Record<string, JournalResolution>;
}

export interface JournalFilters {
  vak_codes: { code: string; label: string }[];
  asjc_codes: { code: string; label: string }[];
  quartiles: string[];
  currencies: string[];
  countries: string[];
  languages: string[];
}

export interface JournalComparisonCell {
  value: unknown;
  status: string;
  freshness: string;
  conflict: boolean;
  source_count: number;
  sources: string[];
  claim_id: string | null;
  claims?: JournalClaim[];
}

export interface JournalComparison {
  journals: { id: string; title: string }[];
  criteria: { key: string; title: string; cells: Record<string, JournalComparisonCell> }[];
  note: string;
}

export interface JournalSearchParams {
  q?: string;
  vak_code?: string;
  asjc?: string;
  quartile?: string;
  oa?: boolean;
  max_apc?: number;
  apc_currency?: string;
  max_review_days?: number;
  country?: string;
  language?: string;
  sort?: string;
  expand_terms?: boolean;
  limit?: number;
  offset?: number;
}

export interface TermExpansion {
  query: string;
  tokens: string[];
  groups: { token: string; variants: string[]; translated: boolean }[];
  dictionary_version: string;
  source: string;
  note: string;
}

export interface CurrencyRate {
  usable: boolean; code: string; rate?: number; reason?: string;
  identity?: boolean; claim_id?: string; source_title?: string;
  url?: string | null; retrieved_at?: string; date?: string;
}

export interface RankFactor {
  key: string; weight: number; weight_claim_id: string; raw: Record<string, unknown>;
  normalized: number | null; contribution: number | null; status: string;
  explanation: string; claim_ids: string[];
}

export interface FinanceQuote {
  journal_id: string; title: string; currency: string; gross_rub: number | null;
  waiver: { kind: string; percent: number | null; status: string; claim_id: string | null; label: string; reason?: string | null };
  agreement: { kind: string; percent: number | null; status: string; claim_id: string | null; label: string; reason?: string | null;
               agreement_id?: string; funder?: string; valid_until?: string };
  waiver_amount_rub: number | null; agreement_amount_rub: number | null;
  discount_percent: number; net_rub: number | null;
  grant: { grant_id: string; funder: string; title: string; ceiling: number | null; usable: boolean; reason?: string } | null;
  grant_remaining_rub: number | null; decision: string; reason: string;
  apc_claims: unknown[]; note: string;
}

export interface RankResponse {
  profile: { profile_id: string; title: string; weights: Record<string, number>; source_claim_ids: string[] };
  items: { journal_id: string; title: string; score: number | null; coverage: number;
           factors: RankFactor[]; missing_factors: string[] }[];
  note: string;
}

export interface GrantsKpiStatus {
  status: string; title: string; count: number;
}

export interface GrantsKpiGrant {
  grant_id: string; title: string | null; funder: string | null;
  count: number; published: number;
}

export interface GrantsKpiProject {
  project_id: string; code: string | null; title: string | null;
  count: number; published: number;
}

export interface GrantsKpiReport {
  as_of: string; total_manuscripts: number; published: number; indexed: number;
  by_status: GrantsKpiStatus[];
  by_grant: GrantsKpiGrant[];
  by_project: GrantsKpiProject[];
  authors: { total: number; affiliated: number; missing_work_place: number };
  missing: {
    grant: number; project: number; doi: number;
    manuscripts_without_affiliated_author: number;
  };
  affiliation_mismatch: {
    manuscript_id: string; title: string; authors: (string | null)[];
  }[];
  denominators: Record<string, string>;
  note: string;
}

export interface ManuscriptAuthor {
  id: string; person_id: string; full_name: string; work_place: string | null;
  position: string | null; service_contact: string | null; orcid: string | null;
  is_corresponding: number; approval_status: 'pending' | 'approved' | 'rejected';
  approved_at: string | null; sort_order: number;
}

export interface ManuscriptVersion {
  id: string; manuscript_id: string; version_no: number; label: string;
  original_filename: string; sha256: string; mime_type: string; size_bytes: number;
  is_anonymized: number; anonymization_status: 'not_checked' | 'passed' | 'failed';
  can_anonymize?: boolean; created_by: string; created_at: string;
}

export interface ManuscriptTask {
  id: string; kind: string; title: string; due_at: string | null;
  status: 'open' | 'done' | 'cancelled'; completed_at: string | null;
}

export interface ManuscriptEvent {
  id: string; action: string; from_status: string | null; to_status: string | null;
  comment: string | null; actor_login: string | null; created_at: string;
  metadata: Record<string, unknown>;
}

export interface ManuscriptDetail {
  id: string; title: string; abstract: string | null; article_type: string; language: string;
  journal_id: string | null; project_id: string | null; grant_id: string | null;
  status: string; status_title: string; round: number; current_version_id: string | null;
  locked_version_id: string | null; double_blind: number; doi: string | null;
  published_at: string | null; indexing_evidence: string | null;
  created_by: string; created_at: string; updated_at: string;
  can_edit: boolean; submission_ready: { ready: boolean; reasons: string[] };
  allowed_actions: { action: string; title: string; to: string; to_title: string }[];
  authors: ManuscriptAuthor[]; versions: ManuscriptVersion[]; events: ManuscriptEvent[];
  tasks: ManuscriptTask[];
  submissions: { id: string; round: number; external_id: string | null; status: string;
                 submitted_at: string; decision: string | null; revision_due: string | null }[];
  cascade: { id: string; round: number; code: string; title: string; status: 'open' | 'done';
             completed_at: string | null; comment: string | null }[];
}

export interface ManuscriptListItem {
  id: string; title: string; status: string; status_title: string; round: number;
  journal_id: string | null; project_id: string | null; updated_at: string;
  authors_count: number; open_tasks: number; can_edit: boolean;
}

export interface AnonymizationReport {
  version_id: string; passed: boolean;
  findings: { kind: string; value: string; severity: string; start: number; context: string }[];
  anonymized_text: string;
}

export interface ManuscriptDiff {
  version_id: string; other_version_id: string | null; changed: boolean;
  added_lines: number; removed_lines: number; truncated: boolean; unified_diff: string;
}

export const manuscripts = {
  definition: () => api<{ statuses: { code: string; title: string }[];
                          actions: { action: string; from: string[]; to: string; title: string }[] }>(
    '/api/publication-cycle/manuscripts/definition'),
  list: (params: Record<string, string | boolean | number> = {}) => {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => search.set(key, String(value)));
    const suffix = search.toString();
    return api<{ items: ManuscriptListItem[]; total: number }>(
      `/api/publication-cycle/manuscripts${suffix ? `?${suffix}` : ''}`);
  },
  get: (id: string) => api<ManuscriptDetail>(`/api/publication-cycle/manuscripts/${encodeURIComponent(id)}`),
  create: (body: Record<string, unknown>) => api<ManuscriptDetail>(
    '/api/publication-cycle/manuscripts', { method: 'POST', body }),
  update: (id: string, body: Record<string, unknown>) => api<ManuscriptDetail>(
    `/api/publication-cycle/manuscripts/${encodeURIComponent(id)}`, { method: 'PATCH', body }),
  addAuthor: (id: string, body: Record<string, unknown>) => api<ManuscriptDetail>(
    `/api/publication-cycle/manuscripts/${encodeURIComponent(id)}/authors`, { method: 'POST', body }),
  approve: (id: string, authorId: string, approved: boolean) => api<ManuscriptDetail>(
    `/api/publication-cycle/manuscripts/${encodeURIComponent(id)}/authors/${encodeURIComponent(authorId)}/approve?approved=${approved}`,
    { method: 'POST' }),
  upload: (id: string, form: FormData) => upload<ManuscriptVersion>(
    `/api/publication-cycle/manuscripts/${encodeURIComponent(id)}/versions`, form),
  anonymize: (id: string, versionId: string) => api<AnonymizationReport>(
    `/api/publication-cycle/manuscripts/${encodeURIComponent(id)}/versions/${encodeURIComponent(versionId)}/anonymize`,
    { method: 'POST' }),
  diff: (id: string, versionId: string, otherVersionId?: string) => {
    const suffix = otherVersionId ? `?other_version_id=${encodeURIComponent(otherVersionId)}` : '';
    return api<ManuscriptDiff>(`/api/publication-cycle/manuscripts/${encodeURIComponent(id)}/versions/${encodeURIComponent(versionId)}/diff${suffix}`);
  },
  download: (id: string, versionId: string, anonymized = false) => download(
    `/api/publication-cycle/manuscripts/${encodeURIComponent(id)}/versions/${encodeURIComponent(versionId)}/download?anonymized=${anonymized}`,
    anonymized ? 'anonymized.txt' : 'manuscript'),
  transition: (id: string, body: Record<string, unknown>) => api<ManuscriptDetail>(
    `/api/publication-cycle/manuscripts/${encodeURIComponent(id)}/transitions`, { method: 'POST', body }),
  completeCascade: (id: string, itemId: string, comment: string) => api<ManuscriptDetail>(
    `/api/publication-cycle/manuscripts/${encodeURIComponent(id)}/cascade/items/${encodeURIComponent(itemId)}/complete?comment=${encodeURIComponent(comment)}`,
    { method: 'POST' }),
};

export interface RequirementRule {
  id: string; type: string; title: string; severity: string; params: Record<string, unknown>;
  fix_hint: string; source_quote: string;
}

export interface RequirementSet {
  id: string; journal_id: string; version: string; title: string; status: string;
  source_claim_id: string; source_snapshot_id: string; source_url: string | null;
  source_title: string | null; source_retrieved_at: string | null;
  rules: RequirementRule[]; created_at: string; published_at: string | null;
}

export interface ComplianceCheck {
  id: string; rule_id: string; title: string; severity: string; result: string;
  evidence: Record<string, unknown>; fix_hint: string | null;
  requirement_version: string; source_claim_id: string; source_snapshot_id: string;
  source_url: string | null; source_title: string | null; rule_source_quote: string | null;
  rule_json?: string | null; rule?: RequirementRule;
}

export interface ComplianceReport {
  id: string; manuscript_id: string; version_id: string; requirement_set_id: string;
  status: string; passed: boolean; blocker_count: number; warning_count: number; info_count: number;
  summary: Record<string, unknown>; created_at: string; checks: ComplianceCheck[];
}

export const compliance = {
  ruleTypes: () => api<{ items: { type: string; title: string; severity: string; params: Record<string, unknown>; fix: string }[]; total: number }>(
    '/api/publication-cycle/compliance/rule-types'),
  listRequirements: (journalId: string) => api<{ items: RequirementSet[] }>(
    `/api/publication-cycle/compliance/journals/${encodeURIComponent(journalId)}/requirements`),
  createRequirements: (journalId: string, body: Record<string, unknown>) => api<RequirementSet>(
    `/api/publication-cycle/compliance/journals/${encodeURIComponent(journalId)}/requirements`,
    { method: 'POST', body }),
  publishRequirements: (id: string) => api<RequirementSet>(
    `/api/publication-cycle/compliance/requirements/${encodeURIComponent(id)}/publish`, { method: 'POST' }),
  run: (manuscriptId: string, versionId: string, setId: string) => api<ComplianceReport>(
    `/api/publication-cycle/compliance/manuscripts/${encodeURIComponent(manuscriptId)}/compliance`,
    { method: 'POST', body: { version_id: versionId, requirement_set_id: setId } }),
  listReports: (manuscriptId: string) => api<{ items: Omit<ComplianceReport, 'checks'>[] }>(
    `/api/publication-cycle/compliance/manuscripts/${encodeURIComponent(manuscriptId)}/compliance`),
  getReport: (id: string) => api<ComplianceReport>(
    `/api/publication-cycle/compliance/reports/${encodeURIComponent(id)}`),
};

export interface PublicationAnalyticsBucket {
  count: number;
  published: number;
  title?: string | null;
}

export interface PublicationAnalyticsReport {
  as_of: string;
  total_manuscripts: number;
  published: number;
  indexed: number;
  by_status: { status: string; title: string; count: number; published: number }[];
  by_journal: (PublicationAnalyticsBucket & { journal_id: string | null;
    journal_title?: string | null })[];
  by_year: { year: string; count: number; published: number }[];
  by_grant: (PublicationAnalyticsBucket & { grant_id: string | null;
    funder?: string | null })[];
  by_project: (PublicationAnalyticsBucket & { project_id: string | null;
    code?: string | null })[];
  compliance: {
    latest_reports: number; no_report: number; passed: number; failed: number;
    manual_review: number; blockers: number; warnings: number; infos: number;
    ready_share_of_total: number | null; ready_share_of_reported: number | null;
    by_status: { status: string; title: string; count: number }[];
  };
  apc: {
    currency: string; with_journal: number; priced: number; unknown: number;
    total_net_rub: number; reasons: Record<string, number>;
    by_decision: Record<string, number>; note: string;
  };
  provenance: {
    total: number; with_doi: number; with_journal: number; with_version: number;
    indexed: number; indexed_with_evidence: number; claims_backed_indexing: number;
  };
  data_quality: {
    manuscripts: number; missing_journal: number; missing_grant: number;
    missing_project: number; missing_doi: number; missing_version: number;
    no_compliance_report: number; apc_unpriced: number;
  };
  denominators: Record<string, string>;
  note: string;
}

export const publicationReports = {
  grantsKpi: () => api<GrantsKpiReport>('/api/publication-cycle/reports/grants-kpi'),
  analytics: () => api<PublicationAnalyticsReport>('/api/publication-cycle/reports/analytics'),
};

export const journals = {
  filters: () => api<JournalFilters>('/api/publication-cycle/journals/filters'),
  list: (params: JournalSearchParams = {}) => {
    const search = new URLSearchParams();
    Object.entries(params).forEach(([key, value]) => {
      if (value !== undefined && value !== '' && value !== false) search.set(key, String(value));
    });
    const suffix = search.toString();
    return api<{ items: JournalSummary[]; total: number; limit: number; offset: number; note: string }>(
      `/api/publication-cycle/journals${suffix ? `?${suffix}` : ''}`);
  },
  get: (id: string) => api<JournalDetail>(`/api/publication-cycle/journals/${encodeURIComponent(id)}`),
  compare: (ids: string[]) => api<JournalComparison>('/api/publication-cycle/journals/compare', {
    method: 'POST', body: { ids },
  }),
  terms: (q: string) => api<TermExpansion>(
    `/api/publication-cycle/journals/terms?q=${encodeURIComponent(q)}`),
  currencyRate: (code: string) => api<CurrencyRate>(
    `/api/publication-cycle/currencies/rates?code=${encodeURIComponent(code)}`),
  apcConversion: (id: string, to = 'RUB') => api<{
    journal_id: string; to: string;
    options: { field: string; original: { value: number; currency: string | null }; result: Record<string, unknown> }[];
    usable: boolean;
  }>(`/api/publication-cycle/journals/${encodeURIComponent(id)}/apc/conversion?to=${to}`),
  rank: (body: { profile_id: string; ids: string[]; terms?: string; budget_rub?: number }) =>
    api<RankResponse>('/api/publication-cycle/journals/rank', { method: 'POST', body }),
  financeQuote: (id: string, grantId = '') => api<FinanceQuote>(
    `/api/publication-cycle/journals/${encodeURIComponent(id)}/finance/quote${grantId ? `?grant_id=${encodeURIComponent(grantId)}` : ''}`),
};
// ---------------------------------------------------------------------------
//  M9: reminders and notifications
// ---------------------------------------------------------------------------

export interface NotificationChannelStatus {
  configured: boolean;
  reason: string;
  host?: string;
  port?: number;
  from_address?: string;
  auth_configured?: boolean;
  chat_id_set?: boolean;
  token_set?: boolean;
}

export interface NotificationChannelSettings {
  kind: 'email' | 'telegram';
  title: string;
  enabled: boolean;
  config: Record<string, string | number | boolean>;
  status: NotificationChannelStatus;
}

export interface NotificationRule {
  code: string;
  title: string;
  description: string | null;
  severity: 'critical' | 'high' | 'normal';
  lead_days: number;
  enabled: number;
  created_at: string;
  updated_at: string;
}

export interface NotificationSettings {
  enabled: boolean;
  channels: { email: NotificationChannelSettings; telegram: NotificationChannelSettings };
  ics: {
    rotation: number; rotated_at: string | null; token_present: boolean;
    feed_path: string; note: string;
  };
  rules: NotificationRule[];
  pending: number;
  note: string;
}

export interface NotificationDelivery {
  id: string;
  rule_code: string;
  channel_kind: string;
  recipient_email: string | null;
  entity_type: string;
  entity_id: string;
  title: string;
  status: 'queued' | 'sending' | 'sent' | 'failed' | 'skipped' | 'dry_run';
  attempts: number;
  last_error: string | null;
  due_at: string | null;
  created_at: string;
  sent_at: string | null;
}

export interface NotificationRunResult {
  mode: string;
  dry_run: boolean;
  queue?: { queued: number; skipped: number; candidates: number; note?: string };
  dispatch?: {
    status?: string; sent: number; skipped: number; failed: number;
    would_send?: number; note?: string;
  };
}

export const notifications = {
  settings: () => api<NotificationSettings>('/api/notifications/settings'),
  saveSettings: (body: {
    email?: { enabled: boolean; config: Record<string, string | number | boolean> };
    telegram?: { enabled: boolean; config: Record<string, string | number | boolean> };
  }) => api<NotificationSettings>('/api/notifications/settings', { method: 'PUT', body }),
  testQueue: () => api<{ queued: number; channels: number; note: string }>(
    '/api/notifications/test-queue', { method: 'POST' }),
  rotateIcs: () => api<{
    token: string; url: string; rotation: number; rotated_at: string | null; note: string;
  }>('/api/notifications/ics/rotate', { method: 'POST' }),
  deliveries: (limit = 20) => api<{ items: NotificationDelivery[] }>(
    `/api/notifications/deliveries?limit=${limit}`),
  runs: (limit = 20) => api<{ items: Record<string, unknown>[] }>(
    `/api/notifications/runs?limit=${limit}`),
  rules: () => api<{ items: NotificationRule[] }>('/api/notifications/rules'),
  saveRule: (code: string, body: { enabled?: boolean; lead_days?: number }) =>
    api<NotificationRule>(`/api/notifications/rules/${encodeURIComponent(code)}`,
      { method: 'PUT', body }),
  run: (mode: 'queue' | 'dispatch' | 'all', dryRun = false) =>
    api<NotificationRunResult>('/api/notifications/run',
      { method: 'POST', body: { mode, dry_run: dryRun } }),
};

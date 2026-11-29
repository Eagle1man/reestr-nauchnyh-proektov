/**
 * Грантовый навигатор.
 *
 * Отдельный раздел: официальные конкурсы, сроки, закладки и подбор под проект.
 * Автоматического парсинга сайтов нет — данные добавляет секретарь/проректор/
 * администратор из официального объявления с ссылкой и датой проверки.
 */
import { FormEvent, useCallback, useEffect, useMemo, useState } from 'react';
import { api, GrantsKpiReport, ProjectCard, publicationReports } from '../api';
import { useAuth } from '../auth';
import { Alert, Badge, Empty, ErrorAlert, Field, Spinner } from '../components/ui';
import { fmtDate } from '../format';
import {
  deadlineLabel, formatFunding, Grant, GRANT_STATUS_TITLES, GRANT_STATUS_TONES,
  GrantsResponse, GrantStatus,
} from '../grants';

const EMPTY_FORM = {
  funder: '', title: '', short_description: '', url: '', status: 'open' as GrantStatus,
  starts_at: '', deadline_at: '', funding_min: '', funding_max: '', currency: 'RUB',
  eligibility: '', required_documents: '', requirements: '', keywords: '', contact: '',
  source_verified_at: '',
};

const number = new Intl.NumberFormat('ru-RU');

export default function GrantsPage() {
  const { hasRole } = useAuth();
  const canManage = hasRole('secretary', 'prorector', 'sysadmin');
  const canViewKpi = hasRole('secretary', 'prorector', 'rector', 'council', 'sysadmin');
  const [data, setData] = useState<GrantsResponse | null>(null);
  const [kpi, setKpi] = useState<GrantsKpiReport | null>(null);
  const [kpiError, setKpiError] = useState<unknown>(null);
  const [projects, setProjects] = useState<ProjectCard[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [q, setQ] = useState('');
  const [funder, setFunder] = useState('');
  const [status, setStatus] = useState('');
  const [days, setDays] = useState('');
  const [mine, setMine] = useState(false);
  const [projectId, setProjectId] = useState('');
  const [expanded, setExpanded] = useState<string | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState<Grant | null>(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    const params = new URLSearchParams();
    if (q) params.set('q', q);
    if (funder) params.set('funder', funder);
    if (status) params.set('status', status);
    if (days) params.set('days', days);
    if (mine) params.set('mine', 'true');
    if (projectId) params.set('project_id', projectId);
    void api<GrantsResponse>(`/api/grants?${params}`).then(setData).catch(setError);
  }, [q, funder, status, days, mine, projectId]);

  useEffect(() => {
    const timer = setTimeout(load, q ? 300 : 0);
    return () => clearTimeout(timer);
  }, [load]);

  useEffect(() => {
    void api<{ items: ProjectCard[] }>('/api/projects?limit=200')
      .then((response) => setProjects(response.items))
      .catch(() => setProjects([]));
  }, []);

  useEffect(() => {
    if (!canViewKpi) return;
    void publicationReports.grantsKpi().then(setKpi).catch(setKpiError);
  }, [canViewKpi]);

  const summary = useMemo(() => {
    const items = data?.items ?? [];
    return {
      open: items.filter((item) => item.status === 'open').length,
      soon: items.filter((item) => item.status === 'open'
        && item.days_left != null && item.days_left <= 30).length,
      bookmarked: items.filter((item) => item.is_bookmarked).length,
      nearest: items.filter((item) => item.status === 'open' && item.days_left != null)
        .sort((a, b) => (a.days_left ?? 0) - (b.days_left ?? 0))[0]?.days_left ?? null,
    };
  }, [data]);

  function openCreate() {
    setEditing(null);
    setForm(EMPTY_FORM);
    setFormOpen(true);
  }

  function openEdit(grant: Grant) {
    setEditing(grant);
    setForm({
      funder: grant.funder, title: grant.title,
      short_description: grant.short_description ?? '', url: grant.url ?? '',
      status: grant.status, starts_at: grant.starts_at ?? '',
      deadline_at: grant.deadline_at,
      funding_min: grant.funding_min?.toString() ?? '',
      funding_max: grant.funding_max?.toString() ?? '', currency: grant.currency,
      eligibility: grant.eligibility ?? '',
      required_documents: grant.required_documents ?? '',
      requirements: grant.requirements ?? '', keywords: grant.keywords.join(', '),
      contact: grant.contact ?? '', source_verified_at: grant.source_verified_at ?? '',
    });
    setFormOpen(true);
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const payload = {
        ...form,
        starts_at: form.starts_at || null,
        funding_min: form.funding_min ? Number(form.funding_min) : null,
        funding_max: form.funding_max ? Number(form.funding_max) : null,
        source_verified_at: form.source_verified_at || null,
        keywords: form.keywords.split(/[,;]/).map((value) => value.trim()).filter(Boolean),
      };
      if (editing) {
        await api(`/api/grants/${editing.id}`, { method: 'PATCH', body: payload });
      } else {
        await api('/api/grants', { method: 'POST', body: payload });
      }
      setFormOpen(false);
      setEditing(null);
      load();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  async function bookmark(grant: Grant) {
    try {
      const result = await api<{ bookmarked: boolean }>(`/api/grants/${grant.id}/bookmark`,
        { method: 'POST' });
      setData((current) => current ? {
        ...current,
        items: current.items.map((item) => item.id === grant.id
          ? { ...item, is_bookmarked: result.bookmarked } : item),
      } : current);
    } catch (err) {
      setError(err);
    }
  }

  async function archive(grant: Grant) {
    if (!window.confirm(`Архивировать конкурс «${grant.title}»?`)) return;
    try {
      await api(`/api/grants/${grant.id}/archive`, { method: 'POST' });
      load();
    } catch (err) {
      setError(err);
    }
  }

  if (error && !data) return <ErrorAlert error={error} />;
  if (!data) return <Spinner text="Загрузка грантового навигатора…" />;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Грантовый навигатор</h1>
          <p>Официальные конкурсы, сроки, закладки и подбор подходящих грантов под проекты.</p>
        </div>
        {canManage && (
          <button className="btn" type="button" onClick={openCreate}>Добавить конкурс</button>
        )}
      </div>

      <Alert kind="info">
        Навигатор наполняется из официальных объявлений. Автоматический парсинг
        сайтов не подключён; для каждого конкурса администратор указывает ссылку
        и дату проверки источника.
      </Alert>
      {error && <ErrorAlert error={error} />}

      {canViewKpi && (
        <div className="card">
          <h2 className="card__title">KPI публикаций по грантам</h2>
          {kpiError ? <ErrorAlert error={kpiError} /> : null}
          {!kpi && !kpiError && <Spinner text="Загрузка KPI публикаций…" />}
          {kpi && (
            <>
              <div className="grid grid--4">
                <div className="stat"><strong>{number.format(kpi.total_manuscripts)}</strong><span>рукописей всего</span></div>
                <div className="stat"><strong>{number.format(kpi.published)}</strong><span>опубликовано / индексировано</span></div>
                <div className="stat"><strong>{number.format(kpi.missing.grant)}</strong><span>без связи с грантом</span></div>
                <div className="stat"><strong>{number.format(kpi.missing.doi)}</strong><span>без DOI</span></div>
              </div>
              <div className="grid grid--2">
                <div>
                  <h3>По грантам</h3>
                  {kpi.by_grant.length === 0 ? <p className="small muted">Связей с грантами нет.</p> : (
                    <table className="small">
                      <thead><tr><th>Грант</th><th>Рукописей</th><th>Опубл.</th></tr></thead>
                      <tbody>
                        {kpi.by_grant.slice(0, 5).map((item) => (
                          <tr key={item.grant_id}>
                            <td>{item.title ?? item.grant_id}<div className="muted">{item.funder ?? '—'}</div></td>
                            <td>{number.format(item.count)}</td><td>{number.format(item.published)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
                <div>
                  <h3>По проектам</h3>
                  {kpi.by_project.length === 0 ? <p className="small muted">Связей с проектами нет.</p> : (
                    <table className="small">
                      <thead><tr><th>Проект</th><th>Рукописей</th><th>Опубл.</th></tr></thead>
                      <tbody>
                        {kpi.by_project.slice(0, 5).map((item) => (
                          <tr key={item.project_id}>
                            <td>{item.code ?? item.project_id}<div className="muted">{item.title ?? '—'}</div></td>
                            <td>{number.format(item.count)}</td><td>{number.format(item.published)}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              </div>
              <p className="small muted">
                На {fmtDate(kpi.as_of)}. По статусам:{' '}
                {kpi.by_status.map((item) => `${item.title} — ${item.count}`).join(' · ') || 'нет данных'}.
                Авторы с аффилиацией: {number.format(kpi.authors.affiliated)} из {number.format(kpi.authors.total)};
                без места работы: {number.format(kpi.authors.missing_work_place)}.
                Без проекта: {number.format(kpi.missing.project)}.
                Рукописей без аффилированного автора: {number.format(kpi.missing.manuscripts_without_affiliated_author)}.
                {' '}{kpi.note}
              </p>
            </>
          )}
        </div>
      )}

      <div className="grid grid--4" style={{ marginBottom: 14 }}>
        <div className="stat"><strong>{number.format(data.total)}</strong><span>найдено конкурсов</span></div>
        <div className="stat"><strong>{number.format(summary.open)}</strong><span>открытых на странице</span></div>
        <div className="stat"><strong>{number.format(summary.soon)}</strong><span>закрываются до 30 дней</span></div>
        <div className="stat"><strong>{summary.nearest == null ? '—' : summary.nearest}</strong><span>дней до ближайшего срока</span></div>
      </div>

      {formOpen && canManage && (
        <form className="card" onSubmit={save}>
          <h2 className="card__title">{editing ? 'Редактирование конкурса' : 'Новый конкурс'}</h2>
          <div className="grid grid--2">
            <Field label="Фонд / организатор" required>
              <input value={form.funder} maxLength={300} required
                onChange={(event) => setForm({ ...form, funder: event.target.value })} />
            </Field>
            <Field label="Название конкурса" required>
              <input value={form.title} maxLength={500} required
                onChange={(event) => setForm({ ...form, title: event.target.value })} />
            </Field>
          </div>
          <Field label="Краткое описание">
            <textarea rows={3} maxLength={4000} value={form.short_description}
              onChange={(event) => setForm({ ...form, short_description: event.target.value })} />
          </Field>
          <div className="grid grid--3">
            <Field label="Статус" required>
              <select value={form.status}
                onChange={(event) => setForm({ ...form, status: event.target.value as GrantStatus })}>
                <option value="draft">Черновик</option>
                <option value="open">Открыт</option>
                <option value="closed">Закрыт</option>
              </select>
            </Field>
            <Field label="Начало приёма">
              <input type="date" value={form.starts_at}
                onChange={(event) => setForm({ ...form, starts_at: event.target.value })} />
            </Field>
            <Field label="Крайний срок" required>
              <input type="date" value={form.deadline_at} required
                onChange={(event) => setForm({ ...form, deadline_at: event.target.value })} />
            </Field>
          </div>
          <div className="grid grid--3">
            <Field label="Бюджет от">
              <input type="number" min={0} value={form.funding_min}
                onChange={(event) => setForm({ ...form, funding_min: event.target.value })} />
            </Field>
            <Field label="Бюджет до">
              <input type="number" min={0} value={form.funding_max}
                onChange={(event) => setForm({ ...form, funding_max: event.target.value })} />
            </Field>
            <Field label="Валюта">
              <select value={form.currency}
                onChange={(event) => setForm({ ...form, currency: event.target.value })}>
                <option value="RUB">RUB</option><option value="USD">USD</option>
                <option value="EUR">EUR</option>
              </select>
            </Field>
          </div>
          <Field label="Ключевые слова" hint="Через запятую или точку с запятой">
            <input value={form.keywords}
              onChange={(event) => setForm({ ...form, keywords: event.target.value })} />
          </Field>
          <Field label="Требования к участникам">
            <textarea rows={3} maxLength={4000} value={form.eligibility}
              onChange={(event) => setForm({ ...form, eligibility: event.target.value })} />
          </Field>
          <Field label="Требования к проекту / заявке">
            <textarea rows={3} maxLength={8000} value={form.requirements}
              onChange={(event) => setForm({ ...form, requirements: event.target.value })} />
          </Field>
          <Field label="Необходимые документы">
            <textarea rows={3} maxLength={8000} value={form.required_documents}
              onChange={(event) => setForm({ ...form, required_documents: event.target.value })} />
          </Field>
          <div className="grid grid--2">
            <Field label="Официальная ссылка">
              <input type="url" value={form.url}
                onChange={(event) => setForm({ ...form, url: event.target.value })} />
            </Field>
            <Field label="Дата проверки источника" required>
              <input type="date" value={form.source_verified_at} required
                onChange={(event) => setForm({ ...form, source_verified_at: event.target.value })} />
            </Field>
          </div>
          <Field label="Контакты организатора">
            <input value={form.contact} maxLength={1000}
              onChange={(event) => setForm({ ...form, contact: event.target.value })} />
          </Field>
          <div className="btn-row">
            <button className="btn" type="submit" disabled={busy}>
              {busy ? 'Сохранение…' : 'Сохранить конкурс'}
            </button>
            <button className="btn btn--secondary" type="button" onClick={() => setFormOpen(false)}>
              Отмена
            </button>
          </div>
        </form>
      )}

      <div className="card">
        <div className="grid grid--3">
          <Field label="Поиск" hint="Название, фонд, ключевые слова">
            <input type="search" value={q} onChange={(event) => setQ(event.target.value)}
              placeholder="Например: искусственный интеллект" />
          </Field>
          <Field label="Фонд">
            <select value={funder} onChange={(event) => setFunder(event.target.value)}>
              <option value="">Все фонды</option>
              {data.funders.map((value) => <option key={value} value={value}>{value}</option>)}
            </select>
          </Field>
          <Field label="Статус">
            <select value={status} onChange={(event) => setStatus(event.target.value)}>
              <option value="">Все статусы</option>
              <option value="open">Открыт</option><option value="closed">Закрыт</option>
              <option value="draft">Черновик</option>
            </select>
          </Field>
        </div>
        <div className="grid grid--3">
          <Field label="Срок">
            <select value={days} onChange={(event) => setDays(event.target.value)}>
              <option value="">Любой срок</option><option value="30">Ближайшие 30 дней</option>
              <option value="90">Ближайшие 90 дней</option>
            </select>
          </Field>
          <Field label="Подбор под проект">
            <select value={projectId} onChange={(event) => setProjectId(event.target.value)}>
              <option value="">Без подбора</option>
              {projects.map((project) => (
                <option key={project.id} value={project.id}>{project.code} — {project.title}</option>
              ))}
            </select>
          </Field>
          <Field label="Закладки">
            <label className="checkbox">
              <input type="checkbox" checked={mine} onChange={(event) => setMine(event.target.checked)} />
              <span>Только мои закладки</span>
            </label>
          </Field>
        </div>
        {data.project && (
          <Alert kind="info">
            Показаны совпадения для проекта {data.project.code} «{data.project.title}».
            Оценка совпадения — подсказка по ключевым словам, а не решение о соответствии.
          </Alert>
        )}
      </div>

      <div className="card table-wrap">
        <table>
          <thead><tr>
            <th>Конкурс</th><th>Фонд</th><th>Срок</th><th>Бюджет</th>
            <th>Статус</th><th>Совпадение</th><th />
          </tr></thead>
          <tbody>
            {data.items.map((grant) => {
              const tone = grant.days_left == null ? 'neutral'
                : grant.days_left < 0 ? 'red' : grant.days_left <= 7 ? 'red'
                : grant.days_left <= 30 ? 'yellow' : 'green';
              return (
                <tr key={grant.id}>
                  <td>
                    <button className="link-button" type="button"
                      onClick={() => setExpanded(expanded === grant.id ? null : grant.id)}>
                      {grant.title}
                    </button>
                    {grant.keywords.length > 0 && (
                      <div className="small muted">{grant.keywords.join(', ')}</div>
                    )}
                  </td>
                  <td className="small">{grant.funder}</td>
                  <td className="nowrap small">
                    {fmtDate(grant.deadline_at)}
                    <div><Badge tone={tone}>{deadlineLabel(grant.days_left)}</Badge></div>
                  </td>
                  <td className="nowrap small">{formatFunding(grant)}</td>
                  <td><Badge tone={GRANT_STATUS_TONES[grant.status]}>
                    {GRANT_STATUS_TITLES[grant.status]}
                  </Badge></td>
                  <td className="small">
                    {grant.match_score != null ? (
                      <><strong>{grant.match_score}%</strong>
                        {grant.matched_terms && grant.matched_terms.length > 0 && (
                          <div className="muted">{grant.matched_terms.join(', ')}</div>
                        )}
                      </>
                    ) : '—'}
                  </td>
                  <td className="nowrap">
                    <button className="btn btn--secondary btn--sm" type="button"
                      onClick={() => void bookmark(grant)}>
                      {grant.is_bookmarked ? '★' : '☆'}
                    </button>
                    {grant.url && (
                      <a className="btn btn--secondary btn--sm" href={grant.url}
                        target="_blank" rel="noreferrer">Источник</a>
                    )}
                    {canManage && (
                      <button className="btn btn--secondary btn--sm" type="button"
                        onClick={() => openEdit(grant)}>Изменить</button>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {data.items.length === 0 && (
          <Empty>Конкурсы не найдены. Измените фильтры или добавьте официальное объявление.</Empty>
        )}
      </div>

      {expanded && (() => {
        const grant = data.items.find((item) => item.id === expanded);
        if (!grant) return null;
        return (
          <div className="card">
            <h2 className="card__title">{grant.title}</h2>
            {grant.short_description && <p>{grant.short_description}</p>}
            <div className="grid grid--2">
              <div>
                <h3>Требования к участникам</h3>
                <p className="small">{grant.eligibility || 'не указаны'}</p>
                <h3>Требования к заявке</h3>
                <p className="small">{grant.requirements || 'не указаны'}</p>
              </div>
              <div>
                <h3>Необходимые документы</h3>
                <p className="small">{grant.required_documents || 'не указаны'}</p>
                <h3>Источник и контакты</h3>
                <p className="small">
                  {grant.url && <a href={grant.url} target="_blank" rel="noreferrer">{grant.url}</a>}
                  <br />{grant.contact || 'контакты не указаны'}
                  <br />Проверено: {fmtDate(grant.source_verified_at)}
                </p>
              </div>
            </div>
            {canManage && (
              <div className="btn-row">
                <button className="btn btn--secondary" type="button"
                  onClick={() => openEdit(grant)}>Редактировать</button>
                <button className="btn btn--secondary" type="button"
                  onClick={() => void archive(grant)}>Архивировать</button>
              </div>
            )}
          </div>
        );
      })()}
    </>
  );
}

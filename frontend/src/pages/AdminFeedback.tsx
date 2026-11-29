/**
 * Очередь обращений: ошибки, предложения и вопросы пользователей.
 *
 * Зачем отдельный экран: отчёт «Сообщить разработчику» раньше можно было
 * только скопировать. Теперь он сохраняется в feedback_reports, и
 * администратор видит, что уже разобрано, а что нет. Без этого списка
 * обращения копились бы в базе без ответа.
 */
import { useCallback, useEffect, useState } from 'react';
import { api } from '../api';
import { Alert, ErrorAlert, Field, Spinner } from '../components/ui';

type FeedbackKind = 'error' | 'idea' | 'question' | 'other';
type FeedbackStatus = 'new' | 'in_progress' | 'fixed' | 'rejected';

interface FeedbackItem {
  id: string;
  created_at: string;
  updated_at: string;
  login: string | null;
  roles: string[];
  kind: FeedbackKind;
  note: string;
  report_text: string;
  page_url: string | null;
  user_agent: string | null;
  client_errors: Record<string, unknown>[];
  server_errors: string | null;
  status: FeedbackStatus;
  resolution: string | null;
}

const KIND_TITLES: Record<FeedbackKind, string> = {
  error: 'ошибка',
  idea: 'предложение',
  question: 'вопрос',
  other: 'другое',
};

const STATUS_TITLES: Record<FeedbackStatus, string> = {
  new: 'новое',
  in_progress: 'в работе',
  fixed: 'исправлено',
  rejected: 'отклонено',
};

function when(value: string): string {
  try {
    return new Date(value).toLocaleString('ru-RU');
  } catch {
    return value;
  }
}

export default function AdminFeedbackTab() {
  const [items, setItems] = useState<FeedbackItem[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [status, setStatus] = useState('');
  const [selected, setSelected] = useState<FeedbackItem | null>(null);
  const [draftStatus, setDraftStatus] = useState<FeedbackStatus>('new');
  const [resolution, setResolution] = useState('');
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(true);

  const load = useCallback(() => {
    setLoading(true);
    const query = new URLSearchParams({ limit: '200' });
    if (status) query.set('status', status);
    void api<{ items: FeedbackItem[]; counts: Record<string, number> }>(
      `/api/feedback?${query.toString()}`,
    )
      .then((data) => {
        setItems(data.items);
        setCounts(data.counts ?? {});
        setError(null);
      })
      .catch(setError)
      .finally(() => setLoading(false));
  }, [status]);

  useEffect(load, [load]);

  function openItem(item: FeedbackItem) {
    setSelected(item);
    setDraftStatus(item.status);
    setResolution(item.resolution ?? '');
    setNotice('');
  }

  async function save() {
    if (!selected) return;
    try {
      const updated = await api<FeedbackItem>(`/api/feedback/${selected.id}`, {
        method: 'PATCH',
        body: { status: draftStatus, resolution: resolution.trim() || null },
      });
      setNotice('Статус обращения обновлён');
      setSelected(updated);
      setDraftStatus(updated.status);
      setResolution(updated.resolution ?? '');
      load();
    } catch (err) {
      setError(err);
    }
  }

  if (loading && !items.length) return <Spinner text="Загрузка обращений…" />;

  return (
    <>
      {notice && <Alert kind="ok">{notice}</Alert>}
      <ErrorAlert error={error} />

      <div className="card">
        <h2 className="card__title">Обращения пользователей</h2>
        <p className="small muted">
          Ошибки, предложения и вопросы, сохранённые кнопкой «Сообщить
          разработчику». Всего: {Object.values(counts).reduce((a, b) => a + b, 0)}.
          {' '}Новых: {counts.new ?? 0}, в работе: {counts.in_progress ?? 0},
          исправлено: {counts.fixed ?? 0}, отклонено: {counts.rejected ?? 0}.
        </p>
        <Field label="Фильтр по статусу">
          <select value={status} onChange={(event) => setStatus(event.target.value)}>
            <option value="">все</option>
            {Object.entries(STATUS_TITLES).map(([code, title]) => (
              <option key={code} value={code}>{title}</option>
            ))}
          </select>
        </Field>

        {items.length === 0 ? (
          <p className="small muted">Обращений нет.</p>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Когда</th><th>Кто</th><th>Тип</th><th>Кратко</th><th>Статус</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item) => (
                  <tr key={item.id} onClick={() => openItem(item)}
                      style={{ cursor: 'pointer' }}>
                    <td className="nowrap">{when(item.created_at)}</td>
                    <td>
                      {item.login ?? '—'}
                      {item.roles.length > 0 && (
                        <div className="small muted">{item.roles.join(', ')}</div>
                      )}
                    </td>
                    <td>{KIND_TITLES[item.kind] ?? item.kind}</td>
                    <td className="small">{item.note.slice(0, 120)}</td>
                    <td>{STATUS_TITLES[item.status] ?? item.status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {selected && (
        <div className="card">
          <h2 className="card__title">Обращение от {when(selected.created_at)}</h2>
          <p className="small">
            Логин: <strong>{selected.login ?? '—'}</strong>
            {selected.roles.length > 0 && ` · роли: ${selected.roles.join(', ')}`}
            {selected.page_url && <> · страница: <span className="mono">{selected.page_url}</span></>}
          </p>
          <h3>Что сообщил пользователь</h3>
          <p>{selected.note}</p>
          <h3>Собранный отчёт</h3>
          <pre className="small" style={{ whiteSpace: 'pre-wrap' }}>{selected.report_text}</pre>
          {selected.client_errors.length > 0 && (
            <>
              <h3>Ошибки браузера ({selected.client_errors.length})</h3>
              <pre className="small" style={{ whiteSpace: 'pre-wrap' }}>
                {JSON.stringify(selected.client_errors, null, 1)}
              </pre>
            </>
          )}
          {selected.server_errors && (
            <>
              <h3>Ошибки сервера</h3>
              <pre className="small" style={{ whiteSpace: 'pre-wrap' }}>{selected.server_errors}</pre>
            </>
          )}

          <div className="grid grid--2">
            <Field label="Статус">
              <select value={draftStatus}
                onChange={(event) => setDraftStatus(event.target.value as FeedbackStatus)}>
                {Object.entries(STATUS_TITLES).map(([code, title]) => (
                  <option key={code} value={code}>{title}</option>
                ))}
              </select>
            </Field>
            <Field label="Комментарий разработчика"
              hint="Обязателен для «исправлено» и «отклонено»">
              <input type="text" value={resolution}
                onChange={(event) => setResolution(event.target.value)} />
            </Field>
          </div>
          <div className="btn-row">
            <button className="btn" type="button" onClick={save}>Сохранить</button>
            <button className="btn btn--secondary" type="button"
              onClick={() => setSelected(null)}>Закрыть</button>
          </div>
        </div>
      )}
    </>
  );
}

/**
 * Кнопка «Сообщить разработчику»: ошибка, предложение или вопрос.
 *
 * Отчёт собирается на машине пользователя. Его можно:
 *   * сохранить в системе — он ляжет в feedback_reports на сервере вуза и
 *     будет доступен администратору (наружу ничего не уходит);
 *   * скопировать, отправить письмом или создать задачу.
 *
 * Молча ничего не отправляется: человек видит текст и сам выбирает способ.
 * Это осознанно — система работает с данными вуза (SEC-05).
 */
import { useCallback, useEffect, useState } from 'react';
import { api } from '../api';
import { useAuth } from '../auth';
import {
  buildReport, clearErrors, mailtoLink, recentErrors, subscribe,
} from '../errors';

type FeedbackKind = 'error' | 'idea' | 'question' | 'other';

interface ServerErrors {
  server?: { total_in_window: number; by_kind: Record<string, number> };
  recent_errors?: { at: string; kind: string; message: string; reference?: string; path?: string }[];
}

interface FeedbackCreated {
  ok: boolean;
  id: string;
  created_at: string;
  status: string;
}

function currentLogin(): string | null {
  try {
    return window.localStorage.getItem('rnp.login');
  } catch {
    return null;
  }
}

function prettyServerErrors(data?: ServerErrors): string | undefined {
  if (!data) return undefined;
  const rows = (data.recent_errors ?? []).map((entry) => {
    const ref = entry.reference ? ` [${entry.reference}]` : '';
    const path = entry.path ? ` ${entry.path}` : '';
    return `${entry.at}${ref} ${entry.kind}${path}: ${entry.message}`;
  });
  if (!rows.length) {
    const total = data.server?.total_in_window ?? 0;
    return total ? 'Серверных ошибок не зафиксировано.' : undefined;
  }
  return rows.join('\n');
}

const KIND_OPTIONS: { value: FeedbackKind; label: string }[] = [
  { value: 'error', label: 'Ошибка: что-то не работает' },
  { value: 'idea', label: 'Предложение: что улучшить' },
  { value: 'question', label: 'Вопрос по работе системы' },
  { value: 'other', label: 'Другое' },
];

export default function ErrorReportButton() {
  const { user } = useAuth();
  const authenticated = !!user;
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<FeedbackKind>('error');
  const [note, setNote] = useState('');
  const [report, setReport] = useState('');
  const [copied, setCopied] = useState(false);
  const [server, setServer] = useState<ServerErrors | undefined>();
  const [count, setCount] = useState(0);
  const [sending, setSending] = useState(false);
  const [sentId, setSentId] = useState<string | null>(null);
  const [sendError, setSendError] = useState('');

  const refreshCount = useCallback(() => {
    setCount(recentErrors().length);
  }, []);

  // Подписка, а не счёт при монтировании: ошибка может возникнуть позже,
  // и человек должен увидеть счётчик сразу, а не после перезагрузки.
  useEffect(() => subscribe(refreshCount), [refreshCount]);

  /** Отчёт администратора: ошибки сервера, которых не видит браузер. */
  const loadServerErrors = useCallback(async () => {
    try {
      setServer(await api<ServerErrors>('/api/admin/diagnostics'));
    } catch {
      // Раздел доступен не всем ролям, и это не повод ломать форму:
      // отчёт соберётся из данных браузера.
      setServer(undefined);
    }
  }, []);

  const reportText = useCallback(() => buildReport({
    login: currentLogin(),
    baseUrl: window.location.origin,
    extra: note.trim() || undefined,
    serverErrors: prettyServerErrors(server),
    kind,
  }), [note, server, kind]);

  const build = useCallback(() => {
    setReport(reportText());
  }, [reportText]);

  useEffect(() => {
    if (!open) return;
    void loadServerErrors();
  }, [open, loadServerErrors]);

  useEffect(() => {
    if (!open) return;
    build();
  }, [open, build]);

  const copy = async () => {
    const text = reportText();
    setReport(text);
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2500);
    } catch {
      // Буфер недоступен: текст всё равно виден в поле, его можно
      // выделить и скопировать вручную.
      setCopied(false);
    }
  };

  const openMail = () => {
    window.location.href = mailtoLink(reportText());
  };

  const issueLink = () => {
    const text = reportText();
    const subject = (recentErrors()[0]?.message ?? note) || 'реестр';
    const url = 'https://github.com/Eagle1man/reestr-demo/issues/new'
      + `?title=${encodeURIComponent('Обращение: ' + subject)}`
      + `&body=${encodeURIComponent(text)}`;
    window.open(url, '_blank', 'noopener');
  };

  const sendToSystem = async () => {
    const text = reportText();
    setReport(text);
    if (!note.trim()) {
      setSendError('Опишите, что произошло или что предлагаете.');
      return;
    }
    setSending(true);
    setSendError('');
    try {
      const result = await api<FeedbackCreated>('/api/feedback', {
        method: 'POST',
        body: {
          kind,
          note: note.trim(),
          report_text: text,
          page_url: window.location.href,
          user_agent: navigator.userAgent,
          client_errors: recentErrors(),
          server_errors: prettyServerErrors(server) ?? null,
        },
      });
      setSentId(result.id);
    } catch (err) {
      setSendError(err instanceof Error ? err.message : 'Не удалось отправить обращение');
    } finally {
      setSending(false);
    }
  };

  const clearAll = async () => {
    clearErrors();
    refreshCount();
    setNote('');
    setServer(undefined);
    setSentId(null);
    setSendError('');
    build();
    try {
      await api('/api/admin/diagnostics/clear', { method: 'POST' });
    } catch {
      // Не администратор — серверный журнал трогать нельзя, и это нормально.
    }
  };

  return (
    <>
      <button
        type="button"
        className="report-fab"
        onClick={() => setOpen(true)}
        title="Сообщить разработчику: ошибка или предложение"
      >
        {count > 0 ? `Ошибки: ${count}` : 'Ошибка / предложение'}
      </button>

      {open && (
        <div className="report-backdrop" role="dialog" aria-modal="true"
             aria-label="Обращение к разработчику">
          <div className="report-panel">
            <h2>Сообщить разработчику</h2>
            <p className="report-lead">
              Опишите ошибку, предложение или вопрос. Отчёт можно{' '}
              <strong>сохранить в системе</strong> — он останется на сервере вуза
              и будет доступен администратору; наружу ничего не уходит.
              Можно также скопировать текст, отправить письмом или создать задачу.
            </p>

            <label className="report-field">
              Тип обращения
              <select
                value={kind}
                onChange={(event) => {
                  setKind(event.target.value as FeedbackKind);
                  setSentId(null);
                }}
              >
                {KIND_OPTIONS.map((option) => (
                  <option key={option.value} value={option.value}>{option.label}</option>
                ))}
              </select>
            </label>

            <label className="report-field">
              Что вы делали / что предлагаете
              <textarea
                value={note}
                onChange={(event) => {
                  setNote(event.target.value);
                  setSentId(null);
                }}
                rows={3}
                placeholder="Например: нажимал «Сохранить» в карточке проекта, после этого страница стала пустой. Или: хочу фильтр по руководителю в списке проектов."
              />
            </label>

            <label className="report-field">
              Собранный отчёт
              <textarea value={report} readOnly rows={12} />
            </label>

            {sentId && (
              <p className="report-ok">
                Обращение сохранено в системе. Номер: <span className="mono">{sentId}</span>.
                Администратор увидит его в разделе «Администрирование → Обращения».
              </p>
            )}
            {!authenticated && (
              <p className="report-hint">
                Сохранение в системе доступно после входа. На экране входа
                скопируйте отчёт или отправьте его письмом.
              </p>
            )}
            {sendError && <p className="report-error">{sendError}</p>}

            <div className="report-actions">
              <button
                type="button"
                className="report-send"
                onClick={sendToSystem}
                disabled={sending || !!sentId || !authenticated}
              >
                {sending ? 'Отправка…' : sentId ? 'Отправлено' : 'Отправить в систему'}
              </button>
              <button type="button" onClick={copy}>
                {copied ? 'Скопировано' : 'Скопировать'}
              </button>
              <button type="button" onClick={openMail}>Отправить письмом</button>
              <button type="button" onClick={issueLink}>Создать задачу</button>
              <button type="button" className="report-danger" onClick={clearAll}>
                Очистить
              </button>
              <button type="button" onClick={() => setOpen(false)}>Закрыть</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}

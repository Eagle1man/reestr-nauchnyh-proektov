/**
 * Карточка экспертизы: назначенный эксперт подтверждает отсутствие конфликта
 * и заполняет четыре обязательных блока заключения (п.4.1 п.4, п.7.1).
 *
 * После фиксации заключение неизменяемо; исправление оформляется новой
 * версией уполномоченным лицом. Поэтому форма исчезает и показывается история.
 */
import { FormEvent, useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api, Review } from '../api';
import { Alert, Badge, ErrorAlert, Field, Spinner } from '../components/ui';
import { fmtDateTime } from '../format';

const RECOMMENDATIONS: Record<string, string> = {
  support: 'Поддержать',
  support_with_conditions: 'Поддержать с условиями',
  revise: 'Направить на доработку',
  not_support: 'Не поддерживать',
};

const STAGES: Record<string, string> = {
  preliminary: 'Предварительная',
  final: 'Итоговая',
  publication: 'Публикационная',
};

const EMPTY_FORM = {
  block_goal_fit: '',
  block_method_data: '',
  block_result_quality: '',
  block_risks_limits: '',
  recommendation: 'support',
  verdict_text: '',
};

export default function ReviewDetailPage() {
  const { id = '' } = useParams();
  const [review, setReview] = useState<Review | null>(null);
  const [form, setForm] = useState(EMPTY_FORM);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState('');

  const load = useCallback(() => {
    void api<Review>(`/api/reviews/${id}`).then(setReview).catch(setError);
  }, [id]);

  useEffect(load, [load]);

  async function declare(noConflict: boolean) {
    if (!noConflict && !note.trim()) {
      setError(new Error('При самоотводе обязательно напишите причину'));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await api<Review>(`/api/reviews/${id}/conflict`, {
        method: 'POST', body: { no_conflict: noConflict, note: note.trim() || null },
      });
      setReview(result);
      setNotice(noConflict
        ? 'Отсутствие конфликта интересов подтверждено'
        : 'Самоотвод зарегистрирован; заключение не принимается');
      setNote('');
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    const blocks = [
      form.block_goal_fit, form.block_method_data,
      form.block_result_quality, form.block_risks_limits,
    ];
    if (blocks.some((value) => value.trim().length < 3)) {
      setError(new Error('Заполните все четыре блока заключения — не короче 3 символов'));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = await api<Review>(`/api/reviews/${id}/conclusion`, {
        method: 'POST',
        body: {
          ...form,
          verdict_text: form.verdict_text.trim() || null,
        },
      });
      setReview(result);
      setNotice('Заключение зафиксировано. После фиксации оно не редактируется.');
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  if (error && !review) return <ErrorAlert error={error} />;
  if (!review) return <Spinner text="Загрузка экспертизы…" />;

  const isExpert = review.my_access === 'expert';
  const finalized = Boolean(review.finalized_at);
  const recused = Boolean(review.recused_at);
  const declared = review.expert_declared_no_conflict === 1;

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Экспертиза {review.project_code ?? review.project_id}</h1>
          <p>
            {review.project_title ?? 'Проект'} · {STAGES[review.stage] ?? review.stage}
            {' '}· эксперт: {review.expert_name ?? 'не назначен'}
          </p>
        </div>
        <Link className="btn btn--secondary" to={`/projects/${review.project_id}`}>
          К проекту
        </Link>
      </div>

      {notice && <Alert kind="ok">{notice}</Alert>}
      <ErrorAlert error={error} />

      <div className="card">
        <h2 className="card__title">Назначение</h2>
        <div className="grid grid--3">
          <div><strong>Срок:</strong> {review.due_at_fmt || '—'}</div>
          <div><strong>Версия:</strong> {review.version_no}</div>
          <div>
            <strong>Состояние:</strong>{' '}
            {recused ? <Badge tone="red">самоотвод</Badge>
              : finalized ? <Badge tone="green">зафиксировано</Badge>
              : <Badge tone="yellow">в работе</Badge>}
          </div>
        </div>
        {review.overdue && !finalized && (
          <Alert kind="warn">Срок заключения истёк. Сообщите секретарю о задержке.</Alert>
        )}
      </div>

      {isExpert && !finalized && !recused && !declared && (
        <div className="card">
          <h2 className="card__title">Конфликт интересов (п.4.1 п.4)</h2>
          <p className="small">
            Эксперт не должен участвовать в проекте, быть его соавтором,
            научным руководителем или куратором программы. Проверьте материалы
            проекта перед подтверждением.
          </p>
          <Field label="Комментарий" hint="Для самоотвода обязателен">
            <textarea value={note} maxLength={2000}
              onChange={(event) => setNote(event.target.value)} />
          </Field>
          <div className="btn-row">
            <button className="btn" type="button" disabled={busy}
              onClick={() => void declare(true)}>
              Подтверждаю отсутствие конфликта
            </button>
            <button className="btn btn--secondary" type="button" disabled={busy}
              onClick={() => void declare(false)}>
              Заявляю самоотвод
            </button>
          </div>
        </div>
      )}

      {recused && (
        <Alert kind="warn">
          Эксперт заявил самоотвод. Заключение не принимается; секретарь
          назначит другого эксперта.
        </Alert>
      )}

      {isExpert && declared && !finalized && !recused && (
        <form className="card" onSubmit={submit}>
          <h2 className="card__title">Краткое заключение (п.7.1)</h2>
          <p className="small muted">
            Обязательны четыре блока. Основание должно быть проверяемым:
            ссылка на карточку, результат, протокол или расчёт.
          </p>
          <Field label="1. Соответствие цели" required>
            <textarea rows={4} maxLength={4000} value={form.block_goal_fit}
              onChange={(event) => setForm({ ...form, block_goal_fit: event.target.value })}
              required />
          </Field>
          <Field label="2. Методика и данные" required>
            <textarea rows={4} maxLength={4000} value={form.block_method_data}
              onChange={(event) => setForm({ ...form, block_method_data: event.target.value })}
              required />
          </Field>
          <Field label="3. Качество результата" required>
            <textarea rows={4} maxLength={4000} value={form.block_result_quality}
              onChange={(event) => setForm({ ...form, block_result_quality: event.target.value })}
              required />
          </Field>
          <Field label="4. Риски и ограничения" required>
            <textarea rows={4} maxLength={4000} value={form.block_risks_limits}
              onChange={(event) => setForm({ ...form, block_risks_limits: event.target.value })}
              required />
          </Field>
          <Field label="Рекомендация" required>
            <select value={form.recommendation}
              onChange={(event) => setForm({ ...form, recommendation: event.target.value })}>
              {Object.entries(RECOMMENDATIONS).map(([value, title]) => (
                <option key={value} value={value}>{title}</option>
              ))}
            </select>
          </Field>
          <Field label="Итоговая формулировка" hint="Необязательно">
            <textarea rows={3} maxLength={8000} value={form.verdict_text}
              onChange={(event) => setForm({ ...form, verdict_text: event.target.value })} />
          </Field>
          <button className="btn" type="submit" disabled={busy}>
            {busy ? 'Фиксация…' : 'Зафиксировать заключение'}
          </button>
        </form>
      )}

      {!isExpert && !finalized && !recused && (
        <Alert kind="info">
          Заключение ещё не зафиксировано. Его заполняет назначенный эксперт
          после подтверждения отсутствия конфликта интересов.
        </Alert>
      )}

      {(finalized || review.blocks_filled.some((block) => block.filled)) && (
        <div className="card">
          <h2 className="card__title">
            Заключение эксперта {finalized && <Badge tone="green">зафиксировано</Badge>}
          </h2>
          <Field label="1. Соответствие цели">
            <textarea rows={3} value={review.block_goal_fit ?? ''} readOnly />
          </Field>
          <Field label="2. Методика и данные">
            <textarea rows={3} value={review.block_method_data ?? ''} readOnly />
          </Field>
          <Field label="3. Качество результата">
            <textarea rows={3} value={review.block_result_quality ?? ''} readOnly />
          </Field>
          <Field label="4. Риски и ограничения">
            <textarea rows={3} value={review.block_risks_limits ?? ''} readOnly />
          </Field>
          <p><strong>Рекомендация:</strong> {review.recommendation_title ?? '—'}</p>
          {review.verdict_text && <p><strong>Вывод:</strong> {review.verdict_text}</p>}
          {review.finalized_at && (
            <p className="small muted">Зафиксировано: {fmtDateTime(review.finalized_at)}</p>
          )}
        </div>
      )}
    </>
  );
}

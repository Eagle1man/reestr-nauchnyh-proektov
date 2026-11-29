/**
 * Показатели авторов eLIBRARY: последний снимок публикационной активности.
 *
 * Данные приходят из API 024 и хранятся в science_author_metrics. Страница
 * показывает только последний снимок по каждому AuthorID, поддерживает поиск
 * и сортировку; история остаётся в базе и доступна выгрузкой.
 */
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { api } from '../../api';
import { Alert, ErrorAlert, Field, LoadFailure, Spinner } from '../../components/ui';
import { fmtDate } from '../../format';
import type { SciElibraryAuthorsResponse } from '../../science/types';
import { READ_TIMEOUT_MS } from '../../science/useResource';
import { Metric, ScienceHead } from './ScienceHead';

const number = new Intl.NumberFormat('ru-RU');

export default function ScienceAuthorsPage() {
  const [data, setData] = useState<SciElibraryAuthorsResponse | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [q, setQ] = useState('');
  const [sort, setSort] = useState('name');
  const [order, setOrder] = useState('asc');
  const [offset, setOffset] = useState(0);
  const [attempt, setAttempt] = useState(0);
  const limit = 200;

  useEffect(() => {
    const controller = new AbortController();
    const timer = setTimeout(() => {
      const params = new URLSearchParams({
        q, sort, order, limit: String(limit), offset: String(offset),
      });
      setError(null);
      // Ожидание ограничено: зависший запрос покажет ошибку с повтором,
      // а не останется на «Загрузка показателей авторов…» (см. useResource).
      void api<SciElibraryAuthorsResponse>(
        `/api/science/elibrary-authors?${params}`,
        { timeoutMs: READ_TIMEOUT_MS, signal: controller.signal },
      )
        .then((response) => {
          if (!controller.signal.aborted) setData(response);
        })
        .catch((reason: unknown) => {
          if (!controller.signal.aborted) setError(reason);
        });
    }, q ? 300 : 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [q, sort, order, offset, attempt]);

  const pages = useMemo(() => Math.max(1, Math.ceil((data?.total ?? 0) / limit)),
                        [data?.total]);

  if (error && !data) {
    return (
      <LoadFailure error={error} onRetry={() => setAttempt((value) => value + 1)} />
    );
  }
  if (!data) return <Spinner text="Загрузка показателей авторов…" />;

  return (
    <>
      <ScienceHead
        active="authors"
        description="Публикационная активность авторов организации по данным eLIBRARY: последний снимок показателей."
      />
      {error && <ErrorAlert error={error} />}

      <div className="grid grid--4">
        <Metric value={number.format(data.summary.authors)} label="авторов с показателями" />
        <Metric value={number.format(data.summary.documents)} label="публикаций всего" />
        <Metric value={number.format(data.summary.citations)} label="цитирований всего" />
        <Metric value={number.format(data.summary.h_index_max)} label="максимальный h-index" />
      </div>

      <Alert kind="info">
        Показатели получены через API eLIBRARY (OrgID 3516). Для каждого автора
        показан последний сохранённый снимок. История значений остаётся в системе
        и не перезаписывается текущими данными.
        {data.summary.updated_at && (
          <> Последнее обновление: {fmtDate(data.summary.updated_at)}.</>
        )}
      </Alert>

      <div className="card">
        <div className="grid grid--3">
          <Field label="Поиск" hint="ФИО, AuthorID или SPIN">
            <input
              type="search"
              value={q}
              placeholder="Например: Угольницкий или 13692"
              onChange={(event) => { setQ(event.target.value); setOffset(0); }}
            />
          </Field>
          <Field label="Сортировка">
            <select value={sort} onChange={(event) => { setSort(event.target.value); setOffset(0); }}>
              <option value="name">По фамилии</option>
              <option value="documents">По публикациям</option>
              <option value="citations">По цитированиям</option>
              <option value="h_index">По h-index</option>
              <option value="collected_at">По дате снимка</option>
            </select>
          </Field>
          <Field label="Направление сортировки">
            <select value={order} onChange={(event) => { setOrder(event.target.value); setOffset(0); }}>
              <option value="asc">По возрастанию</option>
              <option value="desc">По убыванию</option>
            </select>
          </Field>
        </div>
      </div>

      <div className="card table-wrap">
        <table>
          <thead>
            <tr>
              <th>Автор</th>
              <th>Идентификаторы</th>
              <th>Публикации</th>
              <th>Цитирования</th>
              <th>h-index</th>
              <th>Снимок</th>
              <th>Профиль</th>
            </tr>
          </thead>
          <tbody>
            {data.items.map((author) => (
              <tr key={author.author_id}>
                <td>
                  {author.person_id ? (
                    <Link to={`/science/participants/${author.person_id}`}>{author.name}</Link>
                  ) : (
                    author.name
                  )}
                </td>
                <td className="small">
                  <div><span className="mono">AuthorID {author.author_id}</span></div>
                  {author.spin && <div className="muted">SPIN {author.spin}</div>}
                </td>
                <td className="nowrap">{number.format(author.documents)}</td>
                <td className="nowrap">{number.format(author.citations)}</td>
                <td className="nowrap">{number.format(author.h_index)}</td>
                <td className="nowrap small">{fmtDate(author.collected_at)}</td>
                <td className="nowrap">
                  <a href={author.profile_url} target="_blank" rel="noreferrer">eLIBRARY</a>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {data.items.length === 0 && (
          <Alert kind="warn">По заданному поиску авторы не найдены.</Alert>
        )}
      </div>

      {pages > 1 && (
        <div className="btn-row">
          <button className="btn btn--secondary" type="button"
            disabled={offset === 0}
            onClick={() => setOffset((value) => Math.max(0, value - limit))}>
            Назад
          </button>
          <span className="small muted">
            Страница {Math.floor(offset / limit) + 1} из {pages}
          </span>
          <button className="btn btn--secondary" type="button"
            disabled={offset + limit >= data.total}
            onClick={() => setOffset((value) => value + limit)}>
            Далее
          </button>
        </div>
      )}
    </>
  );
}

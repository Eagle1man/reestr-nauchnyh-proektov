/**
 * Публикации: список с фильтрами и показателями.
 *
 * Показатели показываются вместе со знаменателями (A-02): отдельно принятые и
 * направленные рукописи, отдельно работы без аннотации, отдельно неоценённые.
 * Числа считаются по уникальным работам, поэтому второй соавтор или второй
 * проект не увеличивают университетский итог (D-06, A-01).
 *
 * СПИСОК ПОСТРАНИЧНЫЙ. Раньше экран забирал все 2486 работ одним ответом
 * (~2 МБ) и рисовал 2486 строк: на слабом канале и слабой машине это
 * выглядело как зависшая страница. Теперь сервер отдаёт страницу по 50
 * записей, показатели по-прежнему считаются по всем работам, а поиск уходит
 * после паузы, а не на каждую букву.
 */
import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { Alert, Field, LoadFailure, Spinner } from '../../components/ui';
import type { SciListResponse } from '../../science/types';
import { AC01_REQUIRED, TYPE_TITLES } from '../../science/types';
import {
  EMPTY_FILTERS, PAGE_SIZE, SEARCH_DEBOUNCE_MS, filtersFromParams, lastPage,
  pageFromParams, publicationsPath, withFilter, withPage,
} from '../../science/listQuery';
import { useResource } from '../../science/useResource';
import { Metric, ScienceHead } from './ScienceHead';

export default function SciencePublicationsPage() {
  const [params, setParams] = useSearchParams();
  const page = pageFromParams(params);
  const filters = filtersFromParams(params);
  const urlQ = filters.q;

  // Поле поиска живёт отдельно от адреса: пока человек печатает, запрос
  // не уходит на каждый символ.
  const [search, setSearch] = useState(urlQ);
  const pushedQuery = useRef(urlQ);

  function applyFilter(key: keyof typeof EMPTY_FILTERS, value: string) {
    setParams(withFilter(params, key, value), { replace: true });
  }

  function setPage(nextPage: number) {
    setParams(withPage(params, nextPage), { replace: true });
  }

  // Адрес изменили извне (назад/вперёд, сброс фильтров) — подхватить в поле.
  useEffect(() => {
    if (urlQ === pushedQuery.current) return;
    pushedQuery.current = urlQ;
    setSearch(urlQ);
  }, [urlQ]);

  // Поиск с паузой: запрос уходит после последнего символа, а не на каждый.
  useEffect(() => {
    if (search === urlQ) return;
    const timer = setTimeout(() => {
      pushedQuery.current = search;
      setParams(withFilter(params, 'q', search), { replace: true });
    }, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [search, urlQ, params, setParams]);

  // Адрес запроса — единственная зависимость загрузки: фильтры и страница уже
  // в нём, поэтому отдельный список зависимостей не разойдётся с экраном.
  const { data, error, loading, reload } = useResource<SciListResponse>(
    publicationsPath(filters, page),
  );

  const pages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;

  // Фильтр мог сократить список, пока открыта дальняя страница: вернуться на
  // последнюю существующую, иначе человек увидит пустую таблицу.
  useEffect(() => {
    if (!data || data.total === 0) return;
    const last = lastPage(data.total);
    if (page > last) setPage(last);
  }, [data, page]);   // eslint-disable-line react-hooks/exhaustive-deps

  // Отказ загрузки — явный экран с кнопкой повтора, а не вечное «Загрузка…»:
  // именно так выглядел неоткрывающийся раздел, пока ожидание не ограничено.
  if (error) return <LoadFailure error={error} onRetry={reload} />;
  if (!data) return <Spinner text="Загрузка публикаций…" />;

  const stats = data.stats;
  const shownFrom = data.items.length ? page * PAGE_SIZE + 1 : 0;
  const shownTo = page * PAGE_SIZE + data.items.length;
  return (
    <>
      <ScienceHead
        active="publications"
        notice={data.demo_notice}
        description="Уникальные работы с их стадией, происхождением записи и тематической оценкой."
      />

      {loading && <p className="small muted" role="status">Обновляем список…</p>}

      <div className="grid grid--4">
        <Metric value={stats.published} label="опубликовано работ" />
        <Metric value={stats.accepted} label="принято рукописей (отдельно)" />
        <Metric value={stats.submitted} label="направлено (отдельно)" />
        <Metric value={stats.unique_works_total} label="всего уникальных работ" />
        <Metric value={stats.authors_total} label="авторов с работами" />
        <Metric value={stats.without_abstract} label="работ без аннотации" />
        <Metric
          value={`${stats.direct_confirmed} / ${stats.with_enough_data}`}
          label="прямая тематика / оценённых с достаточными данными"
        />
        <Metric value={stats.without_decision} label="ожидают решения эксперта" />
        <Metric value={stats.real_total} label={`реальных записей (из ${AC01_REQUIRED} по AC-01)`} />
      </div>
      <p className="small muted">
        Паспорт темы версии {stats.passport_version}. Автоматические оценки и работы
        без достаточных данных в прямой доле не участвуют (A-02). Записей-демо
        в разделе: {stats.demo_total} — они не засчитываются в критерий приёмки.
        Реальных: {stats.real_total} (eLIBRARY — {stats.elibrary_total},
        {' '}Scopus — {stats.scopus_total}).
      </p>

      <Alert kind="info">
        <strong>Реальных работ: {stats.real_total}.</strong> Загружен официальный
        XML-экспорт SIO организации 3516. Аннотации доступны у{' '}
        {stats.real_total - stats.real_without_abstract} работ; без аннотации —{' '}
        {stats.real_without_abstract}. Тематическую оценку выполняют эксперты.
        Демонстрационных работ: {stats.demo_total}, из них с решениями по
        тематике — {stats.demo_with_decisions}.
      </Alert>

      {(data.excluded_duplicates?.length ?? 0) > 0 && (
        <Alert kind="info">
          Выгрузка отдала {data.excluded_duplicates?.length} работ(ы) по два раза.
          Одна работа — одна запись (D-06), поэтому повторы не загружены, а сами
          строки показаны здесь:{' '}
          {data.excluded_duplicates?.map((item) => (
            <div key={item.kept_as}>
              «{item.source_title}» → учтена как <span className="mono">{item.kept_as}</span>
            </div>
          ))}
        </Alert>
      )}

      <div className="card">
        <h2 className="card__title">Фильтры</h2>
        <div className="grid grid--4">
          <Field label="Стадия">
            <select
              value={filters.stage}
              onChange={(event) => applyFilter('stage', event.target.value)}
            >
              <option value="">все</option>
              {data.filters?.stages.map((stage) => (
                <option key={stage.code} value={stage.code}>{stage.title}</option>
              ))}
            </select>
          </Field>
          <Field label="Тематическая категория">
            <select
              value={filters.category}
              onChange={(event) => applyFilter('category', event.target.value)}
            >
              <option value="">все</option>
              {data.filters?.categories.map((category) => (
                <option key={category.code} value={category.code}>{category.title}</option>
              ))}
            </select>
          </Field>
          <Field label="Год">
            <select
              value={filters.year}
              onChange={(event) => applyFilter('year', event.target.value)}
            >
              <option value="">все</option>
              {data.filters?.years.map((year) => (
                <option key={year} value={year}>{year}</option>
              ))}
            </select>
          </Field>
          <Field label="Происхождение записи">
            <select
              value={filters.source}
              onChange={(event) => applyFilter('source', event.target.value)}
            >
              <option value="">все</option>
              {data.filters?.sources.map((source) => (
                <option key={source.code} value={source.code}>{source.title}</option>
              ))}
            </select>
          </Field>
          <Field label="Поиск по названию, изданию, автору">
            <input
              type="search"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder="например: объяснимость"
            />
          </Field>
        </div>
        <p className="small muted">
          Найдено записей: {data.total}
          {data.items.length > 0 && ` · показаны ${shownFrom}–${shownTo}`}
        </p>
      </div>

      <div className="card table-wrap">
        <table>
          <thead>
            <tr>
              <th>Работа</th>
              <th>Издание</th>
              <th>Стадия</th>
              <th>Год</th>
              <th>Тематическая оценка</th>
            </tr>
          </thead>
          <tbody>
            {data.items.map((publication) => (
              <tr key={publication.id}>
                <td>
                  <Link to={`/science/publications/${publication.id}`}>{publication.title_ru}</Link>
                  <div className="small muted">
                    {TYPE_TITLES[publication.type] ?? publication.type}
                    {publication.doi ? ` · DOI ${publication.doi}` : ''}
                    {publication.edn ? ` · EDN ${publication.edn}` : ''}
                    {publication.scopus_eid ? ` · EID ${publication.scopus_eid}` : ''}
                  </div>
                  <div className="small muted">
                    {publication.source_kind_title}
                    {publication.needs_author && ' · авторы в источнике не указаны'}
                  </div>
                  {publication.source_kind === 'demo' && (
                    <div className="small demo-note">демо: для тематической оценки</div>
                  )}
                  <div className="small muted">
                    {publication.authors.length
                      ? publication.authors.map((author) => author.name).join(', ')
                      : '—'}
                  </div>
                </td>
                <td className="small">{publication.venue_title ?? '—'}</td>
                <td className="nowrap small">{publication.stage_title}</td>
                <td className="nowrap">{publication.year}</td>
                <td className="small">
                  {publication.category_title}
                  <div className="muted">{publication.topic_state_title}</div>
                </td>
              </tr>
            ))}
            {data.items.length === 0 && (
              <tr>
                <td colSpan={5}>
                  {loading
                    ? 'Загружаем страницу…'
                    : 'По заданным условиям публикаций нет.'}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {pages > 1 && (
        <div className="btn-row">
          <button
            className="btn btn--secondary"
            type="button"
            disabled={page === 0}
            onClick={() => setPage(page - 1)}
          >
            Назад
          </button>
          <span className="small muted">
            Страница {page + 1} из {pages}
          </span>
          <button
            className="btn btn--secondary"
            type="button"
            disabled={page + 1 >= pages}
            onClick={() => setPage(page + 1)}
          >
            Далее
          </button>
        </div>
      )}
    </>
  );
}
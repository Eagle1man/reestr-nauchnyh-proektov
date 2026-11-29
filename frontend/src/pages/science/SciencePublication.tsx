/**
 * Карточка публикации.
 *
 * Что показывается и почему именно так:
 *   стадия публикации и её даты отдельно от индексации в базах (D-04);
 *   происхождение записи и основание университетской принадлежности (D-03, D-05);
 *   аннотация целиком, чтобы эксперт принимал решение по тому же тексту, что и
 *   модель, и мог проверить фрагменты (T-05, UI-02);
 *   машинная оценка и решение эксперта рядом: правка эксперта не затирает
 *   ответ модели (T-07).
 */
import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api } from '../../api';
import { Alert, Badge, ErrorAlert, Field, LoadFailure, Spinner } from '../../components/ui';
import type {
  SciDecision, SciPassport, SciPublicationResponse, SciTopicResponse,
} from '../../science/types';
import {
  CONFIRMATION_TITLES, DEMO_WORKS_NOTE, fmtDate, TYPE_TITLES,
} from '../../science/types';
import { useResource } from '../../science/useResource';
import { ScienceHead } from './ScienceHead';

export default function SciencePublicationPage() {
  const { id } = useParams();
  const publicationResource = useResource<SciPublicationResponse>(
    `/api/science/publications/${id}`,
  );
  // Паспорт темы — единственный источник допустимых категорий и направлений:
  // список в коде разошёлся бы с утверждёнными критериями при их обновлении.
  const topicPassport = useResource<SciTopicResponse>('/api/science/topic');
  const data = publicationResource.data;
  const passport: SciPassport | null = topicPassport.data?.passport ?? null;
  // Право на тематическую оценку приходит с сервера: форма, показанная роли
  // без права, заканчивалась 403 уже после заполнения (отчёт tester07).
  const canDecideTopic = topicPassport.data?.can_decide_topic === true;
  const loadError = publicationResource.error ?? topicPassport.error;
  const [saveError, setSaveError] = useState<unknown>(null);
  const [saving, setSaving] = useState(false);
  const [form, setForm] = useState({ category: '', directions: [] as string[], explanation: '' });
  const [notice, setNotice] = useState('');

  // Форма заполняется из загруженной карточки, в том числе после сохранения:
  // повторная загрузка приносит решение вместе с ответом модели.
  useEffect(() => {
    if (!data) return;
    const topic = data.publication.topic;
    setForm({
      category: topic.category,
      directions: topic.directions,
      explanation: topic.explanation,
    });
  }, [data]);

  async function saveDecision() {
    setSaving(true);
    setSaveError(null);
    setNotice('');
    try {
      await api(`/api/science/publications/${id}/topic`, {
        method: 'POST',
        body: {
          category: form.category,
          directions: form.directions,
          explanation: form.explanation,
        },
      });
      setNotice('Решение эксперта сохранено; машинная оценка осталась в истории.');
      publicationResource.reload();
    } catch (err) {
      setSaveError(err);
    } finally {
      setSaving(false);
    }
  }

  // Ошибка первого запроса — отдельный экран с повтором, а не вечная загрузка.
  if (loadError && !data) {
    return (
      <LoadFailure
        error={loadError}
        onRetry={() => {
          publicationResource.reload();
          topicPassport.reload();
        }}
      />
    );
  }
  if (!data) return <Spinner text="Загрузка публикации…" />;
  const publication = data.publication;
  const topic: SciDecision = publication.topic;

  return (
    <>
      <ScienceHead
        active="publications"
        notice={data.demo_notice}
        description="Карточка работы: библиография, авторство, издание и тематическая оценка."
      />

      <div className="page-head">
        <div>
          <h2>{publication.title_ru}</h2>
          {publication.title_en && <p className="muted">{publication.title_en}</p>}
          <p className="small muted">
            <span className="mono">{publication.id}</span> ·{' '}
            {TYPE_TITLES[publication.type] ?? publication.type} · {publication.year}
            {' '}· запись источника <span className="mono">{publication.source_record_id}</span>
          </p>
        </div>
      </div>

      {notice && <Alert kind="ok">{notice}</Alert>}
      {loadError && <ErrorAlert error={loadError} />}
      {saveError && <ErrorAlert error={saveError} />}

      {publication.source_notes?.map((text) => (
        <Alert key={text} kind="warn">{text}</Alert>
      ))}

      <div className="grid grid--2">
        <div className="card">
          <h2 className="card__title">Библиография и стадия</h2>
          <ul className="small">
            <li>Стадия публикации: <strong>{publication.stage_title}</strong></li>
            <li>
              Направлена: {fmtDate(publication.stage_dates.submitted)} · принята:{' '}
              {fmtDate(publication.stage_dates.accepted)} · опубликована:{' '}
              {fmtDate(publication.stage_dates.published)}
            </li>
            <li>
              Точность даты: {publication.date_precision === 'year'
                ? 'только год; дата не восстанавливается (D-07)'
                : publication.date_precision}
            </li>
            <li>DOI: <span className="mono">{publication.doi ?? 'нет данных'}</span></li>
            <li>EDN: <span className="mono">{publication.edn ?? 'нет данных'}</span></li>
            {publication.scopus_eid && (
              <li>EID Scopus: <span className="mono">{publication.scopus_eid}</span></li>
            )}
            {publication.volume && <li>Том серии: {publication.volume}</li>}
            {publication.url && (
              <li>
                Ссылка в источнике:{' '}
                <a href={publication.url} target="_blank" rel="noreferrer">{publication.url}</a>
              </li>
            )}
            <li>Источник: {publication.source_system}, загружено {fmtDate(publication.imported_at)}</li>
            <li>Происхождение записи: <strong>{publication.source_kind_title}</strong></li>
            {publication.source_kind === 'demo' && (
              <li className="demo-note">{DEMO_WORKS_NOTE}</li>
            )}
            {publication.registration && (
              <li>Регистрация программы для ЭВМ: <span className="mono">{publication.registration}</span></li>
            )}
            {publication.citations_elibrary !== undefined && (
              <li>
                Цитирований в eLIBRARY на дату выгрузки: {publication.citations_elibrary}
              </li>
            )}
            <li>
              Принадлежность университету: {publication.university_owned ? 'да' : 'нет'}
              {' '}— {publication.ownership_basis}
            </li>
          </ul>
        </div>

        <div className="card">
          <h2 className="card__title">Издание</h2>
          {data.venue ? (
            <ul className="small">
              <li>
                <Link to={`/science/venues/${data.venue.id}`}>{data.venue.title}</Link>
              </li>
              <li>ISSN: <span className="mono">{data.venue.issn ?? '—'}</span>;
                {' '}eISSN: <span className="mono">{data.venue.eissn ?? '—'}</span></li>
              <li>Издатель: {data.venue.publisher}</li>
            </ul>
          ) : <p className="small muted">Издание не определено.</p>}
        </div>
      </div>

      <div className="card">
        <h2 className="card__title">Авторы ({publication.authors.length})</h2>
        {publication.authors.length === 0 && (
          <Alert kind="warn">
            Авторы в источнике не указаны. Подставлять их значило бы выдумать
            соавторов, поэтому запись ждёт уточнения от автора или библиотеки (D-03).
          </Alert>
        )}
        <table>
          <thead>
            <tr><th>Место</th><th>Автор</th><th>Аффилиация</th><th>Подтверждение</th></tr>
          </thead>
          <tbody>
            {publication.authors.map((author) => (
              <tr key={`${publication.id}-${author.person_id}-${author.order}`}>
                <td className="nowrap">{author.order}</td>
                <td>
                  <Link to={`/science/participants/${author.person_id}`}>{author.name}</Link>
                </td>
                <td className="small">{author.affiliation}</td>
                <td className="small">
                  {CONFIRMATION_TITLES[author.confirmation]}
                  {author.confirmed_at ? `, ${fmtDate(author.confirmed_at)}` : ''}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="card">
        <h2 className="card__title">Аннотация и ключевые слова</h2>
        {publication.abstract_ru || publication.abstract_en ? (
          <>
            {publication.abstract_ru && (
              <p className="small">{publication.abstract_ru}</p>
            )}
            {publication.abstract_en && (
              <p className="small muted"><strong>Abstract:</strong> {publication.abstract_en}</p>
            )}
            {publication.keywords_ru.length > 0 && (
              <p className="small muted">
                Ключевые слова: {publication.keywords_ru.join(', ')}
              </p>
            )}
            {publication.keywords_en && publication.keywords_en.length > 0 && (
              <p className="small muted">
                <strong>Keywords:</strong> {publication.keywords_en.join(', ')}
              </p>
            )}
          </>
        ) : (
          <Alert kind="warn">
            Аннотация отсутствует, поэтому тематическая оценка не выносится по
            существу и остаётся «Недостаточно данных» (T-02). Текст можно
            добавить из разрешённого источника с указанием происхождения (I-06).
          </Alert>
        )}
      </div>

      <div className="card">
        <h2 className="card__title">Тематическая оценка</h2>
        <div className="grid grid--2">
          <div>
            <p className="small">
              <strong>Категория:</strong> {publication.category_title}
              {' · '}<strong>направления:</strong>{' '}
              {publication.direction_titles.join(', ') || 'не назначены'}
            </p>
            <p className="small">
              <strong>Состояние:</strong> {publication.topic_state_title}
              {' · '}версия критериев {topic.criteria_version}
              {' · '}модель {topic.model_version ?? '—'}
            </p>
            <p className="small"><strong>Основание:</strong> {topic.explanation}</p>
            {topic.fragments.length > 0 && (
              <div className="small">
                <strong>Проверяемые фрагменты:</strong>
                <ul>
                  {topic.fragments.map((fragment) => (
                    <li key={`${fragment.lang}-${fragment.quote}`}>
                      <q>{fragment.quote}</q> <span className="muted">({fragment.lang})</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {topic.expert_note && (
              <p className="small muted">{topic.expert_note}</p>
            )}
          </div>
          <div>
            {topic.machine && (
              <div>
                <p className="small"><strong>Ответ модели (сохранён):</strong></p>
                <p className="small muted">
                  {topic.machine.category} · {topic.machine.explanation}
                </p>
              </div>
            )}
            <p className="small muted">
              Решение эксперта: {fmtDate(topic.expert_at)}
              {topic.expert_at ? '' : ' — не подтверждено'}
            </p>
          </div>
        </div>
      </div>

      {topic.expert_at && (
        <div className="card" style={{ borderLeft: '4px solid var(--c-success)' }}>
          <h2 className="card__title">
            Решение эксперта (сохранено) <Badge tone="green">экспертное решение</Badge>
          </h2>
          <div className="grid grid--2">
            <div>
              <p className="small">
                <strong>Категория:</strong> {publication.category_title}
              </p>
              <p className="small">
                <strong>Направления:</strong>{' '}
                {publication.direction_titles.join(', ') || 'не назначены'}
              </p>
              <p className="small"><strong>Основание:</strong> {topic.explanation}</p>
            </div>
            <div>
              <p className="small muted">
                Принято: {fmtDate(topic.expert_at)}
                {topic.expert_name ? ` · ${topic.expert_name}` : ''}
              </p>
              <p className="small muted">
                Ответ модели сохранён отдельно и решением эксперта не затирается.
              </p>
            </div>
          </div>
        </div>
      )}

      {canDecideTopic ? (
        <div className="card">
          <h2 className="card__title">Решение эксперта</h2>
          <p className="small muted">
            Категория и направления берутся только из паспорта темы; решение без
            основания не принимается (T-03, T-06).
          </p>
          <div className="grid grid--2">
            <Field label="Категория" required>
              <select
                value={form.category}
                onChange={(event) => setForm({ ...form, category: event.target.value })}
              >
                {passport?.categories.map((category) => (
                  <option key={category.code} value={category.code}>{category.title}</option>
                ))}
              </select>
            </Field>
            <Field label="Направления" hint="Ctrl для выбора нескольких">
              <select
                multiple
                size={4}
                value={form.directions}
                onChange={(event) => setForm({
                  ...form,
                  directions: [...event.target.selectedOptions].map((option) => option.value),
                })}
              >
                {passport?.directions.map((direction) => (
                  <option key={direction.code} value={direction.code}>{direction.title}</option>
                ))}
              </select>
            </Field>
          </div>
          <Field label="Основание решения" required>
            <textarea
              rows={3}
              value={form.explanation}
              onChange={(event) => setForm({ ...form, explanation: event.target.value })}
            />
          </Field>
          <button
            type="button"
            className="btn"
            disabled={saving || !form.explanation.trim()}
            onClick={() => void saveDecision()}
          >
            {saving ? 'Сохраняем…' : 'Сохранить решение'}
          </button>
        </div>
      ) : (
        <div className="card">
          <h2 className="card__title">Решение эксперта</h2>
          <Alert kind="info">
            Тематическую оценку меняет эксперт, секретарь, научный совет,
            проректор или ректор. Ваша роль может просматривать сохранённое
            решение, но не менять его.
          </Alert>
        </div>
      )}
    </>
  );
}
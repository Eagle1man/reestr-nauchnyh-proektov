/** M3: каталог журналов, поиск, карточки provenance и сравнение 2–4 журналов. */
import { FormEvent, useCallback, useEffect, useState } from 'react';
import {
  JournalComparison,
  JournalComparisonCell,
  JournalDetail,
  JournalFilters,
  JournalIndexingCell,
  JournalResolution,
  JournalSearchParams,
  JournalSummary,
  FinanceQuote,
  PublicationAnalyticsReport,
  RankResponse,
  RequirementSet,
  compliance,
  download,
  journals,
  publicationReports,
} from '../api';
import { useAuth } from '../auth';
import { Alert, Badge, Empty, ErrorAlert, Field, Spinner, Tabs } from '../components/ui';
import { fmtDate, fmtDateTime } from '../format';

const STATUS_TITLES: Record<string, string> = {
  confirmed: 'подтверждено ≥2 источниками',
  single_source: 'только 1 источник',
  stale: 'устарело',
  conflict: 'конфликт источников',
  missing: 'нет данных',
  signals: 'есть сигналы',
};
const STATUS_TONES: Record<string, string> = {
  confirmed: 'green', single_source: 'accent', stale: 'yellow', conflict: 'red',
  missing: 'neutral', signals: 'yellow',
};
const BADGE_TITLES: Record<string, string> = {
  conflict: 'Конфликт источников', stale: 'Есть устаревшие данные',
  indexing_confirmed_2_sources: 'Индексация подтверждена ≥2 источниками',
  indexing_single_source: 'Индексация только из 1 источника', risk_signals: 'Есть риск-сигналы',
};

const APC_REASON_TITLES: Record<string, string> = {
  apc_conversion_unavailable: 'нет ставки APC или курса',
  missing_rate: 'нет курса валюты',
  stale_rate: 'устаревший курс',
  conflict_rate: 'конфликт курсов',
  unsupported_currency: 'валюта не поддерживается',
  manual_discount_condition: 'ручное условие waiver/agreement',
  grant_not_found: 'грант не найден или архивирован',
  journal_not_found: 'журнал не найден',
};

function safeHref(url: string | null | undefined): string | undefined {
  if (!url) return undefined;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : undefined;
  } catch {
    return undefined;
  }
}

function formatValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return 'нет данных';
  if (typeof value === 'boolean') return value ? 'да' : 'нет';
  if (typeof value === 'number') return Number.isFinite(value) ? value.toLocaleString('ru-RU') : String(value);
  if (Array.isArray(value)) return value.map(formatValue).join(', ');
  if (typeof value === 'object') {
    const record = value as Record<string, unknown>;
    if (record.charge && typeof record.charge === 'object') return formatValue(record.charge);
    if ('value' in record && ('currency' in record || Object.keys(record).length <= 3)) {
      return `${formatValue(record.value)}${record.currency ? ` ${String(record.currency)}` : ''}`;
    }
    return Object.entries(record).map(([key, item]) => `${key}: ${formatValue(item)}`).join('; ');
  }
  return String(value);
}

function StatusBadge({ status }: { status: string }) {
  return <Badge tone={STATUS_TONES[status] ?? 'neutral'}>{STATUS_TITLES[status] ?? status}</Badge>;
}

function Evidence({ resolution }: { resolution: JournalResolution | JournalIndexingCell | JournalComparisonCell }) {
  const claims = 'claims' in resolution ? resolution.claims ?? [] : [];
  if (!claims.length && !resolution.claim_id) return null;
  return (
    <details className="small">
      <summary>Источники и даты</summary>
      <ul>
        {claims.map((claim) => (
          <li key={claim.id}>
            {claim.source_title}{' '}
            {safeHref(claim.url) && <a href={safeHref(claim.url)} target="_blank" rel="noreferrer">источник</a>}
            {' — '}{fmtDate(claim.retrieved_at)}
            {claim.freshness === 'stale' && ' (устарело)'}
          </li>
        ))}
      </ul>
    </details>
  );
}

function ResolutionView({ resolution, label }: { resolution?: JournalResolution; label?: string }) {
  if (!resolution) return <span className="muted">нет данных</span>;
  return (
    <div>
      {label && <strong>{label}: </strong>}
      <span>{formatValue(resolution.value)}</span>{' '}
      <StatusBadge status={resolution.status} />
      {resolution.source_title && (
        <div className="small muted">
          {resolution.source_title}
          {safeHref(resolution.url) && <> · <a href={safeHref(resolution.url)} target="_blank" rel="noreferrer">источник</a></>}
          {resolution.retrieved_at && <> · {fmtDate(resolution.retrieved_at)}</>}
        </div>
      )}
      {resolution.conflict && <Evidence resolution={resolution} />}
    </div>
  );
}

function IndexingTable({ items }: { items: JournalIndexingCell[] }) {
  return (
    <div className="table-wrap">
      <table>
        <thead><tr><th>Система</th><th>Показатель</th><th>Статус</th><th>Источники</th></tr></thead>
        <tbody>
          {items.map((item) => (
            <tr key={item.key}>
              <td className="nowrap"><strong>{item.title}</strong></td>
              <td>{formatValue(item.value)}</td>
              <td><StatusBadge status={item.status} /></td>
              <td className="small">
                {item.source_count || '—'}
                <Evidence resolution={item} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function JournalsPage() {
  const { hasRole } = useAuth();
  const canViewAnalytics = hasRole('secretary', 'prorector', 'rector', 'council', 'sysadmin');
  const [tab, setTab] = useState('search');
  const [filters, setFilters] = useState<JournalFilters | null>(null);
  const [items, setItems] = useState<JournalSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState('');
  const [analytics, setAnalytics] = useState<PublicationAnalyticsReport | null>(null);
  const [analyticsError, setAnalyticsError] = useState<unknown>(null);
  const [analyticsBusy, setAnalyticsBusy] = useState<'csv' | 'xlsx' | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [comparison, setComparison] = useState<JournalComparison | null>(null);
  const [comparing, setComparing] = useState(false);
  const [termExpansion, setTermExpansion] = useState<{ groups: { token: string; variants: string[]; translated: boolean }[]; dictionary_version: string } | null>(null);
  const [form, setForm] = useState({
    q: '', vak_code: '', asjc: '', quartile: '', oa: false, maxApc: '',
    currency: 'EUR', maxReview: '', country: '', language: '', sort: 'title',
    expand_terms: false,
  });

  const search = useCallback(async (params: JournalSearchParams = {}) => {
    setLoading(true); setError(null);
    try {
      const data = await journals.list(params);
      setItems(data.items); setTotal(data.total);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void journals.filters().then(setFilters).catch(setError);
    void search();
  }, [search]);

  useEffect(() => {
    if (!canViewAnalytics) return;
    void publicationReports.analytics().then(setAnalytics).catch(setAnalyticsError);
  }, [canViewAnalytics]);

  async function exportAnalytics(format: 'csv' | 'xlsx') {
    setAnalyticsBusy(format);
    setAnalyticsError(null);
    try {
      await download(
        `/api/publication-cycle/reports/analytics/export?format=${format}`,
        `publication-analytics.${format}`,
      );
    } catch (err) {
      setAnalyticsError(err);
    } finally {
      setAnalyticsBusy(null);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    const params: JournalSearchParams = { sort: form.sort };
    for (const key of ['q', 'vak_code', 'asjc', 'quartile', 'country', 'language'] as const) {
      if (form[key]) params[key] = form[key];
    }
    if (form.oa) params.oa = true;
    if (form.maxApc !== '') params.max_apc = Number(form.maxApc);
    if (form.maxApc !== '' || form.sort === 'apc') params.apc_currency = form.currency;
    if (form.maxReview !== '') params.max_review_days = Number(form.maxReview);
    if (form.expand_terms) params.expand_terms = true;
    if (form.expand_terms && form.q.trim()) {
      void journals.terms(form.q).then(setTermExpansion).catch(setError);
    } else {
      setTermExpansion(null);
    }
    void search(params);
  }

  function toggle(id: string) {
    setSelected((current) => current.includes(id)
      ? current.filter((item) => item !== id)
      : current.length < 4 ? [...current, id] : current);
    if (!selected.includes(id) && selected.length >= 4) setNotice('Можно сравнить не более 4 журналов.');
  }

  async function compare() {
    if (selected.length < 2) return;
    setComparing(true); setError(null);
    try {
      setComparison(await journals.compare(selected));
      setTab('compare');
    } catch (err) {
      setError(err);
    } finally {
      setComparing(false);
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Каталог журналов</h1>
          <p>Проверяемые показатели, поиск по тематике и сравнение без единого рейтинга.</p>
        </div>
        {selected.length > 0 && (
          <button className="btn" type="button" disabled={selected.length < 2 || comparing}
            onClick={() => void compare()}>
            Сравнить выбранные ({selected.length})
          </button>
        )}
      </div>
      <Alert kind="info">
        Индексация, APC, OA и сроки показываются только из claims со источником и датой.
        «Нет данных» не заменяются оценкой. Конфликт и устаревание отображаются явно.
      </Alert>
      {notice && <Alert kind="warn">{notice}</Alert>}
      <ErrorAlert error={error} />
      {canViewAnalytics && (
        <div className="card">
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center',
            gap: 8, flexWrap: 'wrap' }}>
            <h2 className="card__title" style={{ margin: 0 }}>Аналитика публикаций</h2>
            <div style={{ display: 'flex', gap: 8 }}>
              <button className="btn btn--secondary btn--sm" type="button"
                disabled={!!analyticsBusy}
                onClick={() => void exportAnalytics('csv')}>
                {analyticsBusy === 'csv' ? 'Готовим CSV…' : 'Выгрузить CSV'}
              </button>
              <button className="btn btn--secondary btn--sm" type="button"
                disabled={!!analyticsBusy}
                onClick={() => void exportAnalytics('xlsx')}>
                {analyticsBusy === 'xlsx' ? 'Готовим XLSX…' : 'Выгрузить XLSX'}
              </button>
            </div>
          </div>
          {analyticsError ? <ErrorAlert error={analyticsError} /> : null}
          {!analytics && !analyticsError && <Spinner text="Загрузка аналитики публикаций…" />}
          {analytics && (
            <>
              <div className="grid grid--4">
                <div className="stat">
                  <strong>{analytics.total_manuscripts.toLocaleString('ru-RU')}</strong>
                  <span>рукописей всего</span>
                </div>
                <div className="stat">
                  <strong>{analytics.compliance.passed.toLocaleString('ru-RU')}</strong>
                  <span>прошли compliance
                    {analytics.compliance.ready_share_of_total != null
                      ? ` (${Math.round(analytics.compliance.ready_share_of_total * 100)}%)`
                      : ''}
                  </span>
                </div>
                <div className="stat">
                  <strong>{analytics.apc.total_net_rub.toLocaleString('ru-RU')}</strong>
                  <span>APC оценено, RUB</span>
                </div>
                <div className="stat">
                  <strong>{analytics.provenance.claims_backed_indexing.toLocaleString('ru-RU')}</strong>
                  <span>индексаций с claims</span>
                </div>
              </div>
              <p className="small muted">
                На {fmtDateTime(analytics.as_of)}. Без отчёта compliance:{' '}
                {analytics.compliance.no_report}. APC неизвестно:{' '}
                {analytics.apc.unknown}
                {Object.keys(analytics.apc.reasons).length > 0 && (
                  <> ({Object.entries(analytics.apc.reasons)
                    .map(([key, count]) => `${APC_REASON_TITLES[key] ?? key} — ${count}`)
                    .join('; ')})</>
                )}
                . С DOI: {analytics.provenance.with_doi}, с журналом: {analytics.provenance.with_journal},
                с версией: {analytics.provenance.with_version}. {analytics.note}
              </p>
            </>
          )}
        </div>
      )}
      <Tabs tabs={[{ key: 'search', label: 'Поиск и фильтры' }, { key: 'compare', label: 'Сравнение' }]}
        active={tab} onChange={setTab} />

      {tab === 'search' && (
        <>
          <form className="card" onSubmit={submit}>
            <h2 className="card__title">Поиск</h2>
            <div className="grid grid--3">
              <Field label="Название, ключевые слова, тематика">
                <input value={form.q} onChange={(e) => setForm({ ...form, q: e.target.value })}
                  placeholder="экономика, management, право" />
              </Field>
              <Field label="Шифр ВАК">
                <select value={form.vak_code} onChange={(e) => setForm({ ...form, vak_code: e.target.value })}>
                  <option value="">Любой</option>
                  {filters?.vak_codes.map((item) => <option key={item.code} value={item.code}>{item.code} — {item.label}</option>)}
                </select>
              </Field>
              <Field label="ASJC">
                <select value={form.asjc} onChange={(e) => setForm({ ...form, asjc: e.target.value })}>
                  <option value="">Любой</option>
                  {filters?.asjc_codes.map((item) => <option key={item.code} value={item.code}>{item.code} — {item.label}</option>)}
                </select>
              </Field>
              <Field label="Квартиль">
                <select value={form.quartile} onChange={(e) => setForm({ ...form, quartile: e.target.value })}>
                  <option value="">Любой</option>
                  {filters?.quartiles.map((item) => <option key={item} value={item}>{item}</option>)}
                </select>
              </Field>
              <Field label="Страна">
                <select value={form.country} onChange={(e) => setForm({ ...form, country: e.target.value })}>
                  <option value="">Любая</option>
                  {filters?.countries.map((item) => <option key={item} value={item}>{item}</option>)}
                </select>
              </Field>
              <Field label="Язык">
                <select value={form.language} onChange={(e) => setForm({ ...form, language: e.target.value })}>
                  <option value="">Любой</option>
                  {Array.from(new Set(filters?.languages.flatMap((item) => item.split(';').map((part) => part.trim())) ?? [])).map((item) => (
                    <option key={item} value={item}>{item}</option>
                  ))}
                </select>
              </Field>
              <Field label="APC не более">
                <input type="number" min={0} step="0.01" value={form.maxApc}
                  onChange={(e) => setForm({ ...form, maxApc: e.target.value })} />
              </Field>
              <Field label="Валюта APC" hint="Сравнение только в одной валюте; конвертация по ЦБ — в карточке">
                <select value={form.currency} onChange={(e) => setForm({ ...form, currency: e.target.value })}>
                  {(filters?.currencies.length ? filters.currencies : ['EUR', 'USD', 'RUB']).map((item) => (
                    <option key={item} value={item}>{item}</option>
                  ))}
                </select>
              </Field>
              <Field label="Решение не более, дней">
                <input type="number" min={0} value={form.maxReview}
                  onChange={(e) => setForm({ ...form, maxReview: e.target.value })} />
              </Field>
            </div>
            <label className="checkbox">
              <input type="checkbox" checked={form.oa} onChange={(e) => setForm({ ...form, oa: e.target.checked })} />
              Только открытый доступ
            </label>
            <label className="checkbox">
              <input type="checkbox" checked={form.expand_terms}
                onChange={(e) => setForm({ ...form, expand_terms: e.target.checked })} />
              Расширять поиск ru/en по локальному словарю
            </label>
            {termExpansion && (
              <p className="small muted">
                Словарь {termExpansion.dictionary_version}: {' '}
                {termExpansion.groups.filter((group) => group.translated)
                  .map((group) => `${group.token} → ${group.variants.join(', ')}`).join('; ') || 'совпадений нет'}
              </p>
            )}
            <Field label="Сортировка" hint="Это порядок вывода, не рейтинг">
              <select value={form.sort} onChange={(e) => setForm({ ...form, sort: e.target.value })}>
                <option value="title">По названию</option>
                <option value="newest">По свежести данных</option>
                <option value="apc">По APC в выбранной валюте</option>
                <option value="review">По сроку решения</option>
              </select>
            </Field>
            <button className="btn" type="submit" disabled={loading}>Найти</button>
          </form>

          {detailId && <JournalDetails id={detailId} onClose={() => setDetailId(null)} />}

          <div className="card">
            <h2 className="card__title">Найдено: {total}</h2>
            {loading && <Spinner text="Поиск журналов…" />}
            {!loading && items.length === 0 && <Empty>Журналы по заданным условиям не найдены. Измените фильтры или загрузите официальные источники.</Empty>}
            <div className="grid grid--2">
              {items.map((item) => (
                <article className="card" key={item.id}>
                  <div className="btn-row">
                    <h3 style={{ margin: 0, flex: 1 }}>{item.title}</h3>
                    <label className="checkbox small">
                      <input type="checkbox" checked={selected.includes(item.id)} onChange={() => toggle(item.id)} />
                      сравнить
                    </label>
                  </div>
                  <div className="small muted mono">
                    {[item.issn_primary, item.issn_electronic].filter(Boolean).join(' · ') || item.id}
                  </div>
                  <p className="small">{[item.publisher, item.country, item.language].filter(Boolean).join(' · ')}</p>
                  <div className="btn-row">
                    {item.badges.map((badge) => <Badge key={badge} tone={badge === 'conflict' ? 'red' : badge === 'stale' || badge === 'risk_signals' ? 'yellow' : badge === 'indexing_confirmed_2_sources' ? 'green' : 'accent'}>
                      {BADGE_TITLES[badge] ?? badge}
                    </Badge>)}
                  </div>
                  <IndexingTable items={item.indexing} />
                  <div className="grid grid--2 small">
                    <div><strong>SJR:</strong> {item.metrics.sjr ? formatValue(item.metrics.sjr.value) : 'нет данных'}</div>
                    <div><strong>Квартиль:</strong> {item.metrics.quartile ? formatValue(item.metrics.quartile.value) : 'нет данных'}</div>
                    <div><strong>APC:</strong> {item.apc.parsed ? formatValue(item.apc.parsed) : 'нет данных'}</div>
                    <div><strong>Решение:</strong> {item.review.days !== null ? `${item.review.days.toLocaleString('ru-RU')} дн` : 'нет данных'}</div>
                  </div>
                  <button className="btn btn--secondary btn--sm" type="button" onClick={() => setDetailId(item.id)}>
                    Карточка и источники
                  </button>
                </article>
              ))}
            </div>
          </div>
        </>
      )}

      {tab === 'compare' && (
        <ComparisonView comparison={comparison} ids={selected} onSearch={() => setTab('search')} />
      )}
    </>
  );
}

function JournalDetails({ id, onClose }: { id: string; onClose: () => void }) {
  const [card, setCard] = useState<JournalDetail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [grantId, setGrantId] = useState('');
  const [finance, setFinance] = useState<FinanceQuote | null>(null);
  const [financeBusy, setFinanceBusy] = useState(false);
  const [financeError, setFinanceError] = useState<unknown>(null);
  useEffect(() => {
    setCard(null); setError(null); setFinance(null); setGrantId('');
    void journals.get(id).then(setCard).catch(setError);
  }, [id]);
  async function runFinance() {
    setFinanceBusy(true); setFinanceError(null);
    try { setFinance(await journals.financeQuote(id, grantId.trim())); }
    catch (err) { setFinanceError(err); } finally { setFinanceBusy(false); }
  }
  return (
    <section className="card">
      <div className="btn-row">
        <h2 className="card__title" style={{ flex: 1 }}>{card?.title ?? 'Карточка журнала'}</h2>
        <button className="btn btn--secondary btn--sm" type="button" onClick={onClose}>Закрыть</button>
      </div>
      <ErrorAlert error={error} />
      {!card && !error && <Spinner text="Загрузка карточки…" />}
      {card && (
        <>
          <div className="btn-row">
            {card.badges.map((badge) => <Badge key={badge} tone={badge === 'conflict' ? 'red' : badge === 'stale' || badge === 'risk_signals' ? 'yellow' : 'green'}>
              {BADGE_TITLES[badge] ?? badge}
            </Badge>)}
          </div>
          <p className="small mono">{card.identifiers.map((item) => `${item.scheme}: ${item.value}`).join(' · ')}</p>
          <h3>Матрица индексации</h3>
          <IndexingTable items={card.indexing} />
          <h3>Метрики по предметным областям</h3>
          <div className="grid grid--2">
            {Object.entries(card.metrics).map(([field, resolution]) => (
              <ResolutionView key={field} label={field} resolution={resolution} />
            ))}
            {Object.keys(card.metrics).length === 0 && <span className="muted">Нет подтверждённых метрик.</span>}
          </div>
          <h3>APC и открытый доступ</h3>
          <ResolutionView label="APC" resolution={card.apc.resolution ?? undefined} />
          {card.apc.options && card.apc.options.length > 1 && (
            <details className="small"><summary>Все варианты APC</summary>
              <ul>{card.apc.options.map((option, index) => (
                <li key={index}>{option.field}: {formatValue(option)} (claim {option.claim_id})</li>
              ))}</ul>
            </details>
          )}
          {card.apc.converted && (
            <details className="small"><summary>Конвертация APC в {card.apc.converted.to} по курсу ЦБ</summary>
              <ul>{card.apc.converted.options.map((option, index) => (
                <li key={index}>{option.field}: {option.original.value} {option.original.currency ?? '—'} → {' '}
                  {option.result.usable ? `${formatValue(option.result.value)} ${card.apc.converted?.to}` : 'нет применимого курса'}
                  {' — '}{String(option.result.reason ?? `курс ${String(option.result.rate ?? '')}, claim ${JSON.stringify(option.result.claims ?? [])}`)}</li>
              ))}</ul>
            </details>
          )}
          <div className="card">
            <h3>Финансирование APC</h3>
            <ErrorAlert error={financeError} />
            <div className="grid grid--2">
              <Field label="ID гранта/конкурса" hint="Потолок funding_max, не подтверждённый остаток">
                <input value={grantId} onChange={(e) => setGrantId(e.target.value)} placeholder="например, grant-id" />
              </Field>
              <div style={{ alignSelf: 'end' }}>
                <button className="btn btn--secondary" type="button" disabled={financeBusy} onClick={() => void runFinance()}>
                  {financeBusy ? 'Расчёт…' : 'Рассчитать'}
                </button>
              </div>
            </div>
            {finance && (
              <div className="small">
                <p><strong>{finance.decision}</strong> — {finance.reason}</p>
                <p>APC: {finance.gross_rub ?? '—'} RUB · waiver: {finance.waiver_amount_rub ?? '—'} ·
                  agreement: {finance.agreement_amount_rub ?? '—'} · итого: {finance.net_rub ?? '—'} RUB</p>
                <p>Waiver: {finance.waiver.status}, claim {finance.waiver.claim_id ?? '—'} ·
                  agreement: {finance.agreement.status}, claim {finance.agreement.claim_id ?? '—'}</p>
                {finance.grant && <p>Грант: {finance.grant.funder} — {finance.grant.title}; потолок {finance.grant.ceiling ?? '—'} RUB;
                  остаток {finance.grant_remaining_rub ?? '—'}</p>}
                <p className="muted">{finance.note}</p>
              </div>
            )}
          </div>
          <ResolutionView label="Лицензия" resolution={card.oa.license} />
          <ResolutionView label="Waiver" resolution={card.oa.waiver} />
          {card.oa.evidence && card.oa.evidence.length > 0 && (
            <details className="small"><summary>Основание статуса OA</summary>
              {card.oa.evidence.map((resolution) => <ResolutionView key={resolution.field} resolution={resolution} />)}
            </details>
          )}
          <h3>Сроки и редакционная политика</h3>
          <ResolutionView label="Срок решения" resolution={card.review.resolution ?? undefined} />
          <ResolutionView label="Процесс рецензирования" resolution={card.review.process} />
          <ResolutionView label="Публикационный цикл" resolution={card.timeline.publication_time} />
          <h3>Прозрачность</h3>
          <div className="grid grid--2">
            {Object.entries(card.transparency).map(([field, resolution]) => (
              <ResolutionView key={field} label={field} resolution={resolution} />
            ))}
            {Object.keys(card.transparency).length === 0 && <span className="muted">Нет подтверждённых сведений.</span>}
          </div>
          <h3>Риск-сигналы</h3>
          {card.risk_signals.length === 0 && <span className="muted">Подтверждённых сигналов нет. Это не гарантия отсутствия рисков.</span>}
          <ul>{card.risk_signals.map((signal, index) => (
            <li key={index}><strong>{signal.kind}</strong>: {formatValue(signal.evidence)}
              {' — '}<Badge tone={signal.status === 'hard_block_for_kpi' ? 'red' : 'yellow'}>
                {signal.status === 'hard_block_for_kpi' ? 'блок для KPI' : 'требуется ручная проверка'}
              </Badge></li>
          ))}</ul>
          <h3>Тематические классификации</h3>
          <p className="small">{card.subjects.map((subject) => `${subject.scheme} ${subject.code} — ${subject.label}`).join('; ') || 'Нет данных'}</p>
          <RequirementsPanel journalId={card.id} claims={Object.values(card.fields)
            .flatMap((field) => [
              ...(field.claim_id ? [{ id: field.claim_id, field: field.field,
                                     source: field.source_title ?? field.source_id ?? "",
                                     url: field.url }] : []),
              ...field.claims.filter((claim) => claim.id !== field.claim_id).map((claim) => ({
                id: claim.id, field: field.field, source: claim.source_title,
                url: claim.url,
              })),
            ])} />
        </>
      )}
    </section>
  );
}

function RequirementsPanel({ journalId, claims }: {
  journalId: string;
  claims: { id: string; field: string; source: string; url?: string | null }[];
}) {
  const { hasRole } = useAuth();
  const canManage = hasRole('secretary', 'prorector', 'rector', 'council', 'sysadmin');
  const [items, setItems] = useState<RequirementSet[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [version, setVersion] = useState('1');
  const [title, setTitle] = useState('');
  const [claimId, setClaimId] = useState(claims.find((claim) => claim.field === "title")?.id ?? claims[0]?.id ?? '');
  const [mode, setMode] = useState<'json' | 'yaml'>('json');
  const [rulesText, setRulesText] = useState('[\n  {"id":"words","type":"word_count_min","params":{"min":3000},"source_quote":"Verified minimum"}\n]');
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    void compliance.listRequirements(journalId).then((data) => setItems(data.items)).catch(setError);
  }, [journalId]);
  useEffect(load, [load]);
  async function create(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(null);
    try {
      const trimmed = rulesText.trim();
      const body: Record<string, unknown> = { version, title: title || null, source_claim_id: claimId };
      if (mode === 'json') body.rules = JSON.parse(trimmed);
      else body.rules_yaml = trimmed;
      await compliance.createRequirements(journalId, body);
      setTitle(''); load();
    } catch (err) { setError(err); } finally { setBusy(false); }
  }
  return <div className="card"><h3>Требования журнала</h3><ErrorAlert error={error} />
    {items.map((item) => <div key={item.id} className="card">
      <div className="btn-row"><strong>{item.title}</strong><Badge tone={item.status === 'published' ? 'green' : 'yellow'}>{item.status}</Badge></div>
      <p className="small">Версия {item.version} · правил {item.rules.length} · {item.source_title}
        {item.source_retrieved_at && <> · снапшот {fmtDate(item.source_retrieved_at)}</>}
        {item.source_url && <> · <a href={item.source_url} target="_blank" rel="noreferrer">источник</a></>}</p>
      <details className="small"><summary>Правила и цитаты</summary>
        <ul>{item.rules.map((rule) => <li key={rule.id}><strong>{rule.title}</strong>: {rule.source_quote}</li>)}</ul>
      </details>
      {canManage && item.status === 'draft' && <button className="btn btn--secondary btn--sm" type="button"
        onClick={() => void compliance.publishRequirements(item.id).then(load).catch(setError)}>Опубликовать</button>}
    </div>)}
    {canManage && <form onSubmit={create}>
      <Field label="Версия"><input value={version} onChange={(e) => setVersion(e.target.value)} required /></Field>
      <Field label="Название"><input value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
      <Field label="Source claim" required hint="Цитата в каждом правиле обязательна">
        <select value={claimId} onChange={(e) => setClaimId(e.target.value)} required>
          <option value="">Выберите claim</option>
          {claims.map((claim) => <option key={claim.id} value={claim.id}>{claim.field} · {claim.source}</option>)}
        </select>
      </Field>
      <Field label="Формат правил">
        <select value={mode} onChange={(e) => setMode(e.target.value as 'json' | 'yaml')}>
          <option value="json">JSON</option><option value="yaml">YAML</option>
        </select>
      </Field>
      <Field label="Правила JSON/YAML" hint="Каждое правило наследует источник выбранного claim">
        <textarea style={{ minHeight: 180 }} value={rulesText} onChange={(e) => setRulesText(e.target.value)} required />
      </Field>
      <button className="btn" type="submit" disabled={busy || !claimId}>Создать набор</button>
    </form>}
  </div>;
}

function ComparisonView({ comparison, ids, onSearch }: { comparison: JournalComparison | null; ids: string[]; onSearch: () => void }) {
  const [profile, setProfile] = useState('dissertation');
  const [terms, setTerms] = useState('');
  const [budget, setBudget] = useState('');
  const [rank, setRank] = useState<RankResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  async function runRank() {
    setBusy(true); setError(null);
    try {
      setRank(await journals.rank({ profile_id: profile, ids,
        terms: terms || undefined, budget_rub: budget ? Number(budget) : undefined }));
    } catch (err) { setError(err); } finally { setBusy(false); }
  }
  if (!comparison) {
    return <div className="card"><Empty>Выберите от 2 до 4 журналов в результатах поиска и нажмите «Сравнить».</Empty>
      <button className="btn btn--secondary" type="button" onClick={onSearch}>К поиску</button></div>;
  }
  return (
    <section className="card">
      <h2 className="card__title">Сравнение журналов</h2>
      <Alert kind="info">{comparison.note}</Alert>
      <ErrorAlert error={error} />
      <form className="card" onSubmit={(event) => { event.preventDefault(); void runRank(); }}>
        <h3>Объяснимое ранжирование по профилю</h3>
        <p className="small muted">Это не рейтинг журналов: результат существует только внутри выбранного профиля и показывает вклад каждого фактора.</p>
        <div className="grid grid--3">
          <Field label="Профиль">
            <select value={profile} onChange={(e) => setProfile(e.target.value)}>
              <option value="dissertation">Диссертация / ВАК</option>
              <option value="grant_q1q2">Грант Q1/Q2</option>
              <option value="fast_no_apc">Быстро и без APC</option>
            </select>
          </Field>
          <Field label="Термины профиля"><input value={terms} onChange={(e) => setTerms(e.target.value)} placeholder="экономика, право" /></Field>
          <Field label="Бюджет, RUB"><input type="number" min={0} value={budget} onChange={(e) => setBudget(e.target.value)} /></Field>
        </div>
        <button className="btn" type="submit" disabled={busy || ids.length === 0}>Рассчитать</button>
      </form>
      {rank && (
        <div className="table-wrap"><table><thead><tr><th>Журнал</th><th>Оценка</th><th>Покрытие</th><th>Факторы</th></tr></thead>
          <tbody>{rank.items.map((item) => <tr key={item.journal_id}>
            <td>{item.title}</td><td>{item.score ?? '—'}</td><td>{item.coverage}</td>
            <td><ul>{item.factors.map((factor) => <li key={factor.key}>
              {factor.key}: вес {factor.weight}, вклад {factor.contribution ?? 'неизвестно'}
              {' — '}{factor.explanation} (claim {factor.weight_claim_id})</li>)}</ul></td>
          </tr>)}</tbody></table></div>
      )}
      <div className="table-wrap">
        <table>
          <thead><tr><th>Критерий</th>{comparison.journals.map((journal) => <th key={journal.id}>{journal.title}</th>)}</tr></thead>
          <tbody>
            {comparison.criteria.map((criterion) => (
              <tr key={criterion.key}>
                <td><strong>{criterion.title}</strong></td>
                {comparison.journals.map((journal) => {
                  const cell = criterion.cells[journal.id];
                  return <td key={journal.id}>
                    {formatValue(cell.value)}{' '}<StatusBadge status={cell.status} />
                    {cell.source_count > 0 && <div className="small muted">Источников: {cell.source_count}</div>}
                    <Evidence resolution={cell} />
                  </td>;
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

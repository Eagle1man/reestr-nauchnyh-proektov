/** M2: здоровье источников, ручные запуски API и импорт официальных файлов. */
import { FormEvent, useCallback, useEffect, useMemo, useState } from 'react';
import {
  PublicationFileImport,
  PublicationSourceHealth,
  PublicationSourceRun,
  publicationSources,
} from '../api';
import { useAuth } from '../auth';
import { Alert, Badge, ErrorAlert, Field, Spinner, Tabs } from '../components/ui';
import { fmtDate } from '../format';

const HEALTH_TITLES: Record<PublicationSourceHealth['health'], string> = {
  fresh: 'Свежие данные',
  stale: 'Устарели',
  never: 'Ещё не обновлялись',
  awaiting_file: 'Ожидается официальный файл',
  error: 'Ошибка обновления',
  degraded: 'Есть ошибки',
  disabled: 'Отключён',
  not_configured: 'Не настроен',
  paused: 'Пауза: нужен курсор/ключ',
};

const HEALTH_TONES: Record<PublicationSourceHealth['health'], string> = {
  fresh: 'green',
  stale: 'yellow',
  never: 'neutral',
  awaiting_file: 'neutral',
  error: 'red',
  degraded: 'yellow',
  disabled: 'neutral',
  not_configured: 'yellow',
  paused: 'yellow',
};

const API_SOURCE_IDS = new Set(['crossref', 'openalex', 'doaj', 'unpaywall', 'ror', 'orcid', 'cbr']);
const FILE_SOURCE_IDS = new Set(['vak-list', 'scopus-sources', 'sjr', 'white-list-rcsi', 'hijacked-signals', 'wos-mjl']);

function lagText(seconds: number | null): string {
  if (seconds === null) return '—';
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))} мин назад`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} ч назад`;
  return `${Math.round(seconds / 86400)} дн назад`;
}

export default function PublicationSourcesPage() {
  const { hasRole } = useAuth();
  const canManage = hasRole('secretary', 'prorector', 'sysadmin');
  const [tab, setTab] = useState('health');
  const [sources, setSources] = useState<PublicationSourceHealth[]>([]);
  const [runs, setRuns] = useState<PublicationSourceRun[]>([]);
  const [imports, setImports] = useState<PublicationFileImport[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState('');

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [health, runData, importData] = await Promise.all([
        publicationSources.health(), publicationSources.runs(), publicationSources.imports(),
      ]);
      setSources(health.items);
      setRuns(runData.items);
      setImports(importData.items);
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const apiSources = useMemo(() => sources.filter((source) => API_SOURCE_IDS.has(source.id)), [sources]);
  const fileSources = useMemo(() => sources.filter((source) => FILE_SOURCE_IDS.has(source.id)), [sources]);

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Источники публикационного цикла</h1>
          <p>Свежесть, ошибки, снапшоты и проверяемые импорты официальных перечней.</p>
        </div>
        <button className="btn btn--secondary" type="button" disabled={loading} onClick={() => void load()}>
          Обновить
        </button>
      </div>

      <Alert kind="info">
        Любое значение сохраняется со ссылкой на источник и неизменяемый снапшот.
        Лицензионные списки Scopus/WoS и сигналы hijacked принимаются только как
        проверенные официальные файлы; автоматического обхода условий доступа нет.
      </Alert>
      {notice && <Alert kind="ok">{notice}</Alert>}
      <ErrorAlert error={error} />
      {loading && <Spinner text="Загрузка состояния источников…" />}

      {!loading && !error && (
        <>
          <Tabs
            tabs={[
              { key: 'health', label: 'Свежесть' },
              { key: 'runs', label: 'Запуски', count: runs.length },
              { key: 'imports', label: 'Файловые импорты', count: imports.length },
            ]}
            active={tab}
            onChange={setTab}
          />

          {tab === 'health' && (
            <>
              {canManage && (
                <div className="grid grid--2">
                  <ConnectorForm sources={apiSources} onDone={() => { setNotice('API-обновление завершено'); void load(); }} />
                  <FileImportForm sources={fileSources} onDone={() => { setNotice('Файловый импорт завершён'); void load(); }} />
                </div>
              )}
              <div className="card">
                <h2 className="card__title">Состояние источников ({sources.length})</h2>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Источник</th><th>Состояние</th><th>Последний успех</th>
                        <th>Лаг</th><th>HTTP / ошибки</th><th>Конфликты</th>
                      </tr>
                    </thead>
                    <tbody>
                      {sources.map((source) => (
                        <tr key={source.id}>
                          <td>
                            <strong>{source.title}</strong>
                            <div className="small muted mono">{source.id}</div>
                            {source.configuration_note && (
                              <div className="small muted">{source.configuration_note}</div>
                            )}
                          </td>
                          <td><Badge tone={HEALTH_TONES[source.health]}>{HEALTH_TITLES[source.health]}</Badge></td>
                          <td className="small nowrap">
                            {source.last_success_at ? fmtDate(source.last_success_at) : '—'}
                          </td>
                          <td className="small nowrap">{lagText(source.lag_seconds)}</td>
                          <td className="small">
                            {source.last_http_status ?? '—'}
                            {source.consecutive_errors > 0 && <div>ошибок подряд: {source.consecutive_errors}</div>}
                            {source.last_error && <div className="muted">{source.last_error}</div>}
                          </td>
                          <td className="small">{source.open_conflicts || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          )}

          {tab === 'runs' && (
            <div className="card">
              <h2 className="card__title">Последние запуски</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th>Начало</th><th>Источник</th><th>Результат</th><th>Запросы</th>
                      <th>Снапшоты</th><th>Claims</th><th>Диффы</th><th>Кто / ошибка</th></tr>
                  </thead>
                  <tbody>
                    {runs.map((run) => (
                      <tr key={run.id}>
                        <td className="small nowrap">{fmtDate(run.started_at)}</td>
                        <td className="mono small">{run.source_id}</td>
                        <td><Badge tone={run.status === 'success' ? 'green' : run.status === 'error' ? 'red' : run.status === 'paused' ? 'yellow' : 'neutral'}>
                          {run.status === 'success' ? 'успех' : run.status === 'error' ? 'ошибка' : run.status === 'skipped' ? 'пропущен' : run.status === 'paused' ? 'пауза' : 'выполняется'}
                        </Badge></td>
                        <td>{run.request_count}</td><td>{run.snapshot_count}</td>
                        <td>{run.claim_count}</td><td>{run.diff_count}</td>
                        <td className="small">
                          {run.actor_login || 'система'}
                          {run.error && <div className="muted">{run.error}</div>}
                          {Array.isArray(run.details?.notes) && run.details.notes.length > 0 && (
                            <div className="muted">{run.details.notes.join('; ')}</div>
                          )}
                        </td>
                      </tr>
                    ))}
                    {runs.length === 0 && <tr><td colSpan={8} className="muted">Запусков пока нет.</td></tr>}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {tab === 'imports' && (
            <div className="card">
              <h2 className="card__title">Импорты официальных файлов</h2>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr><th>Дата</th><th>Источник</th><th>Файл</th><th>Строки</th>
                      <th>Принято</th><th>Отклонено</th><th>Результат</th></tr>
                  </thead>
                  <tbody>
                    {imports.map((item) => (
                      <tr key={item.id}>
                        <td className="small nowrap">{fmtDate(item.imported_at)}</td>
                        <td className="mono small">{item.source_id}</td>
                        <td className="small">{item.original_filename}</td>
                        <td>{item.row_count}</td><td>{item.accepted_count}</td><td>{item.rejected_count}</td>
                        <td className="small">
                          <Badge tone={item.status === 'success' ? 'green' : item.status === 'partial' ? 'yellow' : 'red'}>
                            {item.status === 'success' ? 'успех' : item.status === 'partial' ? 'частично' : 'ошибка'}
                          </Badge>
                          {item.errors.length > 0 && (
                            <details>
                              <summary>Ошибки ({item.errors.length})</summary>
                              <ul>{item.errors.slice(0, 20).map((entry, index) => (
                                <li key={index}>Строка {entry.row}: {entry.reason}</li>
                              ))}</ul>
                            </details>
                          )}
                        </td>
                      </tr>
                    ))}
                    {imports.length === 0 && <tr><td colSpan={7} className="muted">Импортов пока нет.</td></tr>}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}
    </>
  );
}

function ConnectorForm({ sources, onDone }: {
  sources: PublicationSourceHealth[];
  onDone: () => void;
}) {
  const [sourceId, setSourceId] = useState('crossref');
  const [doi, setDoi] = useState('');
  const [issn, setIssn] = useState('');
  const [orcid, setOrcid] = useState('');
  const [query, setQuery] = useState('');
  const [currencies, setCurrencies] = useState('USD,EUR');
  const [maxPages, setMaxPages] = useState(10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<PublicationSourceRun | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true); setError(null); setResult(null);
    const body: Record<string, unknown> = { max_pages: maxPages };
    if (sourceId === 'cbr') body.currency_codes = currencies.split(',').map((value) => value.trim()).filter(Boolean);
    else if (sourceId === 'orcid') body.orcid = orcid;
    else if (sourceId === 'ror') body.query = query;
    else if (doi) body.doi = doi;
    else if (issn) body.issn = issn;
    else body.query = query;
    try {
      setResult(await publicationSources.run(sourceId, body));
      onDone();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" onSubmit={(event) => void submit(event)}>
      <h2 className="card__title">Запустить API-коннектор</h2>
      <ErrorAlert error={error} />
      <Field label="Источник" required>
        <select value={sourceId} onChange={(event) => setSourceId(event.target.value)}>
          {sources.map((source) => <option key={source.id} value={source.id}>{source.title}</option>)}
        </select>
      </Field>
      {sourceId !== 'cbr' && sourceId !== 'ror' && sourceId !== 'orcid' && (
        <div className="grid grid--2">
          <Field label="DOI" hint="Для публикации">
            <input value={doi} onChange={(event) => setDoi(event.target.value)} placeholder="10.1234/example" />
          </Field>
          <Field label="ISSN" hint="Для журнала">
            <input value={issn} onChange={(event) => setIssn(event.target.value)} placeholder="2219-0279" />
          </Field>
        </div>
      )}
      {sourceId === 'orcid' && <Field label="ORCID" required>
        <input value={orcid} onChange={(event) => setOrcid(event.target.value)} placeholder="0000-0002-1825-0097" />
      </Field>}
      {(sourceId === 'ror' || (!doi && !issn && sourceId !== 'cbr' && sourceId !== 'orcid')) && (
        <Field label="Поисковый запрос">
          <input value={query} onChange={(event) => setQuery(event.target.value)} />
        </Field>
      )}
      {sourceId === 'cbr' && <Field label="Коды валют" hint="Через запятую; пусто — все">
        <input value={currencies} onChange={(event) => setCurrencies(event.target.value)} />
      </Field>}
      <Field label="Максимум страниц">
        <input type="number" min={1} max={50} value={maxPages}
          onChange={(event) => setMaxPages(Number(event.target.value))} />
      </Field>
      <button className="btn" type="submit" disabled={busy || sources.length === 0}>
        {busy ? 'Обновление…' : 'Запустить'}
      </button>
      {result && <Alert kind="ok">
        Запросов: {result.request_count}; снапшотов: {result.snapshot_count};
        claims: {result.claim_count}; диффов: {result.diff_count}.
      </Alert>}
    </form>
  );
}

function FileImportForm({ sources, onDone }: {
  sources: PublicationSourceHealth[];
  onDone: () => void;
}) {
  const [sourceId, setSourceId] = useState('vak-list');
  const [file, setFile] = useState<File | null>(null);
  const [sourceUrl, setSourceUrl] = useState('');
  const [licenseNote, setLicenseNote] = useState('');
  const [releaseDate, setReleaseDate] = useState(new Date().toISOString().slice(0, 10));
  const [verified, setVerified] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [result, setResult] = useState<PublicationFileImport | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!file) { setError(new Error('Выберите официальный файл')); return; }
    setBusy(true); setError(null); setResult(null);
    const form = new FormData();
    form.append('file', file);
    form.append('verified', String(verified));
    form.append('source_url', sourceUrl);
    form.append('license_note', licenseNote);
    form.append('release_date', releaseDate);
    try {
      setResult(await publicationSources.upload(sourceId, form));
      onDone();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" onSubmit={(event) => void submit(event)}>
      <h2 className="card__title">Импорт официального файла</h2>
      <ErrorAlert error={error} />
      <Field label="Источник" required>
        <select value={sourceId} onChange={(event) => setSourceId(event.target.value)}>
          {sources.map((source) => <option key={source.id} value={source.id}>{source.title}</option>)}
        </select>
      </Field>
      <Field label="Файл" required hint="ВАК — XLSX; остальные перечни — CSV, сигналы hijacked также JSON/XLSX">
        <input type="file" accept=".csv,.xlsx,.json" onChange={(event) => setFile(event.target.files?.[0] ?? null)} />
      </Field>
      <Field label="Официальный URL" required>
        <input type="url" value={sourceUrl} onChange={(event) => setSourceUrl(event.target.value)}
          placeholder="https://…" required />
      </Field>
      <Field label="Лицензия / условия" required>
        <input value={licenseNote} onChange={(event) => setLicenseNote(event.target.value)}
          placeholder="Например: официальный экспорт, внутреннее использование" required />
      </Field>
      <Field label="Дата версии файла" required>
        <input type="date" value={releaseDate} onChange={(event) => setReleaseDate(event.target.value)} required />
      </Field>
      <label className="checkbox">
        <input type="checkbox" checked={verified} onChange={(event) => setVerified(event.target.checked)} />
        Файл получен из официального источника; лицензия и содержимое проверены человеком
      </label>
      <button className="btn" type="submit" disabled={busy || !verified || !file || sources.length === 0}>
        {busy ? 'Импорт…' : 'Импортировать'}
      </button>
      {result && <Alert kind={result.status === 'success' ? 'ok' : 'warn'}>
        Строк: {result.row_count}; принято: {result.accepted_count}; отклонено: {result.rejected_count}.
        {result.idempotent && ' Повторный файл: новые дубли не созданы.'}
      </Alert>}
    </form>
  );
}

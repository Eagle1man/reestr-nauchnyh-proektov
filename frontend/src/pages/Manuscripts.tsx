/** M4: жизненный цикл рукописей, версии, анонимизация и каскад отказа. */
import { FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import {
  AnonymizationReport,
  ManuscriptDetail,
  ManuscriptDiff,
  ManuscriptListItem,
  Person,
  ComplianceReport,
  RequirementSet,
  api,
  compliance,
  journals,
  manuscripts,
} from '../api';
import { useAuth } from '../auth';
import { Alert, Badge, Empty, ErrorAlert, Field, Spinner } from '../components/ui';
import { fmtDate } from '../format';

const STATUS_TONES: Record<string, string> = {
  idea: 'neutral', draft: 'accent', journal_selection: 'accent', submitted: 'accent',
  review: 'yellow', revision: 'yellow', accepted: 'green', published: 'green', indexed: 'green',
  rejected: 'red', cascade: 'yellow', withdrawn: 'neutral',
};

export default function ManuscriptsPage() {
  const { user } = useAuth();
  const [items, setItems] = useState<ManuscriptListItem[]>([]);
  const [persons, setPersons] = useState<Person[]>([]);
  const [journalItems, setJournalItems] = useState<{ id: string; title: string }[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState('');
  const [detailId, setDetailId] = useState<string | null>(null);
  const [showCreate, setShowCreate] = useState(false);
  const [title, setTitle] = useState('');
  const [abstract, setAbstract] = useState('');
  const [journalId, setJournalId] = useState('');
  const [doubleBlind, setDoubleBlind] = useState(true);
  const [authorIds, setAuthorIds] = useState<string[]>(user?.person_id ? [user.person_id] : []);
  const [creating, setCreating] = useState(false);

  const load = useCallback(async () => {
    setLoading(true); setError(null);
    try {
      const [data, personData, journalData] = await Promise.all([
        manuscripts.list({ limit: 200 }),
        api<{ items: Person[] }>('/api/persons?limit=500'),
        journals.list({ limit: 200 }),
      ]);
      setItems(data.items); setPersons(personData.items);
      setJournalItems(journalData.items.map((item) => ({ id: item.id, title: item.title })));
    } catch (err) {
      setError(err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  async function create(event: FormEvent) {
    event.preventDefault(); setCreating(true); setError(null);
    try {
      const created = await manuscripts.create({
        title, abstract: abstract || null, journal_id: journalId || null,
        double_blind: doubleBlind, authors: authorIds,
      });
      setNotice(`Создана рукопись «${created.title}». Загрузите первую версию.`);
      setTitle(''); setAbstract(''); setJournalId(''); setShowCreate(false);
      setDetailId(created.id);
      await load();
    } catch (err) {
      setError(err);
    } finally {
      setCreating(false);
    }
  }

  return (
    <>
      <div className="page-head">
        <div><h1>Публикационный цикл</h1><p>Рукописи, версии, согласование, подача и каскад после отказа.</p></div>
        <button className="btn" type="button" onClick={() => setShowCreate(!showCreate)}>Новая рукопись</button>
      </div>
      <Alert kind="info">
        Переходы выполняются только по утверждённой таблице. При подаче версия блокируется;
        для double-blind нужна обезличенная версия и согласование всех соавторов.
      </Alert>
      {notice && <Alert kind="ok">{notice}</Alert>}
      <ErrorAlert error={error} />

      {showCreate && (
        <form className="card" onSubmit={create}>
          <h2 className="card__title">Новая рукопись</h2>
          <Field label="Название" required><input value={title} onChange={(e) => setTitle(e.target.value)} required /></Field>
          <Field label="Аннотация"><textarea value={abstract} onChange={(e) => setAbstract(e.target.value)} /></Field>
          <Field label="Журнал" hint="Можно выбрать позже">
            <select value={journalId} onChange={(e) => setJournalId(e.target.value)}>
              <option value="">Не выбран</option>
              {journalItems.map((journal) => <option key={journal.id} value={journal.id}>{journal.title}</option>)}
            </select>
          </Field>
          <label className="checkbox"><input type="checkbox" checked={doubleBlind}
            onChange={(e) => setDoubleBlind(e.target.checked)} />Double-blind</label>
          <Field label="Авторы" required hint="Создатель автоматически становится корреспондирующим автором">
            <div className="grid grid--3">
              {persons.map((person) => (
                <label className="checkbox small" key={person.id}>
                  <input type="checkbox" checked={authorIds.includes(person.id)}
                    onChange={() => setAuthorIds((current) => current.includes(person.id)
                      ? current.filter((id) => id !== person.id) : [...current, person.id])} />
                  {person.full_name}
                </label>
              ))}
            </div>
          </Field>
          <button className="btn" type="submit" disabled={creating || !title.trim() || authorIds.length === 0}>
            {creating ? 'Создание…' : 'Создать'}
          </button>
        </form>
      )}

      {detailId && <ManuscriptDetails key={detailId} id={detailId} onClose={() => setDetailId(null)} onChange={() => void load()}
        journalItems={journalItems} persons={persons} />}

      <div className="card">
        <h2 className="card__title">Рукописи ({items.length})</h2>
        {loading && <Spinner text="Загрузка рукописей…" />}
        {!loading && items.length === 0 && <Empty>Рукописей пока нет. Создайте первую карточку.</Empty>}
        <div className="table-wrap">
          <table>
            <thead><tr><th>Название</th><th>Статус</th><th>Раунд</th><th>Авторы</th><th>Задачи</th><th>Обновлено</th><th /></tr></thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id}>
                  <td>{item.title}</td>
                  <td><Badge tone={STATUS_TONES[item.status] ?? 'neutral'}>{item.status_title}</Badge></td>
                  <td>{item.round}</td><td>{item.authors_count}</td><td>{item.open_tasks}</td>
                  <td className="small nowrap">{fmtDate(item.updated_at)}</td>
                  <td><button className="btn btn--secondary btn--sm" type="button"
                    onClick={() => setDetailId(item.id)}>Открыть</button></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </>
  );
}

function ManuscriptDetails({ id, onClose, onChange, journalItems, persons }: {
  id: string; onClose: () => void; onChange: () => void;
  journalItems: { id: string; title: string }[]; persons: Person[];
}) {
  const { user } = useAuth();
  const [card, setCard] = useState<ManuscriptDetail | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState('');
  const [action, setAction] = useState('');
  const [comment, setComment] = useState('');
  const [dueDate, setDueDate] = useState('');
  const [externalId, setExternalId] = useState('');
  const [doi, setDoi] = useState('');
  const [evidence, setEvidence] = useState('');
  const [busy, setBusy] = useState(false);
  const [report, setReport] = useState<AnonymizationReport | null>(null);
  const [diff, setDiff] = useState<ManuscriptDiff | null>(null);
  const [diffBaseId, setDiffBaseId] = useState('');
  const [otherVersionId, setOtherVersionId] = useState('');
  const requestSequence = useRef(0);

  useEffect(() => {
    requestSequence.current += 1;
    setCard(null); setError(null); setNotice(''); setReport(null); setDiff(null);
    setDiffBaseId(''); setOtherVersionId('');
  }, [id]);

  const reload = useCallback(async () => {
    const sequence = ++requestSequence.current;
    setError(null);
    try {
      const loaded = await manuscripts.get(id);
      if (sequence === requestSequence.current && loaded.id === id) setCard(loaded);
    } catch (err) {
      if (sequence === requestSequence.current) setError(err);
    }
  }, [id]);
  useEffect(() => { void reload(); }, [reload]);

  async function run(actionName: string, extra: Record<string, unknown> = {}) {
    const sequence = ++requestSequence.current;
    setBusy(true); setError(null);
    try {
      const updated = await manuscripts.transition(id, { action: actionName, ...extra });
      if (sequence !== requestSequence.current) return;
      setCard(updated);
      setNotice('Переход выполнен и записан в журнал.');
      setComment(''); setDueDate(''); onChange();
    } catch (err) {
      if (sequence === requestSequence.current) setError(err);
    } finally {
      if (sequence === requestSequence.current) setBusy(false);
    }
  }

  async function submitAction(event: FormEvent) {
    event.preventDefault();
    await run(action, {
      comment, due_date: dueDate || undefined, external_id: externalId || undefined,
      doi: doi || undefined, evidence: evidence || undefined,
    });
  }

  if ((!card || card.id !== id) && !error) return <section className="card"><Spinner text="Загрузка карточки…" /></section>;

  return (
    <section className="card">
      <div className="btn-row">
        <h2 className="card__title" style={{ flex: 1 }}>{card?.title ?? 'Рукопись'}</h2>
        <button className="btn btn--secondary btn--sm" type="button" onClick={onClose}>Закрыть</button>
      </div>
      <ErrorAlert error={error} />
      {notice && <Alert kind="ok">{notice}</Alert>}
      {card && (
        <>
          <div className="btn-row">
            <Badge tone={STATUS_TONES[card.status] ?? 'neutral'}>{card.status_title}</Badge>
            <span className="small muted">Раунд {card.round} · обновлено {fmtDate(card.updated_at)}</span>
          </div>
          {!card.submission_ready.ready && card.status === 'journal_selection' && (
            <Alert kind="warn">Перед подачей: {card.submission_ready.reasons.join('; ')}</Alert>
          )}

          {card.can_edit && card.allowed_actions.length > 0 && (
            <form className="card" onSubmit={submitAction}>
              <h3>Переход статуса</h3>
              <Field label="Действие" required>
                <select value={action} onChange={(e) => setAction(e.target.value)} required>
                  <option value="">Выберите</option>
                  {card.allowed_actions.map((item) => <option key={item.action} value={item.action}>
                    {item.title} → {item.to_title}</option>)}
                </select>
              </Field>
              <div className="grid grid--2">
                <Field label="Комментарий / причина"><textarea value={comment} onChange={(e) => setComment(e.target.value)} /></Field>
                <Field label="Срок (решение/ревизия)"><input type="date" value={dueDate} onChange={(e) => setDueDate(e.target.value)} /></Field>
                <Field label="Manuscript ID"><input value={externalId} onChange={(e) => setExternalId(e.target.value)} /></Field>
                <Field label="DOI"><input value={doi} onChange={(e) => setDoi(e.target.value)} /></Field>
                <Field label="Подтверждение индексации"><input value={evidence} onChange={(e) => setEvidence(e.target.value)} /></Field>
              </div>
              <button className="btn" type="submit" disabled={busy || !action}>Выполнить переход</button>
            </form>
          )}

          <MetadataEditor card={card} journals={journalItems} onSaved={async (updated) => { setCard(updated); onChange(); }} />

          <h3>Версии</h3>
          <VersionUploader id={card.id} disabled={!card.can_edit || !['idea', 'draft', 'journal_selection', 'revision', 'cascade'].includes(card.status)}
            onUploaded={async () => { await reload(); onChange(); }} />
          <div className="table-wrap">
            <table>
              <thead><tr><th>Версия</th><th>Файл</th><th>SHA-256</th><th>Анонимизация</th><th>Дата</th><th>Действия</th></tr></thead>
              <tbody>{card.versions.map((version) => (
                <tr key={version.id}>
                  <td>v{version.version_no}<div className="small muted">{version.label}</div></td>
                  <td className="small">{version.original_filename}</td>
                  <td className="mono small">{version.sha256.slice(0, 16)}…</td>
                  <td><Badge tone={version.anonymization_status === 'passed' ? 'green' : version.anonymization_status === 'failed' ? 'red' : 'neutral'}>
                    {version.anonymization_status === 'passed' ? 'пройдена' : version.anonymization_status === 'failed' ? 'есть идентификаторы' : 'не проверялась'}</Badge></td>
                  <td className="small nowrap">{fmtDate(version.created_at)}</td>
                  <td><div className="btn-row">
                    <button className="btn btn--secondary btn--sm" type="button"
                      onClick={() => void manuscripts.download(card.id, version.id).catch(setError)}>Скачать</button>
                    <button className="btn btn--secondary btn--sm" type="button"
                      disabled={version.can_anonymize === false}
                      onClick={() => void manuscripts.anonymize(card.id, version.id).then(setReport).catch(setError)}>Проверить</button>
                    <button className="btn btn--secondary btn--sm" type="button"
                      onClick={() => { setDiffBaseId(version.id); setOtherVersionId(''); void manuscripts.diff(card.id, version.id).then(setDiff).catch(setError); }}>Diff</button>
                    {version.anonymization_status !== 'not_checked' && (
                      <button className="btn btn--secondary btn--sm" type="button"
                        onClick={() => void manuscripts.download(card.id, version.id, true).catch(setError)}>Обезличенный txt</button>
                    )}
                  </div></td>
                </tr>
              ))}</tbody>
            </table>
          </div>

          {report && <section className="card"><h3>Проверка анонимизации</h3>
            <Alert kind={report.passed ? 'ok' : 'error'}>{report.passed ? 'Блокирующих идентификаторов не найдено.' : 'Найдены идентификаторы — исправьте текст и загрузите обезличенную версию.'}</Alert>
            <ul>{report.findings.map((finding, index) => <li key={index}><strong>{finding.kind}</strong>: {finding.value}
              <div className="small muted">{finding.context}</div></li>)}</ul>
          </section>}
          {diff && <section className="card"><h3>Diff версии</h3>
            <div className="btn-row">
              <select value={otherVersionId} onChange={(e) => setOtherVersionId(e.target.value)}>
                <option value="">С предыдущей версией</option>
                {card.versions.filter((version) => version.id !== diffBaseId).map((version) => (
                  <option key={version.id} value={version.id}>v{version.version_no} — {version.label}</option>
                ))}
              </select>
              <button className="btn btn--secondary btn--sm" type="button"
                onClick={() => void manuscripts.diff(card.id, diffBaseId, otherVersionId || undefined).then(setDiff).catch(setError)}>
                Сравнить
              </button>
            </div>
            <p className="small">+{diff.added_lines} / −{diff.removed_lines}{diff.truncated ? ' (вывод сокращён)' : ''}</p>
            <pre className="small" style={{ whiteSpace: 'pre-wrap', maxHeight: 320, overflow: 'auto' }}>{diff.unified_diff}</pre>
          </section>}

          <CompliancePanel manuscript={card} />

          <h3>Соавторы</h3>
          <div className="table-wrap"><table><thead><tr><th>Автор</th><th>Роль</th><th>Согласование</th><th /></tr></thead>
            <tbody>{card.authors.map((author) => <tr key={author.id}>
              <td>{author.full_name}</td><td>{author.is_corresponding ? 'корреспондирующий' : 'соавтор'}</td>
              <td><Badge tone={author.approval_status === 'approved' ? 'green' : author.approval_status === 'rejected' ? 'red' : 'yellow'}>
                {author.approval_status === 'approved' ? 'согласовано' : author.approval_status === 'rejected' ? 'отклонено' : 'ожидает'}</Badge></td>
              <td>{author.person_id === user?.person_id && author.approval_status !== 'approved'
                && card.current_version_id
                && ['idea', 'draft', 'journal_selection', 'revision', 'cascade'].includes(card.status) && (
                <button className="btn btn--sm" type="button" onClick={() => void manuscripts.approve(card.id, author.id, true).then(reload).catch(setError)}>Согласовать</button>
              )}</td>
            </tr>)}</tbody></table></div>
          {card.can_edit && ['idea', 'draft', 'journal_selection', 'revision', 'cascade'].includes(card.status) &&
            <AddAuthor manuscriptId={card.id} persons={persons} onAdded={reload} />}

          <h3>Таймеры и задачи</h3>
          <ul>{card.tasks.map((task) => <li key={task.id}>
            {task.title} — {task.due_at ? fmtDate(task.due_at) : 'без срока'}
            {task.status === 'open' && task.due_at && new Date(task.due_at) < new Date() && <Badge tone="red">просрочено</Badge>}
          </li>)}</ul>

          {card.cascade.filter((item) => item.round === card.round).length > 0 && <><h3>Каскад после отказа · раунд {card.round}</h3><ul>{card.cascade.filter((item) => item.round === card.round).map((item) => (
            <li key={item.id}>{item.status === 'done' ? '✓' : '□'} {item.title}
              {item.status === 'open' && card.can_edit && card.status === 'cascade' && (
                <button className="btn btn--secondary btn--sm" type="button" style={{ marginLeft: 8 }}
                  onClick={() => void manuscripts.completeCascade(card.id, item.id, 'Готово').then(reload).catch(setError)}>Завершить</button>
              )}</li>
          ))}</ul></>}

          <h3>Журнал событий</h3>
          <ul>{card.events.map((event) => <li key={event.id} className="small">
            {fmtDate(event.created_at)} · {event.actor_login || 'система'} · {event.action}
            {event.from_status && ` · ${event.from_status} → ${event.to_status}`}
            {event.comment && ` · ${event.comment}`}
          </li>)}</ul>
        </>
      )}
    </section>
  );
}

function CompliancePanel({ manuscript }: { manuscript: ManuscriptDetail }) {
  const [sets, setSets] = useState<RequirementSet[]>([]);
  const [setId, setSetId] = useState('');
  const [versionId, setVersionId] = useState(manuscript.current_version_id ?? '');
  const [reports, setReports] = useState<Omit<ComplianceReport, 'checks'>[]>([]);
  const [report, setReport] = useState<ComplianceReport | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const loadSequence = useRef(0);
  const reportSequence = useRef(0);
  const load = useCallback(() => {
    const sequence = ++loadSequence.current;
    if (!manuscript.journal_id) { setSets([]); return; }
    void Promise.all([
      compliance.listRequirements(manuscript.journal_id),
      compliance.listReports(manuscript.id),
    ]).then(([requirements, history]) => {
      if (sequence !== loadSequence.current) return;
      const published = requirements.items.filter((item) => item.status === 'published');
      setSets(published); setReports(history.items);
      setSetId((current) => published.some((item) => item.id === current) ? current : published[0]?.id ?? '');
    }).catch(setError);
  }, [manuscript.id, manuscript.journal_id]);
  useEffect(load, [load]);
  useEffect(() => {
    reportSequence.current += 1;
    setBusy(false); setSetId(''); setReports([]); setReport(null);
  }, [manuscript.id, manuscript.journal_id]);
  useEffect(() => {
    setVersionId((current) => manuscript.versions.some((version) => version.id === current)
      ? current : manuscript.current_version_id ?? manuscript.versions[0]?.id ?? '');
  }, [manuscript.current_version_id, manuscript.versions]);
  async function run() {
    if (!setId || !versionId) return;
    const sequence = ++reportSequence.current;
    setBusy(true); setError(null);
    try {
      const created = await compliance.run(manuscript.id, versionId, setId);
      if (sequence !== reportSequence.current) return;
      setReport(created); await load();
    } catch (err) {
      if (sequence === reportSequence.current) setError(err);
    } finally {
      if (sequence === reportSequence.current) setBusy(false);
    }
  }
  return <section className="card"><h3>Compliance</h3><ErrorAlert error={error} />
    {!manuscript.journal_id && <Alert kind="warn">Сначала выберите журнал.</Alert>}
    {manuscript.journal_id && sets.length === 0 && <p className="small muted">Нет опубликованных требований. Их создаёт редактор/руководство в карточке журнала.</p>}
    <div className="grid grid--2">
      <Field label="Версия"><select value={versionId} onChange={(e) => setVersionId(e.target.value)}>
        {manuscript.versions.map((version) => <option key={version.id} value={version.id}>v{version.version_no} — {version.label}</option>)}
      </select></Field>
      <Field label="Набор требований"><select value={setId} onChange={(e) => setSetId(e.target.value)}>
        <option value="">Выберите</option>{sets.map((set) => <option key={set.id} value={set.id}>{set.title} · {set.version}</option>)}
      </select></Field>
    </div>
    <button className="btn" type="button" disabled={busy || !manuscript.can_edit || !setId || !versionId} onClick={() => void run()}>
      {busy ? 'Проверка…' : 'Запустить проверку'}
    </button>
    {reports.length > 0 && <Field label="Предыдущий отчёт"><select value={report?.id ?? ''}
      onChange={(e) => {
        if (!e.target.value) return;
        const sequence = ++reportSequence.current;
        void compliance.getReport(e.target.value).then((created) => {
          if (sequence === reportSequence.current) setReport(created);
        }).catch((err) => {
          if (sequence === reportSequence.current) setError(err);
        });
      }}>
      <option value="">Выберите отчёт</option>{reports.map((item) => <option key={item.id} value={item.id}>
        {fmtDate(item.created_at)} · {item.status} · blockers {item.blocker_count}</option>)}
    </select></Field>}
    {report && <><div className="btn-row"><Badge tone={report.status === 'passed' ? 'green' : report.status === 'failed' ? 'red' : 'yellow'}>{report.status}</Badge>
      <span className="small">Блокеры: {report.blocker_count} · предупреждения: {report.warning_count}</span></div>
      <div className="table-wrap"><table><thead><tr><th>Правило</th><th>Результат</th><th>Evidence</th><th>Исправление</th><th>Источник</th></tr></thead>
        <tbody>{report.checks.map((check) => <tr key={check.id}>
          <td>{check.title}<div className="small muted">{check.rule_id} · {check.severity}</div></td>
          <td><Badge tone={check.result === 'pass' ? 'green' : check.result === 'fail' ? 'red' : 'yellow'}>
            {check.result === 'pass' ? 'пройдено' : check.result === 'fail' ? 'нарушение' : 'ручная проверка'}</Badge></td>
          <td className="small"><pre style={{ whiteSpace: 'pre-wrap', maxWidth: 360 }}>{JSON.stringify(check.evidence, null, 2)}</pre></td>
          <td className="small">{check.fix_hint}</td>
          <td className="small">{check.source_title}
            {check.source_url && <> · <a href={check.source_url} target="_blank" rel="noreferrer">источник</a></>}
            <div>claim {check.source_claim_id.slice(0, 12)}…</div>
            <details><summary>Provenance правила</summary>
              <div>Версия требований: {check.requirement_version}</div>
              <div>Snapshot: {check.source_snapshot_id}</div>
              <div>Цитата: {check.rule_source_quote || '—'}</div>
            </details></td>
        </tr>)}</tbody></table></div>
    </>}
  </section>;
}

function MetadataEditor({ card, journals: journalItems, onSaved }: {
  card: ManuscriptDetail; journals: { id: string; title: string }[]; onSaved: (card: ManuscriptDetail) => void;
}) {
  const [title, setTitle] = useState(card.title);
  const [abstract, setAbstract] = useState(card.abstract ?? '');
  const [journalId, setJournalId] = useState(card.journal_id ?? '');
  const [doubleBlind, setDoubleBlind] = useState(Boolean(card.double_blind));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  useEffect(() => { setTitle(card.title); setAbstract(card.abstract ?? ''); setJournalId(card.journal_id ?? ''); setDoubleBlind(Boolean(card.double_blind)); }, [card]);
  async function save(event: FormEvent) {
    event.preventDefault(); setBusy(true); setError(null);
    try { onSaved(await manuscripts.update(card.id, { title, abstract: abstract || null, journal_id: journalId || null, double_blind: doubleBlind })); }
    catch (err) { setError(err); } finally { setBusy(false); }
  }
  if (!card.can_edit || !['idea', 'draft', 'journal_selection', 'revision', 'cascade'].includes(card.status)) return null;
  return <form className="card" onSubmit={save}><h3>Карточка</h3><ErrorAlert error={error} />
    <Field label="Название"><input value={title} onChange={(e) => setTitle(e.target.value)} /></Field>
    <Field label="Аннотация"><textarea value={abstract} onChange={(e) => setAbstract(e.target.value)} /></Field>
    <Field label="Журнал"><select value={journalId} onChange={(e) => setJournalId(e.target.value)}>
      <option value="">Не выбран</option>{journalItems.map((journal) => <option key={journal.id} value={journal.id}>{journal.title}</option>)}
    </select></Field>
    <label className="checkbox"><input type="checkbox" checked={doubleBlind} onChange={(e) => setDoubleBlind(e.target.checked)} />Double-blind</label>
    <button className="btn btn--secondary" type="submit" disabled={busy}>Сохранить карточку</button>
  </form>;
}

function VersionUploader({ id, disabled, onUploaded }: { id: string; disabled: boolean; onUploaded: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [label, setLabel] = useState('');
  const [anonymized, setAnonymized] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  async function submit(event: FormEvent) {
    event.preventDefault(); if (!file) return;
    setBusy(true); setError(null);
    const form = new FormData(); form.append('file', file); form.append('label', label);
    form.append('is_anonymized', String(anonymized));
    try { await manuscripts.upload(id, form); setFile(null); setLabel(''); setAnonymized(false); await onUploaded(); }
    catch (err) { setError(err); } finally { setBusy(false); }
  }
  return <form className="card" onSubmit={submit}><ErrorAlert error={error} />
    <Field label="Файл версии" hint="DOCX, PDF, TXT или TEX"><input type="file" accept=".docx,.pdf,.txt,.tex"
      onChange={(e) => setFile(e.target.files?.[0] ?? null)} /></Field>
    <Field label="Метка"><input value={label} onChange={(e) => setLabel(e.target.value)} placeholder="Например: initial" /></Field>
    <label className="checkbox"><input type="checkbox" checked={anonymized} onChange={(e) => setAnonymized(e.target.checked)} />
      Это уже обезличенная версия</label>
    <button className="btn" type="submit" disabled={disabled || busy || !file}>{busy ? 'Загрузка…' : 'Загрузить версию'}</button>
    {disabled && <p className="small muted">Версия заблокирована после подачи.</p>}
  </form>;
}

function AddAuthor({ manuscriptId, persons, onAdded }: { manuscriptId: string; persons: Person[]; onAdded: () => void }) {
  const [personId, setPersonId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  async function add() {
    if (!personId || !manuscriptId) return; setBusy(true); setError(null);
    try { await manuscripts.addAuthor(manuscriptId, { person_id: personId }); setPersonId(''); await onAdded(); }
    catch (err) { setError(err); } finally { setBusy(false); }
  }
  return <div className="card"><h3>Добавить соавтора</h3><ErrorAlert error={error} />
    <select value={personId} onChange={(e) => setPersonId(e.target.value)}><option value="">Выберите</option>
      {persons.map((person) => <option key={person.id} value={person.id}>{person.full_name}</option>)}</select>
    <button className="btn btn--secondary" type="button" disabled={busy || !personId} onClick={() => void add()}>Добавить</button>
  </div>;
}

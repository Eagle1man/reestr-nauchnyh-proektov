/**
 * Адрес списка публикаций: фильтры, страница и размер страницы.
 *
 * Вынесено из компонента, чтобы правила читались и проверялись тестом:
 *   * сервер отдаёт страницу (limit/offset), а не весь список;
 *   * `total` — число работ под фильтром, поэтому счётчики не «прыгают»
 *     между страницами;
 *   * смена фильтра возвращает на первую страницу, иначе человек попадает
 *     на пустую страницу нового, более узкого, результата.
 */

/** Размер страницы: столько записей приходит и рисуется за один раз. */
export const PAGE_SIZE = 50;

/** Максимум, который принимает API (`limit` в science.py). */
export const MAX_PAGE_SIZE = 100;

/** Пауза после последнего символа поиска: запрос не на каждую букву. */
export const SEARCH_DEBOUNCE_MS = 350;

export interface PublicationFilters {
  stage: string;
  category: string;
  year: string;
  source: string;
  q: string;
}

export const EMPTY_FILTERS: PublicationFilters = {
  stage: '',
  category: '',
  year: '',
  source: '',
  q: '',
};

/** Номер страницы из адреса (с нуля); мусор в параметре не ломает экран. */
export function pageFromParams(params: URLSearchParams): number {
  const raw = Number.parseInt(params.get('page') ?? '1', 10);
  return Number.isFinite(raw) && raw > 0 ? raw - 1 : 0;
}

export function filtersFromParams(params: URLSearchParams): PublicationFilters {
  return {
    stage: params.get('stage') ?? EMPTY_FILTERS.stage,
    category: params.get('category') ?? EMPTY_FILTERS.category,
    year: params.get('year') ?? EMPTY_FILTERS.year,
    source: params.get('source') ?? EMPTY_FILTERS.source,
    q: params.get('q') ?? EMPTY_FILTERS.q,
  };
}

export function publicationsPath(filters: PublicationFilters, page: number): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(filters)) {
    if (value) query.set(key, value);
  }
  query.set('limit', String(PAGE_SIZE));
  query.set('offset', String(Math.max(0, page) * PAGE_SIZE));
  return `/api/science/publications?${query.toString()}`;
}

/** Применить фильтр и вернуться на первую страницу. */
export function withFilter(
  params: URLSearchParams,
  key: keyof PublicationFilters,
  value: string,
): URLSearchParams {
  const next = new URLSearchParams(params);
  if (value) next.set(key, value);
  else next.delete(key);
  next.delete('page');
  return next;
}

/** Перейти на страницу (с нуля); первая страница — без параметра. */
export function withPage(params: URLSearchParams, page: number): URLSearchParams {
  const next = new URLSearchParams(params);
  if (page <= 0) next.delete('page');
  else next.set('page', String(page + 1));
  return next;
}

/** Последняя существующая страница для `total` записей. */
export function lastPage(total: number): number {
  return Math.max(0, Math.ceil(total / PAGE_SIZE) - 1);
}

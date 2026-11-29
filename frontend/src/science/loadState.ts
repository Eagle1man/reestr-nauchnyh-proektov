/**
 * Состояние загрузки данных экрана: данные, ошибка и признак ожидания.
 *
 * ПОЧЕМУ ОТДЕЛЬНО ОТ КОМПОНЕНТА. Раньше экраны выводили загрузку как
 * `data === null`: пока данных нет, показывался «Загрузка…». Если запрос
 * отклонялся, ошибка ставилась рядом, но признак ожидания отдельно не жил —
 * и любой путь, где промис не завершился, оставлял экран в вечной загрузке.
 * Теперь ожидание — явное поле, и снять его обязана ЛЮБАЯ ветка: успех или
 * ошибка. Это правило проверяется тестом (frontend/tests/loadState.test.ts).
 */

export interface LoadState<T> {
  data: T | null;
  error: unknown;
  loading: boolean;
}

export const initialLoadState = <T>(): LoadState<T> => ({
  data: null,
  error: null,
  loading: true,
});

export type LoadAction<T> =
  | { type: 'start' }
  | { type: 'success'; data: T }
  | { type: 'error'; error: unknown };

export function loadReducer<T>(state: LoadState<T>, action: LoadAction<T>): LoadState<T> {
  switch (action.type) {
    case 'start':
      // Прежние данные не стираем: при смене фильтра таблица не мигает
      // пустым экраном, а ошибка прошлого запроса больше не актуальна.
      return { data: state.data, error: null, loading: true };
    case 'success':
      return { data: action.data, error: null, loading: false };
    case 'error':
      // Ключевая ветка: ошибка обязана снять ожидание, иначе экран
      // останется на «Загрузка…» навсегда.
      return { data: null, error: action.error, loading: false };
    default:
      return state;
  }
}

/**
 * Загрузка данных экрана с пределом ожидания, отменой и повтором.
 *
 * Экран получает три состояния — `loading`, `error`, `data` — и функцию
 * `reload`. Показывать «Загрузка…» можно только при `loading`, а ошибку —
 * при `error`; вечной загрузки не бывает, потому что ожидание снимается и
 * при успехе, и при отказе, и при превышении времени (D-…, отчёт «страница
 * “Научная деятельность” не открывается»).
 */
import { useCallback, useEffect, useReducer, useState } from 'react';
import { api } from '../api';
import { initialLoadState, loadReducer } from './loadState';
import type { LoadState } from './loadState';

/** Предел ожидания для экранов чтения. Дольше человек считает страницу зависшей. */
export const READ_TIMEOUT_MS = 45_000;

export interface Resource<T> extends LoadState<T> {
  /** Повторить запрос (кнопка «Повторить» после ошибки). */
  reload: () => void;
}

/**
 * Загружает `path` при его изменении и по требованию `reload`.
 *
 * `path` — единственная зависимость: он уже содержит фильтры и идентификатор,
 * поэтому отдельный список зависимостей не нужен и не может разойтись с URL.
 */
export function useResource<T>(path: string, timeoutMs: number = READ_TIMEOUT_MS): Resource<T> {
  const [state, dispatch] = useReducer(loadReducer<T>, undefined, initialLoadState<T>);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    dispatch({ type: 'start' });
    void api<T>(path, { timeoutMs, signal: controller.signal })
      .then((data) => {
        if (controller.signal.aborted) return;
        dispatch({ type: 'success', data });
      })
      .catch((error: unknown) => {
        // Отменённый запрос (уход со страницы, смена фильтра) — не ошибка:
        // его результат уже никому не нужен.
        if (controller.signal.aborted) return;
        dispatch({ type: 'error', error });
      });
    return () => controller.abort();
  }, [path, attempt, timeoutMs]);

  const reload = useCallback(() => setAttempt((value) => value + 1), []);

  return { ...state, reload };
}

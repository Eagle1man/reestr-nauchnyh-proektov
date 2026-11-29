/**
 * Правило загрузки экрана: ожидание снимается и успехом, и ошибкой.
 *
 * Регрессия: экран «Научная деятельность» оставался на «Загрузка публикаций…»
 * и после отказа запроса, потому что признак ожидания был производным от
 * `data === null`. Тест закрепляет, что состояния «ошибка» и «загрузка»
 * взаимоисключающие.
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { initialLoadState, loadReducer } from '../src/science/loadState.ts';

test('начальное состояние — ожидание без данных и ошибки', () => {
  const state = initialLoadState<{ total: number }>();
  assert.deepEqual(state, { data: null, error: null, loading: true });
});

test('ошибка снимает ожидание и не оставляет данных от прошлого запроса', () => {
  const failure = new Error('Сервер не ответил');
  const state = loadReducer({ data: null, error: null, loading: true }, {
    type: 'error',
    error: failure,
  });
  assert.equal(state.loading, false, 'после ошибки загрузка обязана закончиться');
  assert.equal(state.data, null);
  assert.equal(state.error, failure);
  assert.ok(!(state.loading && state.error), 'загрузка и ошибка не одновременно');
});

test('успех снимает ожидание и очищает прошлую ошибку', () => {
  const state = loadReducer(
    { data: null, error: new Error('старое'), loading: true },
    { type: 'success', data: { total: 2 } },
  );
  assert.deepEqual(state, { data: { total: 2 }, error: null, loading: false });
});

test('повтор после ошибки снова включает ожидание и очищает ошибку', () => {
  const state = loadReducer(
    { data: null, error: new Error('старое'), loading: false },
    { type: 'start' },
  );
  assert.equal(state.loading, true);
  assert.equal(state.error, null);
});

test('смена фильтра не стирает уже показанные данные', () => {
  const state = loadReducer(
    { data: { total: 1 }, error: null, loading: false },
    { type: 'start' },
  );
  assert.deepEqual(state.data, { total: 1 });
  assert.equal(state.loading, true);
});

/**
 * Адрес и страницы списка публикаций.
 *
 * Регрессия: экран забирал все 2486 работ одним ответом (~2 МБ). Тест держит
 * постраничную выдачу: страница не больше 100 записей, смещение считается от
 * номера страницы, а смена фильтра возвращает на первую страницу.
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  EMPTY_FILTERS, MAX_PAGE_SIZE, PAGE_SIZE, SEARCH_DEBOUNCE_MS, filtersFromParams,
  lastPage, pageFromParams, publicationsPath, withFilter, withPage,
} from '../src/science/listQuery.ts';

test('размер страницы и пауза поиска — в разумных пределах', () => {
  assert.ok(PAGE_SIZE > 0 && PAGE_SIZE <= MAX_PAGE_SIZE,
    'страница не больше максимума API');
  assert.equal(MAX_PAGE_SIZE, 100, 'максимум API — 100 записей');
  assert.ok(SEARCH_DEBOUNCE_MS >= 300 && SEARCH_DEBOUNCE_MS <= 400,
    'поиск уходит после паузы, а не на каждую букву');
});

test('номер страницы из адреса: мусор и крайние случаи', () => {
  assert.equal(pageFromParams(new URLSearchParams('')), 0);
  assert.equal(pageFromParams(new URLSearchParams('page=1')), 0);
  assert.equal(pageFromParams(new URLSearchParams('page=3')), 2);
  assert.equal(pageFromParams(new URLSearchParams('page=abc')), 0);
  assert.equal(pageFromParams(new URLSearchParams('page=-5')), 0);
});

test('фильтры читаются из адреса, отсутствующие — пустые', () => {
  assert.deepEqual(filtersFromParams(new URLSearchParams('')), EMPTY_FILTERS);
  assert.deepEqual(
    filtersFromParams(new URLSearchParams('stage=published&q=модел')),
    { ...EMPTY_FILTERS, stage: 'published', q: 'модел' },
  );
});

test('запрос содержит страницу и только непустые фильтры', () => {
  const path = publicationsPath({ ...EMPTY_FILTERS, stage: 'published' }, 2);
  const url = new URL(path, 'http://local');
  assert.equal(url.pathname, '/api/science/publications');
  assert.equal(url.searchParams.get('limit'), String(PAGE_SIZE));
  assert.equal(url.searchParams.get('offset'), String(2 * PAGE_SIZE));
  assert.equal(url.searchParams.get('stage'), 'published');
  assert.equal(url.searchParams.has('q'), false, 'пустой поиск в адрес не попадает');
});

test('пустые фильтры не удлиняют адрес', () => {
  const url = new URL(publicationsPath(EMPTY_FILTERS, 0), 'http://local');
  assert.deepEqual([...url.searchParams.keys()].sort(), ['limit', 'offset']);
  assert.equal(url.searchParams.get('offset'), '0');
});

test('смена фильтра возвращает на первую страницу', () => {
  const next = withFilter(new URLSearchParams('page=4&stage=demo'), 'stage', 'published');
  assert.equal(next.get('stage'), 'published');
  assert.equal(next.has('page'), false, 'страница сбрасывается в первую');
});

test('снятие фильтра убирает параметр', () => {
  const next = withFilter(new URLSearchParams('q=модел'), 'q', '');
  assert.equal(next.has('q'), false);
});

test('переход на страницу: первая без параметра, дальше номер с единицы', () => {
  assert.equal(withPage(new URLSearchParams('page=3'), 0).has('page'), false);
  assert.equal(withPage(new URLSearchParams(''), 2).get('page'), '3');
});

test('последняя страница считается от общего числа записей', () => {
  assert.equal(lastPage(0), 0);
  assert.equal(lastPage(1), 0);
  assert.equal(lastPage(PAGE_SIZE), 0);
  assert.equal(lastPage(PAGE_SIZE + 1), 1);
  assert.equal(lastPage(2486), Math.ceil(2486 / PAGE_SIZE) - 1);
});

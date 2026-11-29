/**
 * Регрессия верхнего меню: состав пунктов по первоначальному ТЗ.
 *
 * Владелец попросил вернуть навигацию к первоначальному ТЗ: из меню убраны
 * «Гранты», «Каталог журналов», «Публикационный цикл» и «Источники публикаций»,
 * но их экраны остались прямыми маршрутами. Тест закрепляет обе половины
 * решения, чтобы следующая правка шапки не вернула лишний пункт и не удалила
 * маршрут вместе с ним.
 *
 * Проверка читает исходник `App.tsx`: рендер шапки в тестах без DOM не
 * поднять, а сам шапка — разметка из одного списка. Список (`TOP_NAV`) —
 * единственный источник правды, поэтому сверяется он, а исходник лишь
 * подтверждает, что шапка собрана из него, а не из отдельного набора ссылок.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

import { HIDDEN_FROM_TOP_NAV, TOP_NAV } from '../src/navigation.ts';

const appSource = readFileSync(new URL('../src/App.tsx', import.meta.url), 'utf8');

/** Разметка шапки: от класса `topbar__nav` до закрывающего `</nav>`. */
const navBlock = (() => {
  const start = appSource.indexOf('topbar__nav');
  assert.notEqual(start, -1, 'в App.tsx не найдена шапка topbar__nav');
  const end = appSource.indexOf('</nav>', start);
  assert.notEqual(end, -1, 'у шапки topbar__nav нет закрывающего тега');
  return appSource.slice(start, end);
})();

/** Маршруты, которые обязаны быть зарегистрированы: всё меню плюс скрытые экраны. */
const expectedRoutes = [
  ...TOP_NAV.map((item) => item.to).filter((to) => to !== '/'),
  ...HIDDEN_FROM_TOP_NAV.map((item) => item.to),
];

test('верхнее меню содержит ровно пункты первоначального ТЗ и в его порядке', () => {
  assert.deepEqual(TOP_NAV.map((item) => item.label), [
    'Панель',
    'Проекты',
    'Назначения',
    'Научная деятельность',
    'Импорт и выгрузка',
    'Администрирование',
  ]);
  assert.equal(TOP_NAV[0]?.end, true, '«Панель» подсвечивается только на главной');
  assert.equal(
    new Set(TOP_NAV.map((item) => item.to)).size,
    TOP_NAV.length,
    'маршруты пунктов меню не должны повторяться',
  );
});

test('скрытые разделы публикационного цикла не выводятся в меню', () => {
  const menuLabels = new Set(TOP_NAV.map((item) => item.label));
  const menuRoutes = new Set(TOP_NAV.map((item) => item.to));
  for (const hidden of HIDDEN_FROM_TOP_NAV) {
    assert.ok(!menuLabels.has(hidden.label), `пункт «${hidden.label}» не должен быть в меню`);
    assert.ok(!menuRoutes.has(hidden.to), `маршрут ${hidden.to} не должен быть в меню`);
    assert.ok(
      !navBlock.includes(hidden.label),
      `подпись «${hidden.label}» не должна встречаться в разметке шапки`,
    );
    assert.ok(
      !navBlock.includes(`to="${hidden.to}"`),
      `ссылка ${hidden.to} не должна встречаться в разметке шапки`,
    );
  }
  assert.equal(HIDDEN_FROM_TOP_NAV.length, 4, 'скрыты ровно четыре раздела');
});

test('скрытые разделы остаются прямыми маршрутами, а не удалены', () => {
  // Внутри каркаса маршруты объявлены без ведущей косой черты: path="grants".
  for (const to of expectedRoutes) {
    const path = to.replace(/^\//, '');
    assert.ok(
      appSource.includes(`path="${path}"`),
      `маршрут ${to} не зарегистрирован в App.tsx`,
    );
  }
});

test('шапка собирается из списка TOP_NAV, а не из отдельного набора ссылок', () => {
  assert.ok(
    navBlock.includes('TOP_NAV.map'),
    'пункты меню должны рендериться из TOP_NAV',
  );
  const inlineTargets = [...navBlock.matchAll(/to="([^"]+)"/g)].map((match) => match[1]);
  const menuRoutes = new Set(TOP_NAV.map((item) => item.to));
  for (const target of inlineTargets) {
    assert.ok(
      menuRoutes.has(target ?? ''),
      `ссылка ${target} есть в шапке, но отсутствует в TOP_NAV`,
    );
  }
});

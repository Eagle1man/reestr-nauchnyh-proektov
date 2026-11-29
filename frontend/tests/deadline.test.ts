/**
 * Предел ожидания ответа API: запрос не может «висеть» бесконечно.
 *
 * Регрессия: без таймаута незавершившийся запрос оставлял экран на
 * «Загрузка публикаций…» без ошибки и без возможности повторить.
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { RequestTimeoutError, withDeadline } from '../src/net/deadline.ts';

test('без предела запрос выполняется как обычно', async () => {
  const value = await withDeadline(async () => 42);
  assert.equal(value, 42);
});

test('молчащий сервер даёт ошибку по времени, а не вечное ожидание', async () => {
  const started = Date.now();
  await assert.rejects(
    withDeadline(() => new Promise(() => {}), { timeoutMs: 30 }),
    (error: unknown) => {
      assert.ok(error instanceof RequestTimeoutError);
      assert.match(error.message, /не ответил за/);
      assert.match(error.message, /повторите/);
      return true;
    },
  );
  assert.ok(Date.now() - started >= 25, 'ожидание действительно ограничено');
});

test('сигнал отмены передаётся в запрос', async () => {
  let received: AbortSignal | null = null;
  await withDeadline(async (signal) => {
    received = signal;
    return 'ok';
  });
  assert.ok(received instanceof AbortSignal);
});

test('внешняя отмена — не ошибка времени ожидания', async () => {
  const controller = new AbortController();
  const pending = withDeadline(
    (signal) => new Promise((_resolve, reject) => {
      signal.addEventListener('abort', () => {
        const abort = new Error('отменено');
        abort.name = 'AbortError';
        reject(abort);
      });
    }),
    { timeoutMs: 5000, signal: controller.signal },
  );
  setTimeout(() => controller.abort(), 10);
  await assert.rejects(pending, (error: unknown) => {
    assert.equal((error as Error).name, 'AbortError');
    assert.ok(!(error instanceof RequestTimeoutError));
    return true;
  });
});

test('запрос, прерванный по времени, объясняется как таймаут', async () => {
  // `fetch` при прерывании отвечает AbortError с техническим текстом:
  // человек должен увидеть объяснение, а не «signal is aborted».
  await assert.rejects(
    withDeadline(
      (signal) => new Promise((_resolve, reject) => {
        signal.addEventListener('abort', () => reject(new Error('signal is aborted without reason')));
      }),
      { timeoutMs: 20 },
    ),
    (error: unknown) => {
      assert.ok(error instanceof RequestTimeoutError);
      assert.match(error.message, /не ответил за/);
      return true;
    },
  );
});

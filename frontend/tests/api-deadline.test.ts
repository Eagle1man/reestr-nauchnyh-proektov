/**
 * Предел ожидания охватывает чтение тела, а не только заголовки.
 *
 * Регрессия: сервер отвечает `200 OK`, отдаёт часть тела и замолкает.
 * `fetch` при этом уже разрешился, поэтому таймаут, снятый после заголовков,
 * не срабатывал, и `response.json()` ждал бесконечно — экран оставался на
 * «Загрузка…». Тест поднимает настоящий HTTP-сервер и проверяет, что такой
 * ответ заканчивается `RequestTimeoutError`.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import type { AddressInfo } from 'node:net';

import { RequestTimeoutError } from '../src/net/deadline.ts';
import { requestWithDeadline } from '../src/net/request.ts';

interface StubServer {
  url: string;
  close: () => Promise<void>;
}

async function startStubServer(): Promise<StubServer> {
  const server = http.createServer((req, res) => {
    if (req.url === '/ok') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.end(JSON.stringify({ total: 7, items: [1, 2] }));
      return;
    }
    if (req.url === '/headers-only') {
      // Заголовки ушли, тела не будет.
      res.writeHead(200, { 'Content-Type': 'application/json' });
      res.flushHeaders();
      return;
    }
    // Часть тела без завершения: именно этот случай не ловился таймаутом
    // после заголовков.
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.write('{"total": 7, "items": [');
  });
  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve));
  const { port } = server.address() as AddressInfo;
  return {
    url: `http://127.0.0.1:${port}`,
    close: () => new Promise<void>((resolve) => {
      server.closeAllConnections();
      server.close(() => resolve());
    }),
  };
}

test('тело, оборванное после заголовков, даёт ошибку по времени', async () => {
  const stub = await startStubServer();
  try {
    const started = Date.now();
    await assert.rejects(
      requestWithDeadline(`${stub.url}/partial`, {}, { timeoutMs: 200 }),
      (error: unknown) => {
        assert.ok(error instanceof RequestTimeoutError);
        assert.match(error.message, /не ответил за/);
        return true;
      },
    );
    assert.ok(Date.now() - started >= 150, 'ожидание действительно ограничено');
  } finally {
    await stub.close();
  }
});

test('заголовки без тела тоже не ждут бесконечно', async () => {
  const stub = await startStubServer();
  try {
    await assert.rejects(
      requestWithDeadline(`${stub.url}/headers-only`, {}, { timeoutMs: 150 }),
      (error: unknown) => error instanceof RequestTimeoutError,
    );
  } finally {
    await stub.close();
  }
});

test('обычный ответ читается внутри предела и разбирается как JSON', async () => {
  const stub = await startStubServer();
  try {
    const { response, payload } = await requestWithDeadline(
      `${stub.url}/ok`, {}, { timeoutMs: 2000 },
    );
    assert.equal(response.status, 200);
    assert.deepEqual(payload, { total: 7, items: [1, 2] });
  } finally {
    await stub.close();
  }
});

test('внешняя отмена во время чтения тела — не таймаут', async () => {
  const stub = await startStubServer();
  const controller = new AbortController();
  try {
    const pending = requestWithDeadline(
      `${stub.url}/partial`, {}, { timeoutMs: 5000, signal: controller.signal },
    );
    setTimeout(() => controller.abort(), 50);
    await assert.rejects(pending, (error: unknown) => {
      assert.ok(!(error instanceof RequestTimeoutError));
      return true;
    });
  } finally {
    await stub.close();
  }
});

/**
 * Запрос API и чтение тела под одним пределом ожидания.
 *
 * ЗАЧЕМ ОТДЕЛЬНЫЙ МОДУЛЬ. Таймаут, снятый сразу после заголовков, бесполезен:
 * сервер может отдать `200 OK`, а тело на мегабайты — не до конца. Тогда
 * `fetch` уже разрешился, а `response.json()` ждёт вечно, и экран остаётся на
 * «Загрузка…». Поэтому и запрос, и разбор тела выполняются внутри одного
 * `withDeadline`, а не двумя независимыми шагами.
 */
import { withDeadline } from './deadline.ts';
import type { DeadlineOptions } from './deadline.ts';

export interface Exchange {
  response: Response;
  /** Тело, прочитанное внутри предела ожидания: JSON или blob для выгрузки. */
  payload: unknown;
}

/** Разбор JSON с понятным текстом, если сервер вернул не JSON. */
export async function safeJson(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch (error) {
    // Прерывание чтения — не «неожиданный ответ»: отмену и таймаут должен
    // увидеть вызывающий, иначе экран получит пустой объект вместо ошибки.
    if ((error as { name?: string } | null)?.name === 'AbortError') throw error;
    return { error: `Сервер вернул неожиданный ответ (${response.status})` };
  }
}

export interface RequestDeadlineOptions extends DeadlineOptions {
  /** true — успешный ответ читается как blob (выгрузка файла). */
  raw?: boolean;
}

export async function requestWithDeadline(
  input: string,
  init: RequestInit,
  options: RequestDeadlineOptions = {},
): Promise<Exchange> {
  const { raw = false, ...deadline } = options;
  return withDeadline(async (signal) => {
    const response = await fetch(input, { ...init, signal });
    // Успешная выгрузка — двоичное тело; ошибка всегда JSON, чтобы текст
    // ApiError и отчёт разработчику остались прежними.
    if (raw && response.ok) {
      return { response, payload: await response.blob() as unknown };
    }
    return { response, payload: await safeJson(response) };
  }, deadline);
}

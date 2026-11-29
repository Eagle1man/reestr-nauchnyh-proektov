/**
 * Предел ожидания ответа API.
 *
 * ЗАЧЕМ. `fetch` без таймаута ждёт ответа сколько угодно: если сервер не
 * ответил (перезапуск, зависший запрос, оборванное соединение), промис не
 * отклоняется никогда. Экран, который показывает «Загрузка…» до первого
 * ответа, в этом случае остаётся с вечной загрузкой и без ошибки — выход
 * только перезагрузить страницу вручную. Здесь ожидание ограничено, а отказ
 * по времени отличается от отказа сети, чтобы человек увидел внятный текст.
 *
 * Внешний AbortSignal (уход со страницы, смена фильтра) не превращается в
 * ошибку: это отмена, её результат никому не показывается.
 */

/** Сервер не ответил за отведённое время. */
export class RequestTimeoutError extends Error {
  readonly timeoutMs: number;

  constructor(timeoutMs: number) {
    super(
      `Сервер не ответил за ${formatSeconds(timeoutMs)}. `
      + 'Данные не загружены — проверьте соединение и повторите.',
    );
    this.name = 'RequestTimeoutError';
    this.timeoutMs = timeoutMs;
  }
}

function formatSeconds(ms: number): string {
  const seconds = ms / 1000;
  return `${Number.isInteger(seconds) ? seconds : seconds.toFixed(1)} с`;
}

export interface DeadlineOptions {
  /** Сколько ждать ответ целиком. Без значения ожидание не ограничено. */
  timeoutMs?: number;
  /** Внешняя отмена: уход со страницы или замена запроса новым. */
  signal?: AbortSignal;
}

/**
 * Выполняет запрос с отменой по времени и по внешнему сигналу.
 *
 * Отмена по времени отклоняет промис `RequestTimeoutError`; внешняя отмена
 * оставляет исходную ошибку (`AbortError`), потому что это не сбой, а
 * сознательное прекращение запроса.
 *
 * Ожидание ограничено и для операции, которая не слушает сигнал: сигнал
 * прерывает `fetch`, а гонка с таймером гарантирует отказ, даже если
 * обработчик завис и сигнал проигнорировал.
 */
export async function withDeadline<T>(
  run: (signal: AbortSignal) => Promise<T>,
  options: DeadlineOptions = {},
): Promise<T> {
  const { timeoutMs, signal } = options;
  if (!timeoutMs && !signal) return run(new AbortController().signal);

  const controller = new AbortController();
  const relayAbort = () => controller.abort();
  if (signal) {
    if (signal.aborted) controller.abort();
    else signal.addEventListener('abort', relayAbort, { once: true });
  }

  let timer: ReturnType<typeof setTimeout> | null = null;
  let timedOut = false;
  const expired = timeoutMs
    ? new Promise<never>((_resolve, reject) => {
      timer = setTimeout(() => {
        // Порядок важен: сначала помечаем причину, потом прерываем запрос.
        // Иначе `fetch` успевает отклониться с «signal is aborted without
        // reason», и человек видит технический текст вместо объяснения.
        timedOut = true;
        controller.abort();
        reject(new RequestTimeoutError(timeoutMs));
      }, timeoutMs);
    })
    : null;

  const work = run(controller.signal);
  try {
    return await (expired ? Promise.race([work, expired]) : work);
  } catch (error) {
    // Отмена по времени может прийти двумя путями — от таймера и от самого
    // запроса, прерванного сигналом. Причина одна, текст должен быть один.
    if (timedOut) throw new RequestTimeoutError(timeoutMs as number);
    throw error;
  } finally {
    if (timer !== null) clearTimeout(timer);
    signal?.removeEventListener('abort', relayAbort);
  }
}

/**
 * Тонкий клиент сессии.
 *
 * **Токена здесь нет и не появится.** Сессия живёт в `HttpOnly`-cookie, которую
 * JavaScript не читает — в этом вся её защита от кражи через XSS. Дублирование
 * токена в `localStorage` или в состоянии сторы свело бы её на нет: скрипт,
 * получивший исполнение на странице, забрал бы токен из хранилища за одну
 * строку. Поэтому браузер носит cookie сам, а сторе достаётся только ответ
 * `GET /api/me` — имя, роль и набор прав.
 *
 * **Набор прав — подсказка интерфейсу, а не разрешение.** Он нужен, чтобы не
 * показывать кнопку, которой сервер всё равно не даст воспользоваться. Решение
 * принимает `require_capability` на бэкенде; спрятанная кнопка не является
 * защитой и никогда ею не станет.
 *
 * **401 на любом запросе означает «войдите заново».** Перехват живёт в
 * `apiFetch`, поэтому обработчик не нужно повторять в каждом вызове: любой
 * ответ 401 сбрасывает сессию, и защищённый маршрут при следующей проверке
 * уводит человека на экран входа, а не показывает пустую оболочку.
 */

import { create } from 'zustand'

import type { components } from '@/lib/api-types'

/**
 * Ответ `GET /api/me` — тип СГЕНЕРИРОВАН из контракта сервера.
 *
 * Рукописным интерфейс был до плана `11-13`, и следствие было измерено: сервер
 * начал отдавать `tenant_name` планом `11-11`, а фронтовый тип его не нёс, то
 * есть поле, которое читает верхняя панель, по типам не существовало. Теперь
 * новое поле контракта приезжает в `Me` само, а удалённое — роняет компиляцию.
 *
 * Сужено одно поле, и только в сторону строгости: набор прав — `readonly`
 * массив. Сессия его не правит, а вызывающие передают сюда `readonly string[]`.
 */
export type Me = Readonly<Omit<components['schemas']['Me'], 'capabilities'>> & {
  readonly capabilities: readonly string[]
}

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

/** Контур, где введённый пароль сервер УЖЕ подтвердил, — тип из контракта сервера. */
export type ContourOption = Readonly<components['schemas']['ContourOption']>

/**
 * Не отказ, а вопрос: пароль подошёл к нескольким контурам (ответ 409).
 *
 * Решение владельца по `D-11-12` (2026-11-04, план `11-21`): «пароль выбирает
 * учётку», и человек с одним паролем в двух контурах называет, в какой войти.
 * Подкласс `ApiError` намеренно: вызывающий, который не знает о выборе, видит
 * обычный отказ, а не необработанное исключение чужого типа.
 */
export class ContourChoiceRequired extends ApiError {
  readonly contours: readonly ContourOption[]

  constructor(contours: readonly ContourOption[]) {
    super(409, 'нужен выбор контура')
    this.name = 'ContourChoiceRequired'
    this.contours = contours
  }
}

type SessionStatus = 'unknown' | 'authenticated' | 'anonymous'

interface SessionState {
  readonly status: SessionStatus
  readonly me: Me | null
  readonly failed: boolean
  readonly pending: boolean
}

const INITIAL: SessionState = { status: 'unknown', me: null, failed: false, pending: false }

export const useSession = create<SessionState>(() => INITIAL)

/** Незавершённая проверка сессии. Один запрос на всех, кто спросил одновременно. */
let inFlight: Promise<Me | null> | null = null

/**
 * Канал смены сессии между вкладками браузера (WR-40 ревью фазы 11).
 *
 * Происхождение одно, и cookie сессии одна на браузер: вход в другой контур во
 * второй вкладке перезаписывает её, а стора первой вкладки `me` сама не
 * перечитывает никогда. Без сообщения первая вкладка печатала «Контур X», её опрос
 * приносил числа Y, а каждая команда из неё исполнялась в Y. Поэтому вход и выход
 * объявляют о себе в канал, а слушатель (`app/router.tsx`) перечитывает «кто я»;
 * смена учётки сбрасывает кеш запросов там же.
 *
 * Объект канала ОДИН на вкладку и для отправки, и для приёма: сообщение не
 * доставляется объекту, который его отправил, поэтому вкладка не перечитывает
 * сессию на собственный вход. Без `BroadcastChannel` (старый браузер) вкладки
 * остаются несвязанными — то самое состояние до правки, а не отказ.
 */
export const SESSION_CHANNEL = 'corecrm-session'

const SESSION_CHANGED = 'changed'

let channel: BroadcastChannel | null = null
const changedElsewhere = new Set<() => void>()

/** Подписаться на смену сессии в ДРУГОЙ вкладке. Возвращает отписку. */
export function onSessionChangedElsewhere(listener: () => void): () => void {
  if (typeof BroadcastChannel === 'undefined') return () => {}
  changedElsewhere.add(listener)
  if (channel === null) {
    channel = new BroadcastChannel(SESSION_CHANNEL)
    channel.onmessage = () => {
      for (const notify of changedElsewhere) notify()
    }
  }
  return () => {
    changedElsewhere.delete(listener)
    if (changedElsewhere.size === 0 && channel !== null) {
      channel.close()
      channel = null
    }
  }
}

/** Сообщить остальным вкладкам: cookie сессии сменилась. */
function announceSessionChange(): void {
  if (typeof BroadcastChannel === 'undefined') return
  if (channel !== null) {
    channel.postMessage(SESSION_CHANGED)
    return
  }
  const once = new BroadcastChannel(SESSION_CHANNEL)
  once.postMessage(SESSION_CHANGED)
  once.close()
}

/**
 * Запрос к API контура.
 *
 * Путь всегда относительный: абсолютный адрес с именем хоста — это внешний
 * домен в собранном бандле, а гейт сборки такой бандл не выпускает.
 * `credentials: 'include'` обязателен — без него браузер не приложит cookie к
 * запросу, и всё выглядит как «сессия не создаётся».
 */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const response = await fetch(path, {
    ...init,
    credentials: 'include',
    headers: { Accept: 'application/json', ...(init.headers ?? {}) },
  })
  if (response.status === 401) {
    useSession.setState({ status: 'anonymous', me: null, pending: false })
  }
  return response
}

/** Прочитать «кто я» с сервера. `null` — сессии нет. */
export async function refreshSession(): Promise<Me | null> {
  useSession.setState({ pending: true })
  const response = await apiFetch('/api/me')
  if (!response.ok) {
    useSession.setState({ status: 'anonymous', me: null, pending: false })
    return null
  }
  const me = (await response.json()) as Me
  useSession.setState({ status: 'authenticated', me, failed: false, pending: false })
  return me
}

/**
 * Сессия, уже прочитанная или прочитанная сейчас.
 *
 * Используется охраной маршрутов. Повторные вызовы во время одного перехода не
 * плодят запросы: пока ответ не пришёл, все ждут один и тот же промис.
 */
export async function ensureSession(): Promise<Me | null> {
  const { status, me } = useSession.getState()
  if (status === 'authenticated') return me
  if (status === 'anonymous') return null
  if (inFlight) return inFlight

  inFlight = refreshSession().finally(() => {
    inFlight = null
  })
  return inFlight
}

/**
 * Вход. Бросает :class:`ApiError` при отказе — текст показывает экран входа.
 *
 * `contour` уходит в тело только когда назван: обычный путь — два поля, как и
 * был. На ответ 409 бросается :class:`ContourChoiceRequired` со списком
 * контуров, и сторе при этом `failed: false` — это вопрос, а не отказ.
 *
 * **Выбор распознаётся по СТАТУСУ, а не по форме тела.** Тело любого другого
 * ответа не разбирается вовсе: 401 с телом, похожим на выбор, остаётся
 * отказом. Сервер кладёт контуры в ответ только после верного пароля, и экран
 * обязан верить ровно этому сигналу — иначе отказ мог бы стать вопросом.
 */
export async function signIn(
  email: string,
  password: string,
  contour?: string,
): Promise<Me | null> {
  const response = await apiFetch('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(contour === undefined ? { email, password } : { email, password, contour }),
  })
  if (response.status === 409) {
    const choice = (await response.json()) as components['schemas']['ContourChoice']
    // Вопрос без вариантов — тупик экрана (кнопки «Войти» в выборе нет), поэтому
    // такой ответ считается отказом, а не вопросом.
    if (Array.isArray(choice.contours) && choice.contours.length > 0) {
      useSession.setState({ status: 'anonymous', me: null, failed: false, pending: false })
      throw new ContourChoiceRequired(choice.contours)
    }
  }
  if (!response.ok) {
    useSession.setState({ status: 'anonymous', me: null, failed: true, pending: false })
    throw new ApiError(response.status, 'вход не выполнен')
  }
  useSession.setState({ status: 'unknown', failed: false })
  const me = await refreshSession()
  announceSessionChange()
  return me
}

/** Выход. Сессия отзывается на сервере, локальное состояние обнуляется. */
export async function signOut(): Promise<void> {
  try {
    await apiFetch('/api/auth/logout', { method: 'POST' })
  } finally {
    useSession.setState({ status: 'anonymous', me: null, failed: false, pending: false })
    announceSessionChange()
  }
}

/** Сброс состояния. Нужен тестам, чтобы они не зависели друг от друга. */
export function resetSession(): void {
  inFlight = null
  useSession.setState(INITIAL, true)
}

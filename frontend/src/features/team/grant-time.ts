/**
 * Время в выдаче доступа: пресеты сроков и обратный отсчёт.
 *
 * Вынесено из компонентов **чистыми функциями** намеренно: и пресеты, и
 * отсчёт — это арифметика над моментами, и проверять её надо на конкретных
 * датах, а не через рендер. Все функции принимают «сейчас» аргументом, поэтому
 * тест не зависит от системных часов (та же посылка, что у порта `Clock` на
 * бэкенде: время — не свойство домена, ``Pitfall 3``).
 *
 * **Три формы множественного числа обязательны** (§ Copywriting Contract):
 * «через 1 день / 2 дня / 5 дней». Конструкция «через 1 дня(ей)» запрещена, а
 * самодельное `if (n === 1)` врёт на 11–14 и на 21.
 */

import { GRANT_EXPIRES_IN, GRANT_EXPIRES_IN_HOURS, GRANT_EXPIRES_SOON } from '@/lib/copy'

export type GrantPreset = 'day' | 'threeDays' | 'endOfWeek'

const HOUR_MS = 60 * 60 * 1000
const DAY_MS = 24 * HOUR_MS

/** Час дня, на который встаёт срок у пресетов «до конца недели». */
const END_OF_WEEK_HOUR = 18

/**
 * Момент окончания для пресета.
 *
 * «До конца недели» — ближайшее воскресенье в 18:00 по местному времени.
 * Воскресенье, а не понедельник: неделя в русском календаре кончается им, а
 * 18:00, а не полночь, потому что «до конца недели» на практике значит «пока
 * идёт рабочая неделя», и полночь воскресенья продлевает доступ на выходные
 * без причины.
 *
 * Если ближайшее воскресенье уже прошло относительно ``now`` (сегодня
 * воскресенье, вечер), берётся следующее: пресет, дающий срок в прошлом, —
 * это кнопка, после которой форма отказывает без объяснения.
 */
export function presetValidTo(preset: GrantPreset, now: Date): Date {
  if (preset === 'day') return new Date(now.getTime() + DAY_MS)
  if (preset === 'threeDays') return new Date(now.getTime() + 3 * DAY_MS)

  const end = new Date(now)
  // `getDay()`: 0 — воскресенье. Сколько дней до ближайшего воскресенья.
  const daysToSunday = (7 - end.getDay()) % 7
  end.setDate(end.getDate() + daysToSunday)
  end.setHours(END_OF_WEEK_HOUR, 0, 0, 0)
  if (end.getTime() <= now.getTime()) end.setDate(end.getDate() + 7)
  return end
}

/**
 * Обратный отсчёт: «Истекает через 2 дня».
 *
 * Меньше суток показывается в часах, меньше часа — общей фразой. Минуты не
 * показываются намеренно: точность до минуты здесь ложная (истечение проверяет
 * предикат на стороне БД, и часы браузера с ней не синхронны), а «истекает
 * через 3 минуты» провоцирует смотреть на секундомер вместо того, чтобы выдать
 * доступ заново.
 */
export function expiresIn(validTo: string, now: Date): string {
  const left = new Date(validTo).getTime() - now.getTime()
  if (Number.isNaN(left) || left < HOUR_MS) return GRANT_EXPIRES_SOON
  if (left < DAY_MS) return GRANT_EXPIRES_IN_HOURS(Math.floor(left / HOUR_MS))
  return GRANT_EXPIRES_IN(Math.floor(left / DAY_MS))
}

/** Значение для `<input type="datetime-local">`: `ГГГГ-ММ-ДДTЧЧ:ММ` без зоны. */
export function toLocalInputValue(date: Date): string {
  const pad = (value: number) => String(value).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}` +
    `T${pad(date.getHours())}:${pad(date.getMinutes())}`
  )
}

/**
 * Разобрать значение поля в момент с зоной. `null` — значение не читается.
 *
 * Зона добавляется браузером (`new Date` трактует `datetime-local` как местное
 * время), и наружу уходит ISO с зоной: команда `access.grant` отвергает время
 * без зоны, потому что момент без зоны — это не момент, а строка, которую
 * каждый читает по-своему.
 */
export function fromLocalInputValue(value: string): Date | null {
  if (!value) return null
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

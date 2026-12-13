/**
 * Форматирование дат по правилам русского интерфейса.
 *
 * § Copywriting Contract: даты абсолютные — «7 августа 2026, 14:32».
 * Относительные допустимы только в пределах семи дней («вчера, 14:32»), а в
 * ленте истории подпись **всегда** абсолютная: «2 года назад» на трёхлетней
 * ленте не помогает найти нужное место, а мешает.
 *
 * **Почему `Intl`, а не свой словарь месяцев.** Родительный падеж («7 августа»,
 * а не «7 август») — это то, что своя реализация ломает первым. `Intl` знает
 * его сам; заодно из кода уходит таблица, которую пришлось бы дублировать при
 * появлении второй локали (фаза 12, `PLAT-03`).
 *
 * **Пустое значение показывается прочерком**, а не пустой строкой: прочерк —
 * объявленная форма «значения нет» (`EMPTY_VALUE` в `lib/copy.ts`), и она же
 * используется там, где значение существует, но не видно спрашивающему
 * (D-18, правило 7). Строка отсюда обязана быть неотличима от той.
 */

import { plural, type PluralForms } from '@/lib/plural'

const DATE_ONLY = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric',
  month: 'long',
  year: 'numeric',
})

const TIME_ONLY = new Intl.DateTimeFormat('ru-RU', {
  hour: '2-digit',
  minute: '2-digit',
})

const MONTH_AND_YEAR = new Intl.DateTimeFormat('ru-RU', {
  month: 'long',
  year: 'numeric',
})

const RELATIVE = new Intl.RelativeTimeFormat('ru-RU', { numeric: 'auto' })

/**
 * Единицы длительности. Сокращения по-русски НЕ склоняются («1 мин», «5 мин»),
 * поэтому три формы совпадают — и объявлены всё равно: {@link plural} требует
 * три, и именно он разбивает разряды числа.
 */
const MINUTE_FORMS: PluralForms = ['мин', 'мин', 'мин']
const SECOND_FORMS: PluralForms = ['с', 'с', 'с']

/** Единицы от крупной к мелкой и их длительность в секундах. */
const RELATIVE_UNITS: readonly (readonly [Intl.RelativeTimeFormatUnit, number])[] = [
  ['year', 365 * 24 * 3600],
  ['month', 30 * 24 * 3600],
  ['day', 24 * 3600],
  ['hour', 3600],
  ['minute', 60],
]

function parse(value: string | null | undefined): Date | null {
  if (!value) return null
  const parsed = new Date(value)
  return Number.isNaN(parsed.getTime()) ? null : parsed
}

/**
 * «7 августа 2026» — ровно так, как это записано § Copywriting Contract.
 *
 * **Собирается из частей, а не форматируется целиком, и это исправление, а не
 * стилистика.** `Intl` с набором «день + месяц + год» в `ru-RU` отдаёт
 * «7 августа 2026 г.» — с сокращением «г.», которого в контракте нет. Пока
 * подпись жила только в строке списка, дефект был не виден: утверждение
 * `toContain('7 августа 2026')` зелёное и на строке с «г.». В ленте истории та
 * же функция даёт подпись КАЖДОЙ записи, и лишние три знака на двух тысячах
 * строк — это уже другой интерфейс.
 */
export function formatDate(value: string | null | undefined): string | null {
  const parsed = parse(value)
  return parsed === null ? null : _dayMonthYear(parsed)
}

function _dayMonthYear(parsed: Date): string | null {
  const parts = DATE_ONLY.formatToParts(parsed)
  const day = parts.find((part) => part.type === 'day')?.value
  const month = parts.find((part) => part.type === 'month')?.value
  const year = parts.find((part) => part.type === 'year')?.value
  if (!day || !month || !year) return null
  return `${day} ${month} ${year}`
}

/**
 * «Сентябрь 2024» — заголовок группы в ленте истории.
 *
 * Собирается из частей, а не форматируется целиком: `ru-RU` при паре
 * «месяц + год» отдаёт «сентябрь 2024 г.», и суффикс «г.» в заголовке-разделителе
 * лишний. Месяц при этом приходит в ИМЕНИТЕЛЬНОМ падеже — родительный
 * («7 сентября») `Intl` выбирает только когда в наборе есть день, и это ровно
 * та разница, на которой ломается своя таблица месяцев.
 */
export function formatMonthYear(value: string | null | undefined): string | null {
  const parsed = parse(value)
  if (parsed === null) return null
  const parts = MONTH_AND_YEAR.formatToParts(parsed)
  const month = parts.find((part) => part.type === 'month')?.value ?? ''
  const year = parts.find((part) => part.type === 'year')?.value ?? ''
  if (!month || !year) return null
  return `${month.charAt(0).toLocaleUpperCase('ru-RU')}${month.slice(1)} ${year}`
}

/**
 * «марта 2023» — месяц в родительном падеже для строки охвата панели.
 *
 * **Отдельный помощник, а не флаг у `formatMonthYear`.** Падеж здесь не
 * оформление, а грамматика предложения, в которое строка попадает: «Переписка и
 * заметки: 1 248 событий **с марта** 2023» против заголовка группы ленты
 * «**Март** 2023». Флаг пришлось бы передавать из ленты на каждой строке, и
 * значение по умолчанию однажды уехало бы не туда.
 *
 * **Падеж берётся у `Intl`, а не у своей таблицы месяцев.** Родительный
 * (`марта`) `ru-RU` выбирает только когда в наборе полей есть день — именно
 * поэтому здесь используется формат «день + месяц + год», из которого берётся
 * одна часть. Своя таблица ломается ровно на этом: «март» → «марта» — правило,
 * а «май» → «мая» — исключение из него.
 *
 * Возвращает `null` на пустом и неразборчивом значении. Не пустую строку:
 * пустая собралась бы в «с » — повисший предлог, который на экране выглядит
 * опечаткой, а на деле означает потерянные данные.
 */
export function formatMonthYearGenitive(value: string | null | undefined): string | null {
  const parsed = parse(value)
  if (parsed === null) return null
  const parts = DATE_ONLY.formatToParts(parsed)
  const month = parts.find((part) => part.type === 'month')?.value ?? ''
  const year = parts.find((part) => part.type === 'year')?.value ?? ''
  if (!month || !year) return null
  return `${month} ${year}`
}

/**
 * «2 года назад» — **только для тултипа** записи ленты.
 *
 * § Copywriting Contract: в ленте подпись всегда абсолютная, потому что «2 года
 * назад» на трёхлетней ленте не помогает найти нужное место, а мешает.
 * Относительная форма при этом отвечает на другой вопрос («это давно?»), и
 * тултип — ровно то место, где она уместна.
 *
 * Правила склонения берутся у платформы: «1 год назад / 2 года назад / 5 лет
 * назад» — это те же три формы, что у счётчиков, и своя реализация ломается на
 * них первой.
 */
export function formatRelative(
  value: string | null | undefined,
  now: Date = new Date(),
): string | null {
  const parsed = parse(value)
  if (parsed === null) return null
  const seconds = (parsed.getTime() - now.getTime()) / 1000
  for (const [unit, size] of RELATIVE_UNITS) {
    if (Math.abs(seconds) >= size || unit === 'minute') {
      return RELATIVE.format(Math.round(seconds / size), unit)
    }
  }
  return null
}

/**
 * «вчера, 14:32» в пределах семи дней, дальше — «7 августа 2026, 14:32».
 *
 * Правило фазы 1 (§ Copywriting Contract) дословно: относительная дата
 * допустима только в пределах семи дней, и до фазы 3 ни одна поверхность ей
 * не пользовалась — очередь разбора первая («тема · вчера, 14:32»). Слово дня
 * («сегодня», «вчера», «2 дня назад») берётся у `Intl.RelativeTimeFormat` с
 * `numeric: 'auto'` — тот же источник, что у тултипа ленты, а не своя таблица.
 *
 * **Граница считается по календарным дням, а не по 24-часовым корзинам**:
 * письмо вчерашнего вечера — «вчера» и в 9 утра, хотя прошло меньше суток.
 * Будущие даты (рассинхрон часов сервера и браузера) показываются абсолютно:
 * «через 2 дня» у входящего письма читалось бы как поломка.
 */
export function formatRelativeDateTime(
  value: string | null | undefined,
  now: Date = new Date(),
): string | null {
  const parsed = parse(value)
  if (parsed === null) return null
  const startOfDay = (moment: Date) =>
    new Date(moment.getFullYear(), moment.getMonth(), moment.getDate()).getTime()
  const dayMs = 24 * 3600 * 1000
  const days = Math.round((startOfDay(parsed) - startOfDay(now)) / dayMs)
  if (days > 0 || days <= -7) return formatDateTime(value)
  const day = RELATIVE.format(days, 'day')
  return `${day}, ${TIME_ONLY.format(parsed).replace(/\s/g, ' ')}`
}

/**
 * «7 августа 2026, 14:32». Подпись КАЖДОЙ записи ленты.
 *
 * **Разделитель — запятая, и её ставим мы.** Утверждение прежней редакции
 * («`Intl` вставляет запятую с пробелом в `ru-RU` уже сам») на фактическом ICU
 * не выполняется: `ru-RU` с полным набором полей отдаёт «7 августа 2026 г. в
 * 19:32» — с сокращением «г.» и предлогом «в». Ни того ни другого в контракте
 * нет, а нормализация неразрывных пробелов, стоявшая здесь, этого не ловила.
 * Обнаружено при первой отрисовке ленты, где подпись стала видна две тысячи раз.
 */
export function formatDateTime(value: string | null | undefined): string | null {
  const parsed = parse(value)
  if (parsed === null) return null
  const date = _dayMonthYear(parsed)
  if (date === null) return null
  return `${date}, ${formatTime(value)}`
}

/**
 * «14:32» — время без даты. Мета реплики внутри раскрытой переписки (фаза 7).
 *
 * **Дата здесь лишняя, и это не экономия места.** Шапка раскрытия называет день
 * один раз (`ProvenanceLine`), а реплик в разговоре бывает двести — повторённая
 * у каждой дата перестаёт читаться и превращается в шум ровно там, где человек
 * ищет взглядом порядок событий.
 *
 * **Живёт ЗДЕСЬ, а не в дереве мессенджера.** Нормализация неразрывных пробелов
 * (`Intl` ставит их внутри времени на части сборок ICU) — та самая деталь,
 * которая во второй копии теряется молча: строка перестаёт совпадать с эталоном
 * побуквенно, и узел краснеет в чужом на вид месте.
 */
export function formatTime(value: string | null | undefined): string | null {
  const parsed = parse(value)
  return parsed === null ? null : TIME_ONLY.format(parsed).replace(/\s/g, ' ')
}

/**
 * «1 мин 18 с» — сколько занял ход агента (AUDIT-03, поповер «Модель и промпт»).
 *
 * **Форматтер только ПЕЧАТАЕТ; считает сервер.** `duration_ms` приезжает
 * готовым числом из `finished_at - started_at` (UI-SPEC Q6), и это не деталь
 * реализации: арифметика по двум меткам времени в браузере зависит от часового
 * пояса и от рассинхрона часов, а длительность хода — величина, которую человек
 * сверяет с журналом. Ни одной новой арифметики дат здесь поэтому не появляется.
 *
 * **Число проходит через `plural`, хотя «мин» и «с» не склоняются.** Сокращения
 * единиц в русском неизменяемы, так что три формы у них одинаковы — и всё же
 * помощник зовётся: он единственное место, где живёт разбивка разрядов
 * (`formatCount`, неразрывный пробел). Своё `String(ms / 1000)` было бы вторым
 * мнением о том, как продукт пишет числа, — ровно тем расхождением, из-за
 * которого `formatCount` и появился.
 *
 * **Хвоста «0 с» у ровных минут нет**: «2 мин 0 с» — это шум там, где число
 * читают ради порядка величины, а не ради точности до секунды.
 *
 * **Отсутствие и брак дают `null`, а не ноль.** Пара «Ход занял» у незакрытого
 * хода обязана ИСЧЕЗНУТЬ (UI-SPEC § Поповер): «0 с» сказало бы, что ход
 * мгновенный, — прямая неправда о продукте, у которого один ход стоит ≈76 с.
 * Отрицательное значение означает рассинхрон часов сервера, а не ход, шедший
 * назад во времени.
 */
export function formatDuration(ms: number | null | undefined): string | null {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return null
  const total = Math.round(ms / 1000)
  const minutes = Math.floor(total / 60)
  const seconds = total % 60
  if (minutes === 0) return plural(seconds, SECOND_FORMS)
  if (seconds === 0) return plural(minutes, MINUTE_FORMS)
  return `${plural(minutes, MINUTE_FORMS)} ${plural(seconds, SECOND_FORMS)}`
}

/**
 * «12:04» — АДРЕС МОМЕНТА ВНУТРИ записи разговора. Аргумент в СЕКУНДАХ.
 *
 * **Единица названа в сигнатуре и здесь, а не подразумевается именем поля.**
 * Источник отдаёт секунды: колонка `content_span.ts_from` объявляет их
 * комментарием ревизии `0031`, сетка таймстемпов распознавания — 40 мс, и
 * умножение при записи было бы местом, где живёт ошибка в 1000 раз. Ошибка эта
 * не гипотетическая: три пробы срывом плана `09-10` показали, что цепочка,
 * собранная на миллисекундах, доезжает до глаз ЦЕЛИКОМ и показывает «на
 * 12066:40» либо «на 0:00» — то есть исправную на вид подпись, а не поломку.
 * Пересчёта единиц во фронтенде поэтому нет ни одного, и это утверждает узел.
 *
 * **Чем отличается от {@link formatDuration}: «сколько шло» против «где
 * внутри».** Две функции, две работы, и рядом они стоят затем, чтобы различие
 * было видно. Объединить их в одну с флагом — ровно то, от чего эта строка
 * защищает: `formatDuration` принимает МИЛЛИСЕКУНДЫ и печатает величину
 * («12 мин 4 с»), `formatTimecode` принимает СЕКУНДЫ и печатает координату
 * («12:04»). На одном и том же мгновении их ответы разные.
 *
 * **Дробная часть отсекается ВНИЗ.** Адрес — начало фрагмента, и округление
 * вверх отправило бы ссылку ПОСЛЕ первого слова: измеренный `ts_from`
 * контрольной реплики — 724.002 с, а не 724.
 *
 * **Часы появляются, когда они есть.** Запись принимается до потолка разговора
 * в два часа, и «120:00» читалось бы как две минуты.
 *
 * **Отсутствие и брак дают `null`, а не «0:00»** — прецедент и форма ответа те
 * же, что у {@link formatDuration}. Отрицательное и неразборчивое значение
 * означает дефект писателя, а не момент до начала записи; `null` заставляет
 * вызывающего решить, показывать ли сегмент вообще. **Ноль при этом законен и
 * печатается:** приветствие распознаётся первым, его адрес равен нулю, и это
 * самый частый фрагмент записи.
 */
export function formatTimecode(seconds: number): string | null {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds < 0) return null
  const total = Math.floor(seconds)
  const hours = Math.floor(total / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  const rest = total % 60
  const pad = (value: number) => String(value).padStart(2, '0')
  return hours === 0 ? `${minutes}:${pad(rest)}` : `${hours}:${pad(minutes)}:${pad(rest)}`
}

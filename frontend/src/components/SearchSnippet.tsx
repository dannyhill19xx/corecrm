/**
 * Разбор вырезки `ts_headline` в React-узлы (D-71, шаг 13 прохода).
 *
 * **Почему сервер отдаёт `<<` и `>>`, а не готовые теги.** Тело письма —
 * данные внешнего канала, и в фазе 3 канал станет настоящим. Вставка чужой
 * разметки в документ — это XSS ровно того класса, ради которого весь разбор и
 * вынесен на клиент: здесь разделители превращаются в узлы, а всё остальное
 * остаётся текстом, чем бы оно ни притворялось.
 *
 * **Непарный разделитель — обычный текст.** Вырезка приходит из БД, а не из
 * нашего кода, и ждать от неё дисциплины нельзя: одинокий `<<` обязан появиться
 * на экране двумя знаками, а не съесть остаток строки.
 *
 * **Известное свойство схемы разделителей.** Если подсвеченный кусок сам
 * оканчивается знаком `>`, пара `>>` находится на один знак левее, и граница
 * подсветки уезжает на этот знак. Свойство самой схемы, а не разбора;
 * последствие ограничено сдвигом границы — разметкой содержимое не становится
 * ни при каком входе.
 *
 * **Оформление совпадения: вес 600 плюс подчёркивание 2px `--border-strong`.**
 * Фон не меняется, цвет не меняется — два канала без цвета, ни одного нового
 * токена. Жёлтая заливка браузерного дефолта `<mark>` обнулена в `@layer base`:
 * третьего хроматического значения в палитре нет. Сам тег остаётся `<mark>`
 * семантически, для скринридера.
 */

import { Fragment } from 'react'

export const OPEN_DELIMITER = '<<'
export const CLOSE_DELIMITER = '>>'

export interface SearchSnippetProps {
  /** Вырезка как её отдал сервер, вместе с разделителями. */
  readonly headline: string
  readonly className?: string
}

interface Token {
  readonly text: string
  readonly matched: boolean
}

/**
 * Разложить вырезку на куски «текст» и «совпадение».
 *
 * Разбор идёт по токенам, а не по паре координат: совпадений в вырезке
 * несколько, и каждое обязано подсветиться. Незакрытое совпадение в конце
 * возвращается текстом ВМЕСТЕ с открывающим разделителем — иначе непарный знак
 * молча исчезает с экрана, и вырезка выглядит целой, будучи битой.
 */
export function tokenize(headline: string): Token[] {
  const tokens: Token[] = []
  let pending: string | null = null

  const push = (text: string, matched: boolean) => {
    if (text.length === 0) return
    const last = tokens[tokens.length - 1]
    // Соседние куски одного вида склеиваются: иначе непарный разделитель даёт
    // три текстовых узла подряд там, где на экране одна фраза.
    if (last && last.matched === matched) {
      tokens[tokens.length - 1] = { text: last.text + text, matched }
      return
    }
    tokens.push({ text, matched })
  }

  for (const piece of headline.split(/(<<|>>)/)) {
    if (piece === OPEN_DELIMITER) {
      if (pending === null) pending = ''
      else pending += piece
      continue
    }
    if (piece === CLOSE_DELIMITER) {
      if (pending === null) push(piece, false)
      else {
        push(pending, true)
        pending = null
      }
      continue
    }
    if (pending === null) push(piece, false)
    else pending += piece
  }

  if (pending !== null) push(OPEN_DELIMITER + pending, false)
  return tokens
}

export function SearchSnippet({ headline, className }: SearchSnippetProps) {
  const tokens = tokenize(headline)

  return (
    <span data-slot="search-snippet" className={className}>
      {tokens.map((token, index) =>
        token.matched ? (
          <mark
            key={index}
            data-slot="search-match"
            className="font-semibold underline decoration-border-strong decoration-2 underline-offset-2"
          >
            {token.text}
          </mark>
        ) : (
          <Fragment key={index}>{token.text}</Fragment>
        ),
      )}
    </span>
  )
}

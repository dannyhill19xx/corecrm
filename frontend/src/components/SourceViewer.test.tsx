/**
 * Раскрытый источник: сырое тело целиком и блок цитаты, поставленный по
 * КООРДИНАТАМ.
 *
 * **Главный узел файла — «подсвечен второй экземпляр абзаца».** Он написан так,
 * чтобы краснеть у реализации через поиск подстроки, и это проверено срывом
 * (вывод обоих прогонов — в SUMMARY плана). Приём взят у плана `02-06`: сравнение
 * итогового ТЕКСТА не отличает координатную подсветку от поисковой, потому что
 * оба варианта показывают те же символы в том же порядке. Отличается только
 * МЕСТО блока, поэтому проверяется текст слева и справа от него.
 *
 * **Тело письма подобрано так, чтобы промах был возможен.** Абзац «По итогам
 * созвона…» встречается в нём дважды: сам по себе и внутри процитированного
 * треда. Координаты указывают на ВТОРОЕ вхождение — то есть реализация «найти
 * первое совпадение» покажет не тот кусок письма и при этом будет выглядеть
 * правдоподобно.
 */

import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { SOURCE_INDENT, SourceViewer } from '@/components/SourceViewer'
import type { SpanQuote } from '@/features/history/api'
import { PROVENANCE_CHUNK_VERSION, PROVENANCE_STALE, QUOTE_CAPTION, QUOTE_LABEL } from '@/lib/copy'

/** Абзац, который в теле письма встречается ДВАЖДЫ. */
const REPEATED = 'По итогам созвона фиксирую: приёмку этапа 2 сдвигаем на две недели.'

/**
 * Сырое тело целиком: приветствие, абзац, подпись и процитированный тред.
 *
 * Тред повторяет и приветствие, и абзац — ровно так письма и выглядят, и ровно
 * поэтому подсветка поиском подстроки на настоящих данных врёт.
 */
const RAW = [
  'Добрый день!',
  '',
  REPEATED,
  '',
  'С уважением,',
  'Марина Соколова',
  '',
  '> 11 марта 2025, Иван Петров написал(а):',
  '> Добрый день!',
  `> ${REPEATED}`,
].join('\n')

/** Координаты ВТОРОГО вхождения — того, что внутри треда. */
const FROM = RAW.lastIndexOf(REPEATED)
const TO = FROM + REPEATED.length

const SPAN: SpanQuote = {
  id: '33333333-3333-3333-3333-333333333333',
  event_id: '44444444-4444-4444-4444-444444444444',
  occurred_at: '2025-03-12T14:23:00Z',
  quote: REPEATED,
  char_from: FROM,
  char_to: TO,
  // Фрагмент ПИСЬМА: ни страницы, ни момента разговора не бывает, и оба
  // сегмента провенанса не рисуются (08-06 и 09-10).
  page: null,
  ts_from: null,
  chunker_version: 'clean-1',
}

const figure = () => document.querySelector('[data-slot="source-quote"]')
const provenance = () => document.querySelector('[data-slot="provenance-line"]')
const partOf = (part: string) =>
  document.querySelector(`[data-slot="provenance-segment"][data-part="${part}"]`)

/**
 * Текст, стоящий вплотную слева и справа от блока цитаты.
 *
 * Это и есть то единственное наблюдаемое различие между «подсветил по
 * координатам» и «нашёл первое похожее»: набор символов на экране у обоих
 * одинаков, а место разреза — нет.
 */
function around(): { readonly before: string; readonly after: string } {
  const block = figure()
  return {
    before: block?.previousElementSibling?.textContent ?? '',
    after: block?.nextElementSibling?.textContent ?? '',
  }
}

describe('SourceViewer — сырое тело целиком (CLIENT-03)', () => {
  it('показывает приветствие, подпись и процитированный тред', () => {
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} span={SPAN} />)
    const body = document.querySelector('[data-slot="source-body"]')?.textContent ?? ''

    expect(body).toContain('Добрый день!')
    expect(body).toContain('С уважением,')
    expect(body).toContain('Марина Соколова')
    expect(body).toContain('> 11 марта 2025, Иван Петров написал(а):')

    // Ни один символ исходника не потерян разрезом: обрезка исходника
    // противоречила бы самой сути аудита. Сверяется склейка кусков тела и
    // подсвеченной вырезки — подпись блока цитаты в тело письма не входит и в
    // сравнение попасть не должна.
    const pieces = Array.from(
      document.querySelectorAll('[data-slot="source-text"], [data-slot="source-quote"] mark'),
    ).map((node) => node.textContent ?? '')
    expect(pieces.join('')).toBe(RAW)
  })

  it('тело не уплотняется и не набирается моноширинным (§ 0.5)', () => {
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} span={SPAN} />)
    const markup = document.querySelector('[data-slot="source-viewer"]')?.outerHTML ?? ''
    // Плотная полоса действует на МЕТАДАННЫЕ записи, а не на русскую прозу,
    // которую человек читает целиком.
    expect(markup).toContain('text-body')
    expect(markup).not.toMatch(/font-mon/)
    expect(markup).toContain('whitespace-pre-wrap')
  })

  it('отступ слева — 44px: аватар 32 плюс зазор 12', () => {
    expect(SOURCE_INDENT).toBe(44)
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} span={SPAN} />)
    const viewer = document.querySelector('[data-slot="source-viewer"]') as HTMLElement | null
    expect(viewer?.style.paddingLeft).toBe(`${SOURCE_INDENT}px`)
  })
})

describe('SourceViewer — подсветка ставится по координатам, а не поиском (D-02)', () => {
  it('подсвечен ВТОРОЙ экземпляр абзаца — тот, на который указывают координаты', () => {
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} span={SPAN} />)

    // Слева от блока обязан стоять маркер цитирования треда. У реализации через
    // поиск подстроки слева окажется приветствие, а весь тред уедет вправо.
    const { before, after } = around()
    expect(before).toBe(RAW.slice(0, FROM))
    expect(before.endsWith('> Добрый день!\n> ')).toBe(true)
    expect(after).toBe('')

    // И сам подсвеченный кусок — вырезка ПО КООРДИНАТАМ из сырого тела.
    expect(document.querySelector('mark')?.textContent).toBe(RAW.slice(FROM, TO))
  })

  it('подсвеченный текст берётся из тела, а не из сохранённой цитаты', () => {
    // Расхождение цитаты и тела означает, что нарезка и тело разошлись; показать
    // надо то, что человек и так читает, — иначе цитата «из архива» окажется
    // текстом, которого в письме нет.
    render(
      <SourceViewer
        occurredAt={SPAN.occurred_at}
        rawBody={RAW}
        span={{ ...SPAN, quote: 'ТЕКСТ, КОТОРОГО В ПИСЬМЕ НЕТ' }}
      />,
    )
    expect(document.querySelector('mark')?.textContent).toBe(RAW.slice(FROM, TO))
    expect(figure()?.textContent).not.toContain('КОТОРОГО В ПИСЬМЕ НЕТ')
  })

  it('координаты вне диапазона не роняют экран: тело показывается целиком', () => {
    render(
      <SourceViewer
        occurredAt={SPAN.occurred_at}
        rawBody={RAW}
        span={{ ...SPAN, char_from: 10, char_to: 999_999 }}
      />,
    )
    expect(document.querySelector('[data-slot="source-body"]')?.textContent).toBe(RAW)
  })
})

/**
 * Тело письма с символом вне BMP: координаты и разрез в одной единице (WR-07).
 *
 * `char_from`/`char_to` считает Python, и его единица — КОДОВАЯ ТОЧКА. Разрез
 * тела шёл `String.prototype.slice`, единица которого — UTF-16. Одно эмодзи
 * перед цитатой сдвигало подсветку на символ, десять — на десять, и `to <=
 * text.length` при этом оставалось истинным, поэтому разрез проходил проверку
 * пригодности и показывал не тот кусок письма.
 */
describe('SourceViewer — символ вне BMP не сдвигает подсветку (WR-07)', () => {
  const EMOJI = '😀'
  const prefixOf = (count: number) => `${EMOJI.repeat(count)}Добрый день!\n\n`
  const bodyOf = (count: number) => `${prefixOf(count)}${REPEATED}\n\nС уважением,`
  const spanOf = (count: number): SpanQuote => {
    const from = Array.from(prefixOf(count)).length
    return { ...SPAN, char_from: from, char_to: from + Array.from(REPEATED).length }
  }

  for (const count of [0, 1, 10]) {
    it(`${count} эмодзи перед цитатой — подсвечена именно цитата спана`, () => {
      const body = bodyOf(count)
      render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={body} span={spanOf(count)} />)

      expect(document.querySelector('mark')?.textContent).toBe(REPEATED)
      // Ни один символ тела не потерян разрезом — та же склейка, что в узле
      // «показывает приветствие, подпись и процитированный тред».
      const pieces = Array.from(
        document.querySelectorAll('[data-slot="source-text"], [data-slot="source-quote"] mark'),
      ).map((node) => node.textContent ?? '')
      expect(pieces.join('')).toBe(body)
    })
  }

  it('цитата без символьных границ рисуется целиком и с эмодзи внутри', () => {
    // Отдельный блок цитаты режется `from=0, to=длина`, и длина тоже обязана
    // быть в кодовых точках: иначе разрез отвергался бы, и `mark` пропадал бы
    // ровно у цитат с эмодзи.
    const quote = `${REPEATED} ${EMOJI}`
    render(
      <SourceViewer
        occurredAt={SPAN.occurred_at}
        rawBody={bodyOf(0)}
        span={{ ...SPAN, quote, char_from: null, char_to: null }}
      />,
    )
    expect(figure()?.querySelector('mark')?.textContent).toBe(quote)
  })
})

describe('SourceViewer — блок цитаты несёт четыре канала', () => {
  it('оформлен figure с доступным именем, подписью словом и номером маркера', () => {
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} span={SPAN} marker={2} />)
    const block = figure()

    expect(block?.tagName).toBe('FIGURE')
    expect(block?.getAttribute('aria-label')).toBe(QUOTE_LABEL)
    // Канал «слово» и канал «номер маркера» — оба переживают чёрно-белую печать.
    expect(block?.querySelector('figcaption')?.textContent).toBe(
      `${QUOTE_CAPTION}${PROVENANCE_SEPARATOR}[2]`,
    )
    // Канал «шаг поверхности» и канал «рамка акцентом». Редизайн «Метро»:
    // поверхность — лиловая подложка цитаты, рельс слева 2px стал полной
    // рамкой акцента (боковая полоса на скруглённом блоке снята с палитры).
    expect(block?.className).toContain('bg-mark-chip')
    expect(block?.className).toMatch(/(^|\s)border(\s|$)/)
    expect(block?.className).toContain('border-accent')
  })

  it('без номера маркера подпись остаётся одним словом', () => {
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} span={SPAN} />)
    expect(figure()?.querySelector('figcaption')?.textContent).toBe(QUOTE_CAPTION)
  })

  it('текст цитаты обёрнут в mark — тег нужен скринридеру, а не глазу', () => {
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} span={SPAN} />)
    const highlight = figure()?.querySelector('mark')
    expect(highlight).not.toBeNull()
    expect(highlight?.className ?? '').toBe('')
  })

  it('раскрытие БЕЗ спана не рисует блока вовсе и теряет сегмент «чем»', () => {
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} />)
    expect(figure()).toBeNull()
    expect(document.querySelector('mark')).toBeNull()
    // У «просто письма» версии нарезки нет: она есть у ссылки, а не у письма.
    expect(partOf('what')).toBeNull()
    expect(partOf('when')).not.toBeNull()
    expect(document.querySelector('[data-slot="source-body"]')?.textContent).toBe(RAW)
  })

  it('спан без символьных границ показывает цитату отдельным блоком', () => {
    // Страница документа и отрезок транскрипта символьных координат не имеют
    // (`SpanQuote`), и «блока нет вовсе» здесь было бы потерей той самой цитаты,
    // ради которой по ссылке и пришли.
    render(
      <SourceViewer
        occurredAt={SPAN.occurred_at}
        rawBody={RAW}
        span={{ ...SPAN, char_from: null, char_to: null }}
      />,
    )
    expect(figure()).not.toBeNull()
    expect(figure()?.textContent).toContain(REPEATED)
    expect(document.querySelector('[data-slot="source-body"]')?.textContent).toBe(RAW)
  })
})

describe('SourceViewer — провенанс раскрытого источника', () => {
  it('несёт «когда» и «чем», а «где» здесь сама запись и сегмента не имеет', () => {
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} span={SPAN} />)
    expect(partOf('where')).toBeNull()
    expect(partOf('when')?.textContent).toContain('2025')
    expect(partOf('what')?.textContent).toBe(PROVENANCE_CHUNK_VERSION(SPAN.chunker_version))
  })

  it('версия спана ≠ активной — обычный сегмент, без иконки и без деструктивного цвета', () => {
    render(
      <SourceViewer
        occurredAt={SPAN.occurred_at}
        rawBody={RAW}
        span={SPAN}
        activeChunkerVersion="clean-2"
      />,
    )
    const stale = partOf('stale')
    expect(stale?.textContent).toBe(PROVENANCE_STALE)
    // Это штатное состояние, ради которого старые нарезки живут вечно (ASK-04),
    // а не предупреждение о поломке.
    expect(provenance()?.querySelector('svg')).toBeNull()
    expect(provenance()?.outerHTML ?? '').not.toContain('destructive')
  })

  it('совпадающая версия сегмента не добавляет', () => {
    render(
      <SourceViewer
        occurredAt={SPAN.occurred_at}
        rawBody={RAW}
        span={SPAN}
        activeChunkerVersion={SPAN.chunker_version}
      />,
    )
    expect(partOf('stale')).toBeNull()
  })

  it('без известной активной версии отметка не ставится наугад', () => {
    // Производителя активной версии во фронтенде сегодня нет (см. докстроку
    // компонента). Пометить ссылку устаревшей «на всякий случай» значило бы
    // сказать про нарезку то, чего мы не знаем.
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={RAW} span={SPAN} />)
    expect(partOf('stale')).toBeNull()
  })
})

describe('SourceViewer — записи без текста-источника', () => {
  it('пустое сырое тело не рисует ни тела, ни блока', () => {
    // Действие и ход агента описываются диффом и заголовком: `raw_body` у них
    // `null`, и это объявленное отсутствие, а не пустая строка.
    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={null} />)
    expect(document.querySelector('[data-slot="source-body"]')).toBeNull()
    expect(figure()).toBeNull()
    expect(provenance()).not.toBeNull()
  })

  /**
   * ЦЕНА ПУСТОЙ СТРОКИ, ПРЕДЪЯВЛЕННАЯ УЗЛОМ, а не описанная в докстроке.
   *
   * `raw_body` сервера — `string | null`, и различение это несущее:
   * «текста нет» и «текст пуст» — разные факты, и компонент выбирает по ним
   * разные состояния (докстрока `HistorySource`). До плана `08-07` в этом
   * файле были случаи `RAW` и `null` и не было НИ ОДНОГО на пустую строку —
   * то есть регрессия, схлопнувшая два факта в один, приехала бы зелёной.
   *
   * Предмет узла — ПАРА, а не один случай: утверждается, что `''` и `null`
   * дают РАЗНЫЙ экран. Проба срывом — заменить строгое `rawBody === null` на
   * `rawBody === undefined`: второе утверждение краснеет немедленно.
   *
   * И ровно поэтому бэкенд обязан отдавать у документа `null`, а не `''`
   * (`RECORD_BODY_SQL`): в `interaction.body` документа лежит литерал `''`
   * НАМЕРЕННО — текст живёт в `app.document_page`, — и отдай сервер эту
   * заглушку как есть, человек увидел бы пустой блок исходника, то есть
   * утверждение «исходник договора пуст».
   */
  it('пустая СТРОКА рисует пустой блок исходника — и потому сервер её не отдаёт', () => {
    const { unmount } = render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={''} />)
    const empty = document.querySelector('[data-slot="source-body"]')
    expect(empty).not.toBeNull()
    expect(empty?.textContent).toBe('')
    unmount()

    render(<SourceViewer occurredAt={SPAN.occurred_at} rawBody={null} />)
    expect(document.querySelector('[data-slot="source-body"]')).toBeNull()
  })
})

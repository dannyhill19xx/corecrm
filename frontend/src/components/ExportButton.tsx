/**
 * Кнопка выгрузки — ОДИН компонент на все поверхности закрытого списка.
 *
 * ## Почему один компонент, а не кнопка на каждом экране
 *
 * § Экран 40 и § Component Inventory называют один и тот же закрытый список
 * ДВАЖДЫ: список клиентов (Экран 2), доска стадий (Экран 34) и три среза
 * отчётов. Строка охвата у них ОДНА и та же («Выгрузится то, что видно
 * сейчас: {N}.»), и пять её копий разошлись бы на первой правке — сначала по
 * пунктуации, потом по смыслу. Поэтому здесь живут все три подписи сразу:
 * видимая, доступная и охват.
 *
 * ## Поверхность — ПОЛЕ, а не догадка по месту вставки
 *
 * {@link ExportSurface} повторяет серверный `EXPORTABLE_SURFACES`
 * (`app/exports.py`), и узел `ExportButton.test.tsx` сверяет обе половины с
 * ИСХОДНИКОМ сервера. Поле существует затем, чтобы рубеж был проверяем
 * механически: греп по `surface="…"` даёт точное множество мест, а не список
 * импортов, в котором неиспользованный импорт считается местом.
 *
 * ## Число охвата приходит ИЗ ОТВЕТА чтения, а не из отрисованного
 *
 * Окно колонки доски показывает 40 карточек из 140, а файл отдаёт все 140:
 * «выгрузится 40» было бы неправдой ровно там, где выгрузка нужнее всего.
 * Поэтому `rows` — число СЕРВЕРА (сумма `deal_count` по колонкам у доски,
 * длина списка строк у среза), и считать его по DOM запрещено.
 *
 * **Решение по охвату на доске, записанное явно:** строка называет число
 * ВИДИМЫХ СДЕЛОК (сумма `deal_count` всех колонок текущей выдачи с текущим
 * фасетом), а не число отрисованных карточек, — потому что ровно это число
 * строк окажется в файле (узел `test_the_export_covers_exactly_what_the_reading_says`,
 * `10-12`, сверяет их равенство на сервере).
 *
 * ## `rows === null` — у поверхности числа НЕТ (закрытие `D-10-14`, исход 1)
 *
 * У списка клиентов числа строк не существует и не может существовать:
 * `ClientPage` объявлена двумя полями (`items`, `next_cursor`), а счётчик
 * любой формы запрещён дословно (`D-18`, правило 1) и сторожится гейтом
 * `test_client_list.py::test_the_queries_module_contains_no_count_star`.
 * Развилка `D-10-14` предлагала три исхода, и взят ПЕРВЫЙ:
 *
 *   1. **строки охвата у списка клиентов нет** — взято;
 *   2. печатать длину загруженной страницы — ЛОЖЬ при `next_cursor != null`:
 *      «выгрузится 30 строк», а в файле их будет столько, сколько видно
 *      спрашивающему, то есть сколько угодно больше;
 *   3. завести счётчик страницы — прямое нарушение `D-18`.
 *
 * Отсутствующая строка не обещает ничего; строка с неверным числом обещает
 * ровно то, чего не будет. Поэтому `null` — это ОТСУТСТВИЕ ФАКТА, и рисовать
 * на его месте нечего.
 *
 * ## Нажатие идёт `fetch`-ем, а не переходом по ссылке, и цена названа
 *
 * Дом формы ссылки-вложения в дереве есть (`DownloadLink` ленты истории,
 * `<a href download>`), и он правильный для байтов ИЗ ХРАНИЛИЩА: браузер
 * тянет их на диск сам, правое нажатие даёт «Сохранить как». Здесь взята
 * другая форма, и довод один: **у выгрузки есть ОБЪЯВЛЕННЫЙ отказ.** Потолок
 * одновременных выгрузок (`MAX_CONCURRENT_EXPORTS = 3`) отвечает `429`, и
 * ссылка сохранила бы этот отказ на диск ФАЙЛОМ С РАСШИРЕНИЕМ `.csv` — то
 * есть превратила бы состояние 6 Экрана 40 в молчаливую подмену содержимого.
 * Цена выбора: файл проходит через память браузера целиком (замер `10-12`:
 * 8,46 МиБ готового файла на 50 000 строк доски), и докачки у него нет.
 * Серверный поток при этом не трогается — он остаётся ровно таким, каким его
 * измерил `10-12`.
 *
 * **Имя файла берётся ИЗ ЗАГОЛОВКА сервера** (`Content-Disposition`), а не
 * собирается здесь заново: `export_filename` — один дом имени, и вторая его
 * сборка в браузере разошлась бы с первой в день, когда поменяется формат
 * месяца.
 */

import { useCallback, useState } from 'react'

import { Button } from '@/components/ui/button'
import { apiFetch } from '@/features/auth/session'
import {
  CTA_RETRY,
  REPORT_EXPORT_ACCESSIBLE,
  REPORT_EXPORT_CTA,
  REPORT_EXPORT_FAILED,
  REPORT_EXPORT_SCOPE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/**
 * Закрытый список поверхностей — фронтовая половина серверного
 * `EXPORTABLE_SURFACES` (`backend/src/corecrm/app/exports.py`).
 *
 * Равенство двух половин утверждает узел, читающий ИСХОДНИК сервера. Шестое
 * имя, заведённое здесь, покраснеет здесь же; шестое имя, заведённое на
 * сервере, покраснеет тоже — рубеж красен в обе стороны.
 */
export const EXPORT_SURFACES = [
  'clients',
  'deals',
  'reports.funnel',
  'reports.activity',
  'reports.load',
] as const

export type ExportSurface = (typeof EXPORT_SURFACES)[number]

export interface ExportButtonProps {
  /** Какая поверхность выгружается. Проверяется против серверного списка. */
  readonly surface: ExportSurface
  /**
   * Адрес выгрузки РОВНО тот, что отдаёт сервер, с теми же фасетами, что у
   * чтения. Собирает его вызывающий: фасеты живут в адресе маршрута, и
   * второй их сборкой здесь экран и файл разошлись бы молча.
   */
  readonly href: string
  /**
   * Число строк текущей выдачи ИЗ ОТВЕТА чтения. `null` — у поверхности числа
   * нет и быть не может (`D-10-14`), и строка охвата тогда не рисуется.
   */
  readonly rows: number | null
  readonly className?: string
}

/**
 * Имя файла из `Content-Disposition`.
 *
 * Разбирается только форма `filename*=UTF-8''…` — ровно та, которую
 * собирает `_attachment` сервера. Формы `filename="…"` продукт не отдаёт, и
 * разбор, принимающий её «на всякий случай», был бы обещанием совместимости
 * с чем-то, чего нет.
 */
function filenameFrom(header: string | null): string | null {
  if (header === null) return null
  const match = /filename\*=UTF-8''([^;]+)/i.exec(header)
  if (match === null) return null
  try {
    return decodeURIComponent(match[1] as string)
  } catch {
    // Испорченное процентное кодирование — это отказ сервера, а не имя.
    return null
  }
}

/** Запасное имя, если заголовка нет вовсе: файл без имени не сохранить. */
const FALLBACK_FILENAME = 'export.csv'

export function ExportButton({ surface, href, rows, className }: ExportButtonProps) {
  const [failed, setFailed] = useState(false)
  const [pending, setPending] = useState(false)

  const download = useCallback(async () => {
    setPending(true)
    try {
      const response = await apiFetch(href)
      if (!response.ok) {
        setFailed(true)
        return
      }
      const blob = await response.blob()
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download =
        filenameFrom(response.headers.get('Content-Disposition')) ?? FALLBACK_FILENAME
      /*
        ДВЕ ловушки сразу, и обе дают ТИХИЙ отказ (`WR-08`): `failed` не
        взводится, человек видит успех и не видит файла.

        1. Якорь обязан быть В ДОКУМЕНТЕ: часть браузеров не инициирует
           загрузку по `click()` у отсоединённого элемента.
        2. `revokeObjectURL` нельзя звать синхронно сразу за `click()`: в
           Firefox и Safari загрузка успевает не начаться, и файл не
           сохраняется. Освобождение уходит в следующий такт.

        Рабочая машина фазы — Chromium (`Playwright`), и на ней оба пути
        зелены. Именно поэтому правка пришла из чтения, а не из узла: узел на
        Chromium не покраснел бы ни до, ни после.
      */
      document.body.append(anchor)
      anchor.click()
      anchor.remove()
      setTimeout(() => URL.revokeObjectURL(url), 0)
      setFailed(false)
    } catch {
      // Сеть оборвалась — тот же объявленный отказ: человеку важно, что файла
      // нет, а не чем именно связь не удалась.
      setFailed(true)
    } finally {
      setPending(false)
    }
  }, [href])

  return (
    <div
      data-slot={`export-${surface}`}
      className={cn('flex flex-col items-end gap-xs', className)}
    >
      <Button
        variant="ghost"
        size="sm"
        data-slot="export-button"
        aria-label={REPORT_EXPORT_ACCESSIBLE}
        disabled={pending}
        onClick={() => {
          void download()
        }}
      >
        {REPORT_EXPORT_CTA}
      </Button>

      {/*
        Строка охвата стоит ДО нажатия, а не после: человек решает, стоит ли
        жать, зная объём. После нажатия это уже отчёт о сделанном.
      */}
      {rows === null ? null : (
        <p data-slot="export-scope" data-testid="export-scope" className="text-label text-muted-foreground">
          {REPORT_EXPORT_SCOPE(rows)}
        </p>
      )}

      {failed ? (
        <p
          data-slot="export-failed"
          data-testid="export-failed"
          className="text-label text-destructive"
        >
          {REPORT_EXPORT_FAILED}
        </p>
      ) : null}
      {failed ? (
        <Button
          variant="ghost"
          size="sm"
          data-slot="export-retry"
          onClick={() => {
            void download()
          }}
        >
          {CTA_RETRY}
        </Button>
      ) : null}
    </div>
  )
}

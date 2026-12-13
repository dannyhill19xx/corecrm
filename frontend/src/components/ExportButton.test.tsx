/**
 * Кнопка выгрузки — ОДИН компонент, и число мест у неё равно числу АДРЕСОВ.
 *
 * ## Что здесь проверяется и почему именно так
 *
 * **Контракт называет ПЯТЬ поверхностей** (`10-UI-SPEC § Экран 40`): список
 * клиентов (Экран 2), доска стадий (Экран 34) и три среза отчётов (Экран 40).
 * Закрытый список объявлен НА СЕРВЕРЕ (`app/exports.py::EXPORTABLE_SURFACES`),
 * и узел читает его ОТТУДА, а не переписывает сюда: список, набранный в тесте
 * руками, совпадает с самим собой всегда — в том числе в день, когда на
 * сервере заведут шестую поверхность.
 *
 * **«Поверхность объявлена» и «у поверхности есть адрес» — РАЗНЫЕ факты**, и
 * при первой редакции этого узла они разошлись: объявлено было пять, ручек
 * выгрузки в документе OpenAPI — ДВЕ (запись `D-10-35`, заведена планом
 * `10-25`). Узел поэтому сверяет места использования не с числом «пять», а с
 * множеством ПРОЛОЖЕННЫХ адресов:
 *
 *   • шестое место, заведённое молча, краснеет — оно не найдёт себе адреса;
 *   • **и ровно так же краснеет проложенный адрес БЕЗ кнопки** — то есть в
 *     день, когда у срезов появится ручка выгрузки среза, этот узел ПОТРЕБУЕТ
 *     поставить кнопку, а не промолчит.
 *
 * Вторая половина и сработала: `D-10-35` закрыт тремя ручками
 * `GET /api/reports/{funnel,activity,load}/export`, и узел позеленел ОТ ПРАВКИ
 * ПРОДУКТА — ни одно утверждение здесь при этом не менялось. Ровно это от него
 * и требовалось: узел, который пришлось бы поправить вместе с продуктом, не
 * доказывает ничего.
 *
 * Узел «ровно пять мест» был бы зелен при трёх кнопках, ведущих в `404`: он
 * считает вхождения, а не проверяет, что за ними стоит. Такой узел меряет
 * собственный греп, а не продукт.
 *
 * **Строка охвата принимает `null`, и это решение `D-10-14`** — разобрано в
 * докстроке самого компонента.
 */

import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { EXPORT_SURFACES, ExportButton, type ExportSurface } from '@/components/ExportButton'
import { buttonVariants } from '@/components/ui/button'
import openapi from '@/lib/openapi.json'
import {
  CTA_RETRY,
  REPORT_EXPORT_ACCESSIBLE,
  REPORT_EXPORT_CTA,
  REPORT_EXPORT_FAILED,
  REPORT_EXPORT_SCOPE,
} from '@/lib/copy'

const SRC = join(process.cwd(), 'src')

/** Закрытый список поверхностей — с СЕРВЕРА, а не переписанный сюда. */
const SERVER_EXPORTS = join(
  process.cwd(),
  '..',
  'backend',
  'src',
  'corecrm',
  'app',
  'exports.py',
)

/**
 * Имена из `EXPORTABLE_SURFACES` продукта.
 *
 * Читается ИСХОДНИК сервера — тем же приёмом, каким серверный гейт словаря
 * (`test_report_activity_kinds.py`) читает `copy.ts`. Направление обратное,
 * практика та же: рубеж обязан спрашивать правду у того, кого стережёт.
 */
function serverSurfaces(): readonly string[] {
  const source = readFileSync(SERVER_EXPORTS, 'utf8')
  const declaration = /EXPORTABLE_SURFACES:[^=]*=\s*frozenset\(\s*\{([^}]*)\}/s.exec(source)
  if (declaration === null) {
    throw new Error(
      `EXPORTABLE_SURFACES не найдена в ${SERVER_EXPORTS}: закрытый список поверхностей ` +
        'живёт на сервере, и узел обязан читать ЕГО, а не свою копию',
    )
  }
  return [...(declaration[1] as string).matchAll(/"([^"]+)"/g)].map((match) => match[1] as string)
}

/**
 * Поверхности с ПРОЛОЖЕННЫМ адресом — из сгенерированного документа OpenAPI.
 *
 * `/api/clients/export` → `clients`, `/api/reports/funnel/export` →
 * `reports.funnel`. Отображение общее намеренно: оно обязано узнать адрес
 * среза в тот день, когда он появится, без правки этого файла.
 */
function routedSurfaces(): readonly string[] {
  return Object.keys((openapi as { paths: Record<string, unknown> }).paths)
    .filter((path) => path.endsWith('/export'))
    .map((path) => path.replace(/^\/api\//, '').replace(/\/export$/, '').replace(/\//g, '.'))
    .sort()
}

/** Все `.tsx` дерева, кроме узлов. */
function sources(directory: string): readonly string[] {
  const found: string[] = []
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name)
    if (entry.isDirectory()) {
      found.push(...sources(path))
    } else if (entry.name.endsWith('.tsx') && !entry.name.includes('.test.')) {
      found.push(path)
    }
  }
  return found
}

/**
 * Места, где `ExportButton` СТОИТ, — по объявленной поверхности, а не по
 * импорту: импорт, сделанный и не использованный, местом не является.
 */
function placedSurfaces(): readonly string[] {
  const placed: string[] = []
  for (const file of sources(SRC)) {
    const text = readFileSync(file, 'utf8')
    for (const use of text.matchAll(/<ExportButton\b[^>]*?surface="([^"]+)"/gs)) {
      placed.push(use[1] as string)
    }
  }
  return placed.sort()
}

const HREF = '/api/clients/export'

beforeEach(() => {
  vi.restoreAllMocks()
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('ExportButton — закрытый список и его адреса', () => {
  it('объявленный список — тот же, что на сервере, и в нём ПЯТЬ имён', () => {
    // Union типа и `EXPORT_SURFACES` — это фронтовая половина одного
    // закрытого списка. Расхождение с сервером означает кнопку, которую
    // `Slice.__post_init__` отвергнет на шестом имени уже после нажатия.
    expect([...EXPORT_SURFACES].sort()).toEqual([...serverSurfaces()].sort())
    expect(EXPORT_SURFACES).toHaveLength(5)
  })

  it('каждый проложенный адрес принадлежит объявленной поверхности', () => {
    // Обратная половина: ручка выгрузки, заведённая под именем, которого нет в
    // закрытом списке, есть обход правила охвата, а не его расширение.
    const declared = new Set(serverSurfaces())
    const stray = routedSurfaces().filter((surface) => !declared.has(surface))
    expect(stray, 'адрес выгрузки под незаявленным именем поверхности').toEqual([])
  })

  it('мест использования РОВНО столько, сколько проложенных адресов', () => {
    // Обе половины в одном равенстве:
    //   лишнее место  -> кнопка без адреса (нажатие даст 404, то есть ложь);
    //   лишний адрес  -> поверхность без кнопки (человек не может выгрузить
    //                    то, что сервер уже умеет отдавать).
    expect(
      placedSurfaces(),
      'кнопка стоит там и только там, где у поверхности есть адрес выгрузки',
    ).toEqual([...routedSurfaces()])
  })
})

describe('ExportButton — строка охвата и подписи', () => {
  it('строка охвата стоит ДО нажатия и печатает число из ответа', () => {
    render(<ExportButton surface="deals" href={HREF} rows={6} />)
    expect(screen.getByText(REPORT_EXPORT_SCOPE(6))).toBeTruthy()
    expect(screen.getByText('Выгрузится то, что видно сейчас: 6 строк.')).toBeTruthy()
  })

  it('число охвата — НЕ длина отрисованного: сорок из ста сорока печатаются как сто сорок', () => {
    // Окно колонки доски показывает 40 из 140, а файл отдаёт все 140. Число
    // приезжает ИЗ ОТВЕТА чтения, и узел это утверждает числом, которого на
    // экране нет ни одной строкой.
    render(<ExportButton surface="deals" href={HREF} rows={140} />)
    expect(screen.getByText(REPORT_EXPORT_SCOPE(140))).toBeTruthy()
  })

  it('`rows === null` — строки охвата НЕТ вовсе (D-10-14, исход 1)', () => {
    render(<ExportButton surface="clients" href={HREF} rows={null} />)
    expect(screen.queryByTestId('export-scope')).toBeNull()
    expect(screen.queryByText(/Выгрузится то, что видно сейчас/)).toBeNull()
    // Кнопка при этом ЕСТЬ: отсутствует число, а не выгрузка.
    expect(screen.getByRole('button', { name: REPORT_EXPORT_ACCESSIBLE })).toBeTruthy()
  })

  it('доступное имя называет формат, видимая подпись — нет', () => {
    render(<ExportButton surface="deals" href={HREF} rows={6} />)
    const button = screen.getByRole('button', { name: REPORT_EXPORT_ACCESSIBLE })
    // `getByRole({ name })` УЖЕ вычислил доступное имя — повторное
    // утверждение о нём проверяло бы запрос, а не кнопку. Предмет узла в том,
    // что имя и подпись РАЗНЫЕ и формат живёт только в первом.
    expect(button.getAttribute('aria-label')).toBe(REPORT_EXPORT_ACCESSIBLE)
    expect(REPORT_EXPORT_ACCESSIBLE).toContain('CSV')
    expect(button.textContent).toBe(REPORT_EXPORT_CTA)
    expect(REPORT_EXPORT_CTA).not.toContain('CSV')
  })

  it('«CSV» стоит в дереве РОВНО в одном месте — в доступном имени', () => {
    // Греп по видимым подписям: формат важен человеку один раз, там, где
    // нажатие ещё можно отменить. Вторая «CSV» на кнопке или в заголовке
    // экрана — это уже техническая подпись, которой человек не управляет.
    const offenders: string[] = []
    for (const file of sources(SRC)) {
      const text = readFileSync(file, 'utf8')
      for (const line of text.split('\n')) {
        if (/CSV/.test(line)) offenders.push(`${file}: ${line.trim()}`)
      }
    }
    expect(offenders, '«CSV» на видимой подписи — вторая техническая подпись').toEqual([])
  })

  it('кнопка ghost, и это ПРОВЕРЯЕТСЯ СВЕРКОЙ С ВАРИАНТОМ, а не отсутствием слова', () => {
    // Первая редакция узла искала отсутствие `bg-accent|text-accent|bg-primary`
    // регуляркой — и ПОКРАСИЛА правило 4 гейта дизайн-системы на СЕБЕ САМОЙ
    // (`design-lint.test.ts`, «акцент дефицитен»): сканер видит литерал в
    // исходнике и не знает, что это отрицание. Узел, красящий чужой рубеж на
    // собственном тексте, меряет свой греп, а не кнопку.
    //
    // Форма ниже сильнее и молчаливее: сверяются КЛАССЫ ВАРИАНТА. Акцентный
    // вариант их бы не дал, и перечислять запрещённые имена не нужно.
    render(<ExportButton surface="deals" href={HREF} rows={6} />)
    const button = screen.getByRole('button', { name: REPORT_EXPORT_ACCESSIBLE })
    expect(button.className).toBe(buttonVariants({ variant: 'ghost', size: 'sm' }))
    expect(button.className).not.toBe(buttonVariants({ variant: 'default', size: 'sm' }))
  })
})

describe('ExportButton — охват на поверхности без числа (D-10-14)', () => {
  it('на списке клиентов строка охвата НЕ печатается, и это видно в самой вставке', () => {
    // Предмет узла — ВСТАВКА В ПРОДУКТЕ, а не поведение компонента при
    // `rows={null}` (оно проверено выше). `ClientPage` объявлена двумя полями,
    // счётчик запрещён `D-18`, и длина загруженной страницы на месте охвата
    // была бы ЛОЖЬЮ при `next_cursor != null`: файл отдаёт всё, что видно.
    //
    // ПРОБА СРЫВОМ: заменить `rows={null}` на длину загруженной страницы —
    // узел обязан покраснеть и назвать этот файл.
    const source = readFileSync(join(SRC, 'features', 'clients', 'ClientList.tsx'), 'utf8')
    const placement = /<ExportButton\s[^>]*?surface="clients"[^>]*?>/s.exec(source)
    expect(placement, 'кнопка выгрузки на списке клиентов').not.toBeNull()
    expect(
      (placement?.[0] as string).replace(/\s+/g, ' '),
      'у списка клиентов числа строк НЕТ и быть не может (D-10-14, исход 1)',
    ).toContain('rows={null}')
  })
})

describe('ExportButton — исход нажатия', () => {
  it('отказ показывает существующую форму: причина `--destructive` и «Повторить»', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(new Response('занято', { status: 429 })),
    )
    render(<ExportButton surface="deals" href={HREF} rows={6} />)
    fireEvent.click(screen.getByRole('button', { name: REPORT_EXPORT_ACCESSIBLE }))

    await waitFor(() => {
      expect(screen.getByText(REPORT_EXPORT_FAILED)).toBeTruthy()
    })
    expect(screen.getByTestId('export-failed').className).toContain('text-destructive')
    expect(screen.getByRole('button', { name: CTA_RETRY })).toBeTruthy()
  })

  it('удача снимает отказ и не оставляет его на экране', async () => {
    const failing = new Response('занято', { status: 429 })
    const ok = new Response('﻿Клиент;ИНН\n', {
      status: 200,
      headers: {
        'Content-Disposition': `attachment; filename*=UTF-8''${encodeURIComponent('Воронка 2026-09.csv')}`,
      },
    })
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValueOnce(failing).mockResolvedValueOnce(ok),
    )
    render(<ExportButton surface="deals" href={HREF} rows={6} />)

    fireEvent.click(screen.getByRole('button', { name: REPORT_EXPORT_ACCESSIBLE }))
    await waitFor(() => {
      expect(screen.getByText(REPORT_EXPORT_FAILED)).toBeTruthy()
    })

    fireEvent.click(screen.getByRole('button', { name: CTA_RETRY }))
    await waitFor(() => {
      expect(screen.queryByText(REPORT_EXPORT_FAILED)).toBeNull()
    })
  })

  it('имя файла берётся ИЗ ЗАГОЛОВКА сервера, а не собирается заново', async () => {
    const clicked: string[] = []
    const ok = new Response('﻿Стадия\n', {
      status: 200,
      headers: {
        'Content-Disposition': `attachment; filename*=UTF-8''${encodeURIComponent('Воронка 2026-09.csv')}`,
      },
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(ok))
    const create = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      clicked.push(this.download)
    })

    render(<ExportButton surface="deals" href={HREF} rows={6} />)
    fireEvent.click(screen.getByRole('button', { name: REPORT_EXPORT_ACCESSIBLE }))

    await waitFor(() => {
      expect(clicked).toEqual(['Воронка 2026-09.csv'])
    })
    create.mockRestore()
  })

  it('якорь НАЖИМАЕТСЯ из документа, и адрес объекта жив в момент нажатия (WR-08)', async () => {
    /*
      Две ловушки, и обе дают ТИХИЙ отказ: `failed` не взводится, человек видит
      успех и не видит файла.

      1. Якорь вне документа — часть браузеров не инициирует загрузку по
         `click()` у отсоединённого элемента.
      2. `revokeObjectURL`, вызванный синхронно сразу за `click()`, — в Firefox
         и Safari загрузка успевает не начаться.

      Рабочая машина фазы — Chromium, и на ней ОБА пути зелены. Значит узел
      обязан проверять не «файл скачался» (это неотличимо), а наблюдаемые
      свойства момента нажатия. Проверяются ровно они, и в этом его граница:
      узел утверждает форму вызова, а не поведение чужого браузера.

      Проба срывом: вернуть отсоединённый якорь и синхронный `revokeObjectURL`
      — краснеют обе половины по очереди.
    */
    const observed: Array<{ inDocument: boolean; revoked: number }> = []
    let revoked = 0
    const ok = new Response('﻿Стадия\n', {
      status: 200,
      headers: {
        'Content-Disposition': `attachment; filename*=UTF-8''${encodeURIComponent('Воронка.csv')}`,
      },
    })
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(ok))
    vi.stubGlobal('URL', {
      ...URL,
      createObjectURL: () => 'blob:проба',
      revokeObjectURL: () => {
        revoked += 1
      },
    })
    const clicking = vi
      .spyOn(HTMLAnchorElement.prototype, 'click')
      .mockImplementation(function (this: HTMLAnchorElement) {
        observed.push({ inDocument: document.body.contains(this), revoked })
      })

    render(<ExportButton surface="deals" href={HREF} rows={6} />)
    fireEvent.click(screen.getByRole('button', { name: REPORT_EXPORT_ACCESSIBLE }))

    await waitFor(() => expect(observed).toHaveLength(1))
    expect(observed[0]?.inDocument, 'якорь нажат ВНЕ документа: часть браузеров не начнёт загрузку').toBe(
      true,
    )
    expect(
      observed[0]?.revoked,
      'адрес объекта освобождён ДО нажатия: в Firefox и Safari файл не сохранится',
    ).toBe(0)

    // Освобождение всё-таки происходит — просто позже: иначе утечка блоба.
    await waitFor(() => expect(revoked).toBe(1))
    // И якорь в документе не остаётся: экран не копит невидимые ссылки.
    expect(document.querySelectorAll('a[download]')).toHaveLength(0)

    clicking.mockRestore()
  })

  it('адрес нажатия — РОВНО тот, что передан: второго места, где он собирается, нет', async () => {
    const calls: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn().mockImplementation((input: string) => {
        calls.push(input)
        return Promise.resolve(new Response('', { status: 429 }))
      }),
    )
    render(<ExportButton surface="deals" href="/api/deals/export?responsible=x" rows={6} />)
    fireEvent.click(screen.getByRole('button', { name: REPORT_EXPORT_ACCESSIBLE }))
    await waitFor(() => {
      expect(calls).toEqual(['/api/deals/export?responsible=x'])
    })
  })
})

describe('ExportButton — тип поверхности', () => {
  it('поверхность типизирована закрытым списком', () => {
    // Утверждение о ТИПЕ проверяет `tsc`; здесь остаётся утверждение о
    // значении — что union и константа не разошлись между собой.
    const surface: ExportSurface = 'reports.funnel'
    expect(EXPORT_SURFACES).toContain(surface)
  })
})

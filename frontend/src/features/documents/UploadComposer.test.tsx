/**
 * Экран 27 — одиннадцать состояний, по узлу на каждое.
 *
 * Перечень исчерпывающий, а не «основные»: состояние без узла — это состояние,
 * которое однажды покажут человеку и никто не заметит. Имена узлов НАЗЫВАЮТ
 * состояние, чтобы красное сообщение читалось без открытия файла.
 *
 * **Ответ сервера мокается на уровне `fetch`, а не на уровне модуля api.**
 * Подмена функций `api.ts` доказывала бы исправность подмены: форма ответа
 * проверяется на границе `json()`, и узел, не проходящий эту границу, её
 * проверку не исполняет.
 */

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { Button, buttonVariants } from '@/components/ui/button'
import { resetSession, useSession } from '@/features/auth/session'
import { useCardEditing } from '@/features/clients/editing'
import { UploadComposer } from '@/features/documents/UploadComposer'
import { UPLOAD_CAPABILITY, useUploadComposer } from '@/features/documents/api'
import {
  CTA_CANCEL,
  CTA_RETRY,
  UPLOAD_ALREADY,
  UPLOAD_ALREADY_CTA,
  UPLOAD_DROP_HINT,
  UPLOAD_FAILED_TITLE,
  UPLOAD_FIELD_LABEL,
  UPLOAD_FORMAT_BODY,
  UPLOAD_FORMAT_TITLE,
  UPLOAD_PICK_CTA,
  UPLOAD_SUBMIT_CTA,
  UPLOAD_SUBMIT_PENDING,
  UPLOAD_TOO_LARGE_BODY,
  UPLOAD_TOO_LARGE_TITLE,
} from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

const CLIENT = '11111111-1111-1111-1111-111111111111'
const EVENT = '22222222-2222-2222-2222-222222222222'

/** Предел и форматы — РОВНО в той форме, в какой их отдаёт сервер. */
const LIMITS = {
  // Число НАМЕРЕННО не равно боевому пределу: мок утверждает, что
  // поверхность рисует ТО, ЧТО ПРИСЛАЛ СЕРВЕР (`P8-28`), а не зашитую
  // константу: зеркало боевого числа прошло бы этот узел и при
  // захардкоженном пределе в компоненте, то есть измеряло бы ноль.
  max_bytes: 7 * 1024 * 1024,
  accepted: [{ mime: 'application/pdf', extension: '.pdf', label: 'PDF' }],
}

const STAGED = {
  content_hash: 'a'.repeat(64),
  size_bytes: 2_516_582,
  filename: 'Договор №17.pdf',
  mime: 'application/pdf',
}

function aFile(name = 'Договор №17.pdf', size = 2_516_582): File {
  const file = new File(['%PDF-1.7'], name, { type: 'application/pdf' })
  // `File` в jsdom берёт размер из содержимого; узлу нужен ОБЪЯВЛЕННЫЙ размер,
  // потому что предмет — подпись «2,4 МБ», а не длина фикстуры.
  Object.defineProperty(file, 'size', { value: size })
  return file
}

/** Ответ-заглушка в форме `Response`, которую читает `api.ts`. */
function answer(body: unknown, init: { status?: number; headers?: Record<string, string> } = {}) {
  const headers = new Headers(init.headers ?? {})
  return {
    ok: (init.status ?? 200) < 400,
    status: init.status ?? 200,
    headers,
    json: async () => body,
  }
}

type Routes = {
  readonly limits?: ReturnType<typeof answer>
  readonly staging?: ReturnType<typeof answer>
  readonly attach?: ReturnType<typeof answer>
}

function stubFetch(routes: Routes) {
  const calls: string[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      calls.push(url)
      if (url.includes('/documents/limits')) return routes.limits ?? answer(LIMITS)
      if (url.includes('/documents/staging')) return routes.staging ?? answer(STAGED)
      if (url.includes('/commands/document.attach')) return routes.attach ?? answer({})
      return answer({}, { status: 404 })
    }),
  )
  return calls
}

function open() {
  useUploadComposer.setState({ openFor: CLIENT, uploadedToken: 0 })
}

beforeEach(() => {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({
      user_id: '66666666-6666-6666-6666-666666666666',
      capabilities: [UPLOAD_CAPABILITY],
    }),
    failed: false,
    pending: false,
  })
  useCardEditing.setState({ clientId: null, open: [] })
  useUploadComposer.setState({ openFor: null, uploadedToken: 0 })
  stubFetch({})
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  resetSession()
})

/**
 * Классы, которыми акцентная кнопка отличается от нейтральной, — ИЗ РЕЕСТРА.
 *
 * Литерал `bg-accent` в узле был бы вторым домом знания о том, как выглядит
 * заливка, и краснел бы гейт дизайн-системы (правило 4: акцент дефицитен и
 * выдан по списку из пяти мест). Реестр вариантов и есть первый дом; разность
 * двух вариантов даёт ровно различитель и переживает переименование токена.
 */
const ACCENT_MARK: readonly string[] = (() => {
  const neutral = new Set(buttonVariants({ variant: 'default' }).split(/\s+/))
  return buttonVariants({ variant: 'accent' })
    .split(/\s+/)
    .filter((cls) => cls.length > 0 && !neutral.has(cls))
})()

const isAccented = (node: Element) =>
  ACCENT_MARK.every((cls) => node.classList.contains(cls))

const surface = () => document.querySelector('[data-slot="upload-composer"]')
const zone = () => document.querySelector('[data-slot="upload-drop-zone"]')
const fileRow = () => document.querySelector('[data-slot="upload-file-row"]')
const outcome = () => document.querySelector('[data-slot="upload-outcome"]')
const submit = () => screen.getByRole('button', { name: UPLOAD_SUBMIT_CTA }) as HTMLButtonElement
const input = () => document.querySelector('[data-slot="upload-file-input"]') as HTMLInputElement

/** Выбрать файл так, как это делает браузер: через `change` на нативном input. */
function choose(file: File) {
  Object.defineProperty(input(), 'files', { value: [file], configurable: true })
  fireEvent.change(input())
}

describe('Экран 27 — состояние 1: поверхность закрыта', () => {
  it('закрытая поверхность не рисует НИЧЕГО', () => {
    render(<UploadComposer clientId={CLIENT} />)
    expect(surface()).toBeNull()
  })

  it('поверхность, открытая на ДРУГОЙ карточке, здесь закрыта', () => {
    useUploadComposer.setState({ openFor: 'ffffffff-ffff-ffff-ffff-ffffffffffff' })
    render(<UploadComposer clientId={CLIENT} />)
    expect(surface()).toBeNull()
  })
})

describe('Экран 27 — состояние 2: открыта, файл не выбран', () => {
  it('зона выбора на месте, подпись над ней, «Загрузить» неактивна', () => {
    open()
    render(<UploadComposer clientId={CLIENT} />)

    expect(surface()).not.toBeNull()
    expect(screen.getByText(UPLOAD_FIELD_LABEL)).not.toBeNull()
    expect(screen.getByText(UPLOAD_DROP_HINT)).not.toBeNull()
    expect(zone()).not.toBeNull()
    expect(fileRow()).toBeNull()
    // Единственное законное `disabled` фазы: причина видна целиком — зона
    // выбора стоит прямо над кнопкой.
    expect(submit().disabled).toBe(true)
  })
})

describe('Экран 27 — состояние 3: файл выбран', () => {
  it('зона заменяется строкой файла, «Загрузить» становится активной', () => {
    open()
    render(<UploadComposer clientId={CLIENT} />)

    choose(aFile())

    expect(zone()).toBeNull()
    expect(fileRow()).not.toBeNull()
    expect(fileRow()?.textContent).toContain('Договор №17.pdf')
    // Формат и размер — словами человека, а не байтами.
    expect(fileRow()?.textContent).toContain('PDF')
    expect(fileRow()?.textContent).toContain('2,4 МБ')
    expect(submit().disabled).toBe(false)
  })

  it('имя файла с РАЗМЕТКОЙ рисуется ТЕКСТОМ, а не HTML (T-08-07-04)', () => {
    // Имя файла приносит браузер, и оно недоверенное: это первая поверхность
    // продукта, куда оно попадает. Узел берёт имя с угловыми скобками — то
    // есть ровно ту форму, которой отличается разметка от текста.
    open()
    render(<UploadComposer clientId={CLIENT} />)

    const nasty = '<script>alert(1)</script>.pdf'
    choose(aFile(nasty))

    expect(fileRow()?.textContent).toContain(nasty)
    expect(document.querySelector('script')).toBeNull()
    // И в разметке строки файла нет ни одного собственного тега: содержимое
    // приехало текстовым узлом.
    expect(fileRow()?.innerHTML).not.toContain('<script')
  })

  it('файл приходит и ПЕРЕТАСКИВАНИЕМ — оно добавление, а не единственный путь', () => {
    open()
    render(<UploadComposer clientId={CLIENT} />)

    fireEvent.drop(zone() as Element, { dataTransfer: { files: [aFile('КП.pdf')] } })

    expect(fileRow()?.textContent).toContain('КП.pdf')
  })
})

describe('Экран 27 — состояние 4: отправляется', () => {
  it('подпись кнопки — «Загружается», кнопки неактивны, «Отменить» СКРЫТА', async () => {
    open()
    // Ответ команды задерживается: состояние 4 наблюдаемо только пока запрос
    // в полёте, и узел на мгновенном ответе проверял бы состояние 5.
    const gate: { release: () => void } = { release: () => undefined }
    const held = new Promise<void>((resolve) => {
      gate.release = resolve
    })
    vi.stubGlobal(
      'fetch',
      vi.fn(async (request: RequestInfo | URL) => {
        const url = String(request)
        if (url.includes('/documents/limits')) return answer(LIMITS)
        if (url.includes('/documents/staging')) return answer(STAGED)
        await held
        return answer({})
      }),
    )
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile())

    fireEvent.click(submit())

    await waitFor(() =>
      expect(screen.getByRole('button', { name: UPLOAD_SUBMIT_PENDING })).not.toBeNull(),
    )
    expect(
      (screen.getByRole('button', { name: UPLOAD_SUBMIT_PENDING }) as HTMLButtonElement).disabled,
    ).toBe(true)
    // Отменять нечего: запрос уже ушёл.
    expect(screen.queryByRole('button', { name: CTA_CANCEL })).toBeNull()
    gate.release()
  })
})

describe('Экран 27 — состояние 5: загружено', () => {
  it('поверхность закрывается, и счётчик загрузок растёт — лента перечитает себя', async () => {
    open()
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile())

    fireEvent.click(submit())

    await waitFor(() => expect(useUploadComposer.getState().openFor).toBeNull())
    expect(useUploadComposer.getState().uploadedToken).toBe(1)
    // Отдельного «готово» нет: результат — это запись, а не сообщение о записи.
    expect(outcome()).toBeNull()
  })

  it('загрузка — ДВА запроса: стейджинг байтов и команда', async () => {
    open()
    const calls = stubFetch({})
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile())

    fireEvent.click(submit())

    await waitFor(() => expect(useUploadComposer.getState().openFor).toBeNull())
    expect(calls.some((url) => url.includes('/api/documents/staging'))).toBe(true)
    expect(calls.some((url) => url.includes('/api/commands/document.attach'))).toBe(true)
  })
})

describe('Экран 27 — состояние 6: файл уже загружен', () => {
  const conflict = () =>
    stubFetch({
      attach: answer(
        { detail: 'Этот файл уже загружен 14.03.2025' },
        {
          status: 409,
          headers: {
            'X-Error-Code': 'already_attached',
            'X-Document-Attached-At': '2025-03-14T09:00:00+00:00',
            'X-Document-Event-Id': EVENT,
          },
        },
      ),
    })

  it('строка исхода называет ДАТУ, поверхность остаётся открытой', async () => {
    open()
    conflict()
    render(<UploadComposer clientId={CLIENT} onOpenEvent={() => undefined} />)
    choose(aFile())

    fireEvent.click(submit())

    await waitFor(() => expect(outcome()).not.toBeNull())
    expect(screen.getByText(UPLOAD_ALREADY('14 марта 2025'))).not.toBeNull()
    // ПОВЕРХНОСТЬ ОСТАЁТСЯ: результат живёт в ней, а не в тосте.
    expect(useUploadComposer.getState().openFor).toBe(CLIENT)
    expect(surface()).not.toBeNull()
    // И файл остаётся выбранным — человек видит, о каком именно файле речь.
    expect(fileRow()).not.toBeNull()
  })

  it('строка исхода НЕ исчезает сама — ни по таймеру, ни по перерисовке', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    open()
    conflict()
    render(<UploadComposer clientId={CLIENT} onOpenEvent={() => undefined} />)
    choose(aFile())
    fireEvent.click(submit())
    await waitFor(() => expect(outcome()).not.toBeNull())

    // Тост `sonner` исчез бы за несколько секунд, то есть сказал бы и замолк.
    // Человек, отошедший от экрана, получил бы ту же тишину, которую невозможно
    // отличить от успеха (P8-05).
    vi.advanceTimersByTime(60_000)

    expect(outcome()).not.toBeNull()
    expect(screen.getByText(UPLOAD_ALREADY('14 марта 2025'))).not.toBeNull()
    vi.useRealTimers()
  })

  it('действие ведёт в СУЩЕСТВУЮЩУЮ запись адресом события', async () => {
    open()
    conflict()
    const opened: string[] = []
    render(<UploadComposer clientId={CLIENT} onOpenEvent={(id) => opened.push(id)} />)
    choose(aFile())
    fireEvent.click(submit())
    await waitFor(() => expect(outcome()).not.toBeNull())

    fireEvent.click(screen.getByRole('button', { name: UPLOAD_ALREADY_CTA }))

    expect(opened).toEqual([EVENT])
    // Нажатие ЗАКРЫВАЕТ поверхность: человек уходит смотреть запись.
    expect(useUploadComposer.getState().openFor).toBeNull()
  })

  it('адреса записи нет ⇒ действия нет — кнопки в никуда не бывает', async () => {
    open()
    stubFetch({
      attach: answer(
        { detail: 'Этот файл уже загружен 14.03.2025' },
        {
          status: 409,
          headers: {
            'X-Error-Code': 'already_attached',
            'X-Document-Attached-At': '2025-03-14T09:00:00+00:00',
          },
        },
      ),
    })
    render(<UploadComposer clientId={CLIENT} onOpenEvent={() => undefined} />)
    choose(aFile())

    fireEvent.click(submit())

    await waitFor(() => expect(outcome()).not.toBeNull())
    // Строка ГОВОРИТ по-прежнему — молчит только действие.
    expect(screen.getByText(UPLOAD_ALREADY('14 марта 2025'))).not.toBeNull()
    expect(screen.queryByRole('button', { name: UPLOAD_ALREADY_CTA })).toBeNull()
  })
})

describe('Экран 27 — состояние 7: формат не принимается', () => {
  it('отказ называет форматы СПИСКОМ С СЕРВЕРА, файл остаётся выбранным', async () => {
    open()
    stubFetch({
      staging: answer(
        { detail: 'Этот формат файла не принимается' },
        { status: 415, headers: { 'X-Error-Code': 'unsupported_format' } },
      ),
    })
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile('скан.tiff'))

    fireEvent.click(submit())

    await waitFor(() => expect(outcome()).not.toBeNull())
    expect(screen.getByText(UPLOAD_FORMAT_TITLE)).not.toBeNull()
    expect(screen.getByText(UPLOAD_FORMAT_BODY('PDF'))).not.toBeNull()
    // Файл остаётся выбранным: человек видит, что именно отвергли.
    expect(fileRow()?.textContent).toContain('скан.tiff')
  })
})

describe('Экран 27 — состояние 8: файл больше предела', () => {
  it('отказ называет ПРЕДЕЛ С СЕРВЕРА и то единственное, что можно сделать', async () => {
    open()
    stubFetch({
      staging: answer(
        { detail: 'Файл больше допустимого размера' },
        { status: 413, headers: { 'X-Error-Code': 'too_large' } },
      ),
    })
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile('огромный.pdf', 40 * 1024 * 1024))

    fireEvent.click(submit())

    await waitFor(() => expect(outcome()).not.toBeNull())
    expect(screen.getByText(UPLOAD_TOO_LARGE_TITLE('7 МБ'))).not.toBeNull()
    expect(screen.getByText(UPLOAD_TOO_LARGE_BODY)).not.toBeNull()
  })
})

describe('Экран 27 — состояние 9: загрузка не удалась', () => {
  it('отказ говорит про ФАЙЛ и несёт «Повторить»', async () => {
    open()
    stubFetch({ attach: answer({ detail: 'что-то пошло не так' }, { status: 500 }) })
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile())

    fireEvent.click(submit())

    await waitFor(() => expect(outcome()).not.toBeNull())
    expect(screen.getByText(UPLOAD_FAILED_TITLE)).not.toBeNull()
    expect(screen.getByRole('button', { name: CTA_RETRY })).not.toBeNull()
  })

  it('ответ НЕ ТОЙ ФОРМЫ даёт отказ, а не падение внутри отрисовки', async () => {
    // Это нашла проба в `07-15`, и падение унесло полку целиком: `response.json()`
    // — граница, за которой типов нет.
    open()
    stubFetch({ staging: answer(['совсем не то']) })
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile())

    fireEvent.click(submit())

    await waitFor(() => expect(outcome()).not.toBeNull())
    expect(screen.getByText(UPLOAD_FAILED_TITLE)).not.toBeNull()
    expect(surface()).not.toBeNull()
  })
})

describe('Экран 27 — состояние 10: нет права', () => {
  it('поверхность не спрашивает лимиты, когда закрыта, а кнопку в шапке даёт право', () => {
    // Само состояние 10 живёт в шапке карточки (`CardHeaderActions`): нет права
    // — нет и кнопки, а значит поверхность не открывается вовсе. Здесь
    // утверждается вторая половина: закрытая поверхность не ходит в сеть.
    const calls = stubFetch({})
    render(<UploadComposer clientId={CLIENT} />)
    expect(calls).toEqual([])
  })
})

describe('Экран 27 — состояние 11: открыт другой редактор', () => {
  it('заливка уходит ЕМУ, а «Загрузить» становится нейтральной', async () => {
    open()
    render(<UploadComposer clientId={CLIENT} />)
    await waitFor(() => expect(useCardEditing.getState().open).toContain('upload'))
    // Обстановка обязана содержать ДВУХ живых претендентов: безусловная заливка
    // на одном даёт «expected 2 to be 1» и красит узел сама (урок `07-16`).
    expect(isAccented(submit())).toBe(true)

    useCardEditing.getState().openEditor(CLIENT, 'requisites')

    await waitFor(() => expect(isAccented(submit())).toBe(false))
  })

  it('на экране РОВНО ОДНА заливка при двух открытых редакторах', async () => {
    open()
    render(
      <div>
        <UploadComposer clientId={CLIENT} />
        {/* Второй «редактор» — настоящая кнопка, чей вариант считает тот же
            селектор: узел проверяет ПРАВИЛО, а не один компонент. */}
        <OtherEditor />
      </div>,
    )
    await waitFor(() => expect(useCardEditing.getState().open).toContain('upload'))

    const accented = [...document.querySelectorAll('button')].filter(isAccented)
    expect(accented.length).toBe(1)
  })
})

describe('Экран 27 — доступность и форма', () => {
  it('нативный input существует, достижим клавиатурой и назван кнопкой', () => {
    open()
    render(<UploadComposer clientId={CLIENT} />)

    const native = input()
    expect(native).not.toBeNull()
    expect(native.type).toBe('file')
    // Скрыт ВИЗУАЛЬНО, а не снят с последовательности табуляции: `hidden` и
    // `display:none` сделали бы интерфейс доступным только мышью.
    expect(native.className).toContain('sr-only')
    expect(native.hasAttribute('hidden')).toBe(false)
    expect(native.disabled).toBe(false)

    const clicked = vi.spyOn(native, 'click')
    fireEvent.click(screen.getByRole('button', { name: UPLOAD_PICK_CTA }))
    expect(clicked).toHaveBeenCalled()
  })

  it('ни одного числового литерала предела размера в дереве документов', async () => {
    // Предел приезжает с сервера (`P8-28`), и число-зеркало здесь разошлось бы
    // с ним молча в день, когда предел изменят.
    const modules = import.meta.glob('/src/features/documents/*.{ts,tsx}', {
      query: '?raw',
      import: 'default',
      eager: true,
    }) as Record<string, string>
    const sources = Object.entries(modules).filter(([path]) => !path.includes('.test.'))
    expect(sources.length).toBeGreaterThan(0)
    for (const [path, source] of sources) {
      expect(source, path).not.toMatch(/20\s*\*\s*1024/)
      expect(source, path).not.toMatch(/20 МБ/)
      // Десятичная форма потолка ЗДЕСЬ не пишется: узел, стерегущий литерал,
      // сам бы стал его копией — и краснел бы гейт бэкенда
      // `test_the_frontend_carries_no_copy_of_the_ceiling`, сканирующий ВЕСЬ
      // frontend/src, включая тесты. Десятичную форму держит он.
    }
  })

  it('исход получает ФОКУС, а не третий живой регион', async () => {
    open()
    stubFetch({ attach: answer({ detail: 'нет' }, { status: 500 }) })
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile())

    fireEvent.click(submit())

    await waitFor(() => expect(outcome()).not.toBeNull())
    // На карточке уже два `aria-live` (панель ASK, очередь исходящих); третий
    // перекрикивал бы оба (P8-30).
    expect(document.activeElement).toBe(outcome())
    expect(outcome()?.getAttribute('aria-live')).toBeNull()
  })

  it('«Загрузить документ» и «Загрузить» — РАЗНЫЕ имена, и в поверхности только второе', () => {
    open()
    render(<UploadComposer clientId={CLIENT} />)
    // Два элемента с одинаковым доступным именем на одном экране роняют
    // `getByRole` в узлах и strict mode Playwright в e2e.
    expect(screen.queryByRole('button', { name: 'Загрузить документ' })).toBeNull()
    expect(screen.getByRole('button', { name: UPLOAD_SUBMIT_CTA })).not.toBeNull()
  })

  it('подтверждения загрузки НЕТ — ни диалога, ни вопроса', async () => {
    open()
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile())

    fireEvent.click(submit())

    await waitFor(() => expect(useUploadComposer.getState().openFor).toBeNull())
    // Загрузка идемпотентна по хэшу: повтор безвреден по построению, и вопрос
    // «вы уверены?» о собственном свежем выборе — определение rubber-stamping.
    expect(document.querySelector('[role="dialog"]')).toBeNull()
    expect(document.querySelector('[role="alertdialog"]')).toBeNull()
  })

  it('полосы прогресса нет — и условие её появления названо числом в SUMMARY', async () => {
    open()
    render(<UploadComposer clientId={CLIENT} />)
    choose(aFile())

    fireEvent.click(submit())

    expect(document.querySelector('[role="progressbar"]')).toBeNull()
    await waitFor(() => expect(useUploadComposer.getState().openFor).toBeNull())
  })
})

/**
 * Второй живой претендент на заливку: форма его та же, что у редакторов полки.
 *
 * Настоящая `Button` с настоящим вариантом, а не подставленный класс: узел
 * проверяет ПРАВИЛО «на экране ровно одна заливка», и второй претендент,
 * нарисованный литералом, доказывал бы исправность литерала.
 */
function OtherEditor() {
  const owner = useCardEditing((state) => state.open.at(-1) ?? null)
  const openEditor = useCardEditing((state) => state.openEditor)
  if (useCardEditing.getState().open.includes('requisites') === false) {
    // Регистрируется ОДИН раз, при первом рендере: узел проверяет правило на
    // двух ЖИВЫХ поверхностях, а не на одной с подставленным состоянием.
    queueMicrotask(() => openEditor(CLIENT, 'requisites'))
  }
  return (
    <Button type="button" variant={owner === 'requisites' ? 'accent' : 'default'}>
      Сохранить
    </Button>
  )
}

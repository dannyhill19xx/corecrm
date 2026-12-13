/**
 * Экран 39 — диалог «Что объединится»: два списка последствий, и второй так же
 * обязателен, как первый.
 *
 * **Числа сухого прогона НЕСИММЕТРИЧНЫ намеренно.** Узел «Поменять местами
 * пересчитывает» на симметричном наборе зелен ПО СОВПАДЕНИЮ и молчит о том,
 * ради чего написан: экран, переставляющий подписи и оставляющий числа, пройдёт
 * его. Здесь у одной стороны 1 248 записей истории и три лица, у другой — 40 и
 * одно, и после обмена на экране обязаны появиться ДРУГИЕ числа.
 *
 * **`D-10-25` закрывается здесь.** Контракт печатал счётчик истории в блоке
 * «Перенесётся», а замер `10-17` показал, что история НЕ переезжает:
 * `public.history_event` отказывает в переводе физически
 * (`ERROR: public.history_event append-only`), и девять рёбер из двенадцати
 * ссылок переезжают, а три журнала остаются. Ответ сухого прогона несёт это
 * различие полями `moves` и `keeps` ИМЕННО ЗАТЕМ, чтобы экран не мог напечатать
 * ложную подпись, не написав её руками. Узлы ниже утверждают обе половины: в
 * «Перенесётся» счётчика истории НЕТ, и он есть под своим честным заголовком.
 */

import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  MERGE_COMMAND,
  type DuplicateCandidate,
  type MergePreview,
} from '@/features/duplicates/api'
import { MergeDialog, MERGE_DIALOG_WIDTH } from '@/features/duplicates/MergeDialog'
import {
  CTA_CANCEL,
  MERGED_TOAST,
  MERGE_ABSORBED_FATE,
  MERGE_CTA,
  MERGE_DIALOG_BODY,
  MERGE_DIALOG_TITLE,
  MERGE_GUARANTEE,
  MERGE_SIDE_ABSORBED,
  MERGE_SIDE_KEEP,
  MERGE_SIDE_ROW,
  MERGE_STAYS_RECORDS,
  MERGE_STAYS_TITLE,
  MERGE_SWAP_CTA,
  MERGE_TRANSFER_CONTACTS,
  MERGE_TRANSFER_DEALS,
  MERGE_TRANSFER_IDENTITIES,
  MERGE_TRANSFER_TITLE,
} from '@/lib/copy'
import { formatDate } from '@/lib/datetime'

/* --------------------------- Фикстуры ответа ------------------------------ */

const BIG_ID = '11111111-1111-1111-1111-111111111111'
const SMALL_ID = '22222222-2222-2222-2222-222222222222'
const BIG_NAME = 'ООО «Ромашка»'
const SMALL_NAME = 'Ромашка'
const BIG_CREATED = '2024-03-03T09:00:00Z'
const SMALL_CREATED = '2025-07-11T09:00:00Z'

const CANDIDATE: DuplicateCandidate = {
  left: { id: BIG_ID, name: BIG_NAME, tax_id: '5024889912', created_at: BIG_CREATED },
  right: { id: SMALL_ID, name: SMALL_NAME, tax_id: null, created_at: SMALL_CREATED },
  reasons: [{ kind: 'proba', value: 'ZNACHENIE', label: 'Причина-проба: ZNACHENIE' }],
}

/** Поглощается МЕЛКАЯ сторона: истории 40, лицо одно, сделок нет. */
const ABSORB_SMALL: MergePreview = {
  events: 40,
  contacts: 1,
  identities: 1,
  deals: 0,
  moves: { 'public.contact': 1, 'app.deal': 0 },
  keeps: { 'public.history_event': 40 },
}

/** Поглощается КРУПНАЯ сторона: истории 1 248, лиц три, сделка одна. */
const ABSORB_BIG: MergePreview = {
  events: 1248,
  contacts: 3,
  identities: 2,
  deals: 1,
  moves: { 'public.contact': 3, 'app.deal': 1 },
  keeps: { 'public.history_event': 1248 },
}

/* ------------------------------ Мок сети ---------------------------------- */

let commandStatus = 200
let previewStatus = 200

const previewCalls: string[] = []
const commandCalls: { url: string; body: string; key: string | null }[] = []

function stubFetch() {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    if (url.startsWith('/api/duplicates/preview')) {
      previewCalls.push(url)
      if (previewStatus !== 200) {
        return {
          ok: false,
          status: previewStatus,
          headers: new Headers(),
          json: async () => ({ detail: 'Такой записи нет' }),
        }
      }
      const absorb = new URL(url, 'https://probe.test').searchParams.get('absorb')
      return {
        ok: true,
        status: 200,
        json: async () => (absorb === SMALL_ID ? ABSORB_SMALL : ABSORB_BIG),
      }
    }
    if (url.startsWith('/api/commands/')) {
      const headers = new Headers((init?.headers ?? {}) as HeadersInit)
      commandCalls.push({
        url,
        body: String(init?.body ?? ''),
        key: headers.get('Idempotency-Key'),
      })
      if (commandStatus === 200) return { ok: true, status: 200, json: async () => ({}) }
      return {
        ok: false,
        status: commandStatus,
        headers: new Headers(),
        json: async () => ({ detail: 'Такой записи нет' }),
      }
    }
    return { ok: false, status: 404, json: async () => ({}) }
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function slot(name: string): HTMLElement | null {
  return document.querySelector(`[data-slot="${name}"]`)
}

function slots(name: string): HTMLElement[] {
  return Array.from(document.querySelectorAll(`[data-slot="${name}"]`))
}

const merged: string[] = []
const rejected: string[] = []
const closed: boolean[] = []

async function mounted() {
  render(
    <MergeDialog
      candidate={CANDIDATE}
      open
      onOpenChange={(next) => closed.push(next)}
      onMerged={(name) => merged.push(name)}
      onRejected={(reason) => rejected.push(reason)}
    />,
  )
  await waitFor(() => expect(slot('merge-transfer')).not.toBeNull())
}

function transferText(): string {
  return slots('merge-transfer-row')
    .map((row) => row.textContent ?? '')
    .join('\n')
}

beforeEach(() => {
  commandStatus = 200
  previewStatus = 200
  previewCalls.length = 0
  commandCalls.length = 0
  merged.length = 0
  rejected.length = 0
  closed.length = 0
  stubFetch()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('Экран 39 — диалог «Что объединится»', () => {
  it('это ВЫБОР ПРЕДМЕТА: Dialog шириной 560, а не тревога', async () => {
    await mounted()
    expect(screen.getByText(MERGE_DIALOG_TITLE)).toBeTruthy()
    expect(screen.getByText(MERGE_DIALOG_BODY)).toBeTruthy()
    const dialog = slot('merge-dialog') as HTMLElement
    expect(
      dialog.getAttribute('role'),
      'alertdialog сообщал бы тревогу: объединение обратимо и ничего не теряет',
    ).not.toBe('alertdialog')
    expect(dialog.className).toContain(`w-[${MERGE_DIALOG_WIDTH}px]`)
  })

  it('фокус по умолчанию — «Отмена», и Esc закрывает', async () => {
    await mounted()
    await waitFor(() => expect(document.activeElement).toBe(slot('merge-cancel')))
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Escape' })
    await waitFor(() => expect(closed).toContain(false))
  })

  it('блок 1 — стороны названы и подписаны: юрлицо, ИНН, дата заведения', async () => {
    await mounted()
    expect(screen.getByText(MERGE_SIDE_KEEP)).toBeTruthy()
    expect(screen.getByText(MERGE_SIDE_ABSORBED)).toBeTruthy()
    expect(slot('merge-side-keep')?.textContent).toBe(
      MERGE_SIDE_ROW(BIG_NAME, '5024889912', formatDate(BIG_CREATED) ?? ''),
    )
    expect(slot('merge-side-absorb')?.textContent).toBe(
      MERGE_SIDE_ROW(SMALL_NAME, '—', formatDate(SMALL_CREATED) ?? ''),
    )
  })

  it('блок 2 «Перенесётся» — ТРИ строки, и счётчика истории среди них НЕТ (D-10-25)', async () => {
    await mounted()
    const rows = slots('merge-transfer-row')
    expect(rows).toHaveLength(3)
    expect(transferText()).toContain(MERGE_TRANSFER_CONTACTS(ABSORB_SMALL.contacts))
    expect(transferText()).toContain(MERGE_TRANSFER_IDENTITIES(ABSORB_SMALL.identities))
    expect(transferText()).toContain(MERGE_TRANSFER_DEALS(ABSORB_SMALL.deals))
    expect(screen.getByText(MERGE_TRANSFER_TITLE)).toBeTruthy()
    expect(
      transferText(),
      'история НЕ переезжает: public.history_event отказывает в переводе физически, ' +
        'и напечатанная под «Перенесётся» она была бы ложной подписью',
    ).not.toContain(MERGE_STAYS_RECORDS(ABSORB_SMALL.events))
  })

  it('блок 3 — счётчик истории под заголовком, который называет ОБЕ карточки', async () => {
    // `D-10-25` закрыт исходом 1: строки истории остаются на поглощённой
    // карточке (append-only), а ЧИТАЮТСЯ с сохранённой. Заголовок обязан
    // сказать оба факта — иначе он полуправда в одну из двух сторон:
    // «останется там» читается как «здесь этого не будет», а «перенесётся»
    // обещает перенос, которого не происходит.
    await mounted()
    expect(screen.getByText(MERGE_STAYS_TITLE(SMALL_NAME, BIG_NAME))).toBeTruthy()
    const heading = slot('merge-stays')?.textContent ?? ''
    expect(heading, 'поглощаемая карточка не названа: «останется» не к чему отнести').toContain(
      SMALL_NAME,
    )
    expect(
      heading,
      'сохранённая карточка не названа: человек не узнает, что история будет видна на ней',
    ).toContain(BIG_NAME)
    expect(slot('merge-stays-row')?.textContent).toBe(MERGE_STAYS_RECORDS(ABSORB_SMALL.events))
  })

  it('блок 4 — ОБЕ строки гарантии на месте: без них объединение читается как удаление', async () => {
    await mounted()
    expect(
      slot('merge-guarantee-rows')?.textContent,
      'CLIENT-08 на экране: «ни одна строка не удаляется»',
    ).toBe(MERGE_GUARANTEE)
    expect(
      slot('merge-guarantee-fate')?.textContent,
      'вторая строка называет судьбу поглощённой — она остаётся и будет помечена',
    ).toBe(MERGE_ABSORBED_FATE(SMALL_NAME))
  })

  it('«Поменять местами» спрашивает ручку ЗАНОВО, и числа МЕНЯЮТСЯ', async () => {
    await mounted()
    expect(previewCalls).toHaveLength(1)
    expect(previewCalls[0]).toContain(`absorb=${SMALL_ID}`)
    expect(transferText()).toContain(MERGE_TRANSFER_CONTACTS(1))

    fireEvent.click(screen.getByRole('button', { name: MERGE_SWAP_CTA }))

    await waitFor(() => expect(previewCalls).toHaveLength(2))
    expect(previewCalls[1], 'обмен сторонами — это другой ВОПРОС, а не другая подпись').toContain(
      `absorb=${BIG_ID}`,
    )
    await waitFor(() =>
      expect(transferText()).toContain(MERGE_TRANSFER_CONTACTS(ABSORB_BIG.contacts)),
    )
    // Подписи сторон поменялись вместе с числами, а не отдельно от них.
    expect(slot('merge-side-keep')?.textContent).toContain(SMALL_NAME)
    expect(slot('merge-side-absorb')?.textContent).toContain(BIG_NAME)
    expect(slot('merge-stays-row')?.textContent).toBe(MERGE_STAYS_RECORDS(ABSORB_BIG.events))
    // Заголовок второго блока обменялся сторонами ВМЕСТЕ с числами: обе
    // карточки в нём названы, и перепутать их местами — это отдельная ложь.
    expect(screen.getByText(MERGE_STAYS_TITLE(BIG_NAME, SMALL_NAME))).toBeTruthy()
  })

  it('деструктива нет, флажка «больше не спрашивать» нет, акцентная заливка РОВНО ОДНА', async () => {
    await mounted()
    expect(document.querySelectorAll('.bg-destructive')).toHaveLength(0)
    expect(document.querySelectorAll('input[type="checkbox"]')).toHaveLength(0)
    expect(document.querySelectorAll('[role="checkbox"]')).toHaveLength(0)
    expect(document.querySelectorAll('.bg-accent')).toHaveLength(1)
    expect((slot('merge-confirm') as HTMLElement).className).toContain('bg-accent')
  })

  it('«Объединить» шлёт команду В ВЫБРАННОМ направлении и с ключом идемпотентности', async () => {
    await mounted()
    fireEvent.click(screen.getByRole('button', { name: MERGE_CTA }))

    await waitFor(() => expect(commandCalls).toHaveLength(1))
    expect(commandCalls[0].url).toBe(`/api/commands/${MERGE_COMMAND}`)
    expect(commandCalls[0].key).toBeTruthy()
    const sent = JSON.parse(commandCalls[0].body) as Record<string, string>
    expect(sent.keep_id).toBe(BIG_ID)
    expect(sent.absorb_id).toBe(SMALL_ID)
    await waitFor(() => expect(merged).toEqual([BIG_NAME]))
    expect(MERGED_TOAST(BIG_NAME)).toContain(BIG_NAME)
  })

  it('отказ приходит ОТВЕТОМ сервера и показывается ОТДЕЛЬНЫМ слоем (P6-06)', async () => {
    await mounted()
    commandStatus = 404
    fireEvent.click(screen.getByRole('button', { name: MERGE_CTA }))

    await waitFor(() => expect(rejected).toEqual(['Такой записи нет']))
    // Две новости не склеены в один слой: диалог ЗАКРЫВАЕТСЯ, а причина уходит
    // владельцу. Напечатанная внутри открытого диалога, она была бы второй
    // новостью поверх первой.
    expect(closed).toContain(false)
    expect(slot('merge-dialog')?.textContent ?? '').not.toContain('Такой записи нет')
  })

  it('отказ СУХОГО ПРОГОНА не оставляет диалог с выдуманными числами', async () => {
    previewStatus = 404
    render(
      <MergeDialog
        candidate={CANDIDATE}
        open
        onOpenChange={(next) => closed.push(next)}
        onMerged={(name) => merged.push(name)}
        onRejected={(reason) => rejected.push(reason)}
      />,
    )
    await waitFor(() => expect(rejected).toEqual(['Такой записи нет']))
    expect(slot('merge-transfer'), 'блок последствий без последствий — это ноль вместо ответа')
      .toBeNull()
    expect(screen.queryByRole('button', { name: MERGE_CTA })).toBeNull()
    expect(CTA_CANCEL).toBeTruthy()
  })
})

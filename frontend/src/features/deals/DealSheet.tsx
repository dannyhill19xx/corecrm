/**
 * Sheet «Новая сделка» — боковой слой карточки клиента (Экран 35).
 *
 * ## Анатомия повторяет `CustomFieldSheet` без изобретений
 *
 * Подпись над полем, одна первичная кнопка, отмена ghost. Ширину задаёт общий
 * `SheetContent`, и своего числа у этого файла нет ни одного: «два Sheet об
 * объектах настройки не имеют права быть разной ширины».
 *
 * ## Имя обязательно, сумма и валюта — нет (P10-09)
 *
 * Сделка без суммы — нормальное состояние начала переговоров, и требовать её на
 * заведении значило бы требовать число, которого ещё не назвали. Сделка без
 * имени — карточка, которую нельзя опознать на доске.
 *
 * ## «Стадия» и «Клиент» — ЗНАЧЕНИЯ, а не управления
 *
 * `CreateDeal` принимает `deal_id`, `client_id`, `title` и необязательную пару
 * `amount`/`currency` — стадии в команде НЕТ: сделка встаёт на первую живую
 * стадию воронки сама (план `10-06`), а клиент задан адресом карточки, с
 * которой слой открыт. Селект стадии здесь был бы управлением, не доезжающим до
 * команды, — то есть обещанием экрана, которого он не сдержит (правило «нет
 * обработчика — нет и кнопки», прочитанное с другого конца). Оба значения при
 * этом ПОКАЗАНЫ: человек обязан знать, куда встанет сделка и чья она.
 *
 * ## Двойное нажатие: кнопка БЛОКИРУЕТСЯ на время запроса
 *
 * Решение записано здесь, потому что альтернатива — другой продукт. Ключ
 * идемпотентности строится ВНУТРИ вызова, свой на каждое нажатие (`api.ts`,
 * `runCommand`): это правильно для двух НАМЕРЕННЫХ заведений подряд и ровно
 * поэтому не спасает от двойного клика — два запроса с разными ключами завели
 * бы ДВЕ сделки. Спасает блокировка, и она же честна: пока запрос идёт,
 * нажимать нечего.
 *
 * ## Шестой издатель `accentOwner`
 *
 * Пока слой открыт, акцент принадлежит ему ({@link SECTION_DEAL}), а «Написать
 * заметку» в шапке карточки нейтральна (D-22). Механика P8-04 без единой новой
 * строки: одна константа и одно её издание.
 */

import { useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import {
  Sheet,
  SheetContent,
  SheetFooter,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet'
import { SECTION_DEAL, useCardEditing } from '@/features/clients/editing'
import { type StageRef, createDeal } from '@/features/deals/api'
import {
  CTA_CANCEL,
  DEAL_AMOUNT_NOT_A_NUMBER,
  DEAL_CREATE_CTA,
  DEAL_FIELD_AMOUNT,
  DEAL_FIELD_CLIENT,
  DEAL_FIELD_CURRENCY,
  DEAL_FIELD_STAGE,
  DEAL_FIELD_TITLE,
  DEAL_NEW_TITLE,
  DEAL_TITLE_REQUIRED,
  EMPTY_VALUE,
} from '@/lib/copy'
import { normaliseAmount } from '@/lib/money'

export interface DealSheetProps {
  readonly open: boolean
  readonly clientId: string
  /** Имя клиента: строка «Клиент» слоя и ничего больше. */
  readonly clientName: string
  /** Стадии воронки: первая живая — та, на которую встанет сделка. */
  readonly stages: readonly StageRef[]
  readonly onOpenChange: (open: boolean) => void
  /** Сделка заведена: блок перечитывает себя. */
  readonly onCreated: () => void
  /** Отказ команды словами СЕРВЕРА. Текст отказа продукт не сочиняет. */
  readonly failure?: string | null
}

export function DealSheet({
  open,
  clientId,
  clientName,
  stages,
  onOpenChange,
  onCreated,
  failure = null,
}: DealSheetProps) {
  const [title, setTitle] = useState('')
  const [amount, setAmount] = useState('')
  const [currency, setCurrency] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const openEditor = useCardEditing((state) => state.openEditor)
  const closeEditor = useCardEditing((state) => state.closeEditor)

  /*
    ШЕСТОЙ ИЗДАТЕЛЬ АКЦЕНТА. Регистрируется, только когда слой ДЕЙСТВИТЕЛЬНО
    открыт: издатель без своей кнопки снял бы акцент с «Написать заметку» и
    оставил экран с НУЛЁМ заливок (урок `07-16`).
  */
  useEffect(() => {
    if (!open) return
    openEditor(clientId, SECTION_DEAL)
    return () => closeEditor(SECTION_DEAL)
  }, [open, clientId, openEditor, closeEditor])

  /** Первая живая стадия — туда встанет сделка, и это ЗНАЧЕНИЕ, не выбор. */
  const landing = stages.length === 0 ? null : stages[0]

  const reset = () => {
    setTitle('')
    setAmount('')
    setCurrency('')
    setError(null)
  }

  const submit = async () => {
    if (busy) return
    const trimmed = title.trim()
    if (trimmed === '') {
      setError(DEAL_TITLE_REQUIRED)
      return
    }
    setError(null)
    setBusy(true)
    try {
      /*
        Сумма и валюта уезжают ТОЛЬКО когда они введены. Пустая строка,
        приведённая к нулю, утверждала бы, что сумма известна и равна нулю, —
        а это состояние 6 Экрана 35, другое по смыслу (§ Деньги).

        Непрочитанная сумма — ОТКАЗ СЛОВОМ, а не молчаливый выброс ключа
        (`WR-07`). И разбор идёт по ВСЕМ разделителям, а не по первому:
        `String.replace` со строкой-образцом меняет только первое вхождение,
        поэтому «1 234,56», «1,234.56» и «450 000,00» давали `NaN` — а
        последнюю форму продукт печатает САМ через `formatAmount`, то есть
        круг «увидел сумму → вернулся в форму → ввёл её же» ломался о
        собственный вывод продукта.
      */
      const raw = amount.trim()
      const parsed = raw === '' ? null : Number(normaliseAmount(raw))
      if (parsed !== null && !Number.isFinite(parsed)) {
        setError(DEAL_AMOUNT_NOT_A_NUMBER)
        setBusy(false)
        return
      }
      await createDeal({
        client_id: clientId,
        title: trimmed,
        ...(parsed === null ? {} : { amount: parsed }),
        ...(currency.trim() === '' ? {} : { currency: currency.trim().toUpperCase() }),
      })
      reset()
      onOpenChange(false)
      onCreated()
    } catch (failed: unknown) {
      setError(failed instanceof Error ? failed.message : null)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Sheet
      open={open}
      onOpenChange={(next) => {
        if (!next) reset()
        onOpenChange(next)
      }}
    >
      <SheetContent aria-describedby={undefined} data-slot="deal-sheet">
        <SheetHeader>
          <SheetTitle>{DEAL_NEW_TITLE}</SheetTitle>
        </SheetHeader>

        <div className="flex flex-col gap-md">
          <div className="flex flex-col gap-xs">
            <Label htmlFor="deal-title">{DEAL_FIELD_TITLE}</Label>
            <Input
              id="deal-title"
              value={title}
              disabled={busy}
              aria-invalid={error === DEAL_TITLE_REQUIRED ? true : undefined}
              onChange={(event) => setTitle(event.target.value)}
            />
          </div>

          <div className="flex flex-col gap-xs">
            <Label htmlFor="deal-amount">{DEAL_FIELD_AMOUNT}</Label>
            {/* `.num` — суммы набираются табличными цифрами везде в продукте. */}
            <Input
              id="deal-amount"
              value={amount}
              inputMode="decimal"
              disabled={busy}
              className="num"
              onChange={(event) => setAmount(event.target.value)}
            />
          </div>

          <div className="flex flex-col gap-xs">
            <Label htmlFor="deal-currency">{DEAL_FIELD_CURRENCY}</Label>
            <Input
              id="deal-currency"
              value={currency}
              disabled={busy}
              onChange={(event) => setCurrency(event.target.value)}
            />
          </div>

          {/*
            ДВА ЗНАЧЕНИЯ, А НЕ ДВА УПРАВЛЕНИЯ — разбор в докстроке файла.
            Подпись и значение, как у строки реквизита: `Label` без `htmlFor`
            здесь был бы подписью, ведущей в никуда, поэтому подпись — обычный
            текст, а не элемент формы.
          */}
          <div data-slot="deal-landing" className="flex flex-col gap-xs">
            <span className="text-label text-muted-foreground">{DEAL_FIELD_STAGE}</span>
            <span className="text-body text-foreground">{landing?.name ?? EMPTY_VALUE}</span>
          </div>

          <div data-slot="deal-owner" className="flex flex-col gap-xs">
            <span className="text-label text-muted-foreground">{DEAL_FIELD_CLIENT}</span>
            <span className="text-body text-foreground">{clientName}</span>
          </div>
        </div>

        {error !== null || failure !== null ? (
          <p role="alert" className="text-label text-destructive">
            {error ?? failure}
          </p>
        ) : null}

        <SheetFooter>
          {/* Единственная акцентная заливка слоя (§ Accent reserved for, п. 1). */}
          <Button
            type="button"
            variant="accent"
            data-slot="deal-create-submit"
            disabled={busy}
            aria-busy={busy || undefined}
            onClick={() => void submit()}
          >
            {DEAL_CREATE_CTA}
          </Button>
          <Button
            type="button"
            variant="ghost"
            disabled={busy}
            onClick={() => onOpenChange(false)}
          >
            {CTA_CANCEL}
          </Button>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  )
}

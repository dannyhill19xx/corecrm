/**
 * Блоки (B) и (C) панели: поле вопроса, кнопка хода и служебная строка.
 *
 * ## Строка (C) существует ВСЕГДА
 *
 * Даже когда справа пусто. Подсказка клавиатуры, появляющаяся в собственной
 * строке, сдвигала бы всё ниже на 20px на КАЖДЫЙ фокус поля — то есть платила бы
 * дёрганьем макета за пользу от видимости хоткея. Строка занимает свои 20px
 * всегда, и её половины только меняют содержимое.
 *
 * ## Числа строки (C) приходят пропом, а НЕ из потока ASK
 *
 * Пара `event_count` + `oldest_at` лежит в ответе агрегата по месяцам (план
 * `02-07`) и читается функцией из `features/history/api` — той же, которой
 * питается скраббер. Из потока ASK эти числа прийти не могут по построению:
 * строка (C) существует ДО первого вопроса и остаётся в состоянии «Модель
 * недоступна» (`D-55`), когда потока нет вовсе. Поле их не запрашивает — оно
 * получает пару от панели, которая является единственным владельцем на экране.
 *
 * ## Ноль выбирает ДРУГУЮ строку, а не подставляется в ту же
 *
 * Ветку выбирает `askSpanCopy` по числу событий, а не по пустоте даты. Разбор —
 * в докстроке самой функции (`lib/copy.ts`); здесь важно следствие: «0 событий
 * с » здесь не собирается ни при каком входе, включая `oldest_at === null`.
 *
 * **Третье состояние пары — «неизвестна», и оно молчит.** `null` вместо пары
 * означает, что агрегат ещё не приехал или его запрос отказал. Показать в этом
 * случае «Переписки и заметок пока нет» значило бы утверждать про корпус то,
 * чего мы не знаем; показать число — выдумать его. Строка остаётся на месте
 * пустой и помечает себя `data-state="unknown"`: молчание, которое видно
 * узлу, — не то же самое, что молчание, о котором никто не знает.
 *
 * ## «Спросить» — контурная, не акцентная
 *
 * § Accent reserved for: акцент карточки клиента принадлежит «Написать
 * заметку» в шапке, и этот план `features/clients/editing.ts` не правит. Две
 * акцентные кнопки на экране — это ноль акцентных кнопок по смыслу.
 *
 * ## Предустановленный вопрос кладётся в поле и НЕ отправляется
 *
 * Блок «Сделки» (Экран 35) кладёт сюда готовый текст «Что мешает сделке „…“?».
 * Поле его ПРИНИМАЕТ и фокусируется; отправляет человек. Автоотправка занимала
 * бы единственный слот модели по нажатию, которое человек мог сделать мимо
 * (`P10-11`, довод `02-20`).
 *
 * **Проп несёт СЧЁТЧИК, а не только текст**, и это тот же приём, которым
 * карточка наводит ленту (`ClientCard.feedTarget.nonce`): человек, нажавший ту
 * же кнопку второй раз — после того как текст поправил или стёр, — обязан снова
 * получить вопрос в поле, а неизменившаяся строка сама по себе этого не даёт.
 *
 * ## Кнопка одна и меняет роль
 *
 * «Спросить» и «Остановить» — одно место, а не две кнопки рядом: во время хода
 * спрашивать нечего, а после хода останавливать нечего. `busy` ставится по
 * нажатию, а не по первому куску, — иначе стадию «Собираю историю» (десятки
 * секунд по физике модели) нечем было бы прервать.
 */

import { type KeyboardEvent, type ReactNode, useEffect, useId, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import {
  ASK_CTA,
  ASK_CTA_STOP,
  ASK_FIELD_LABEL,
  ASK_FIELD_PLACEHOLDER,
  ASK_KEYBOARD_HINT,
  ASK_QUESTION_MAX_LENGTH,
  type AskSpan,
  askSpanCopy,
  FIELD_ERROR_TOO_LONG,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/** С какого знака появляется счётчик. § Клавиатура: 400 при пределе 500. */
export const ASK_COUNTER_FROM = 400

/**
 * Готовый вопрос, положенный в поле извне.
 *
 * Имя называет ПРЕДМЕТ («предустановленный вопрос»), а не механику
 * («initialValue»): имя, называющее механику, через фазу обрастает вторым
 * употреблением, и тогда оно врёт про оба.
 */
export interface PresetQuestion {
  readonly text: string
  /** Растёт на каждое нажатие, включая повторное с тем же текстом. */
  readonly nonce: number
}

export interface AskFieldProps {
  /**
   * Разворачивающий элемент прошлых вопросов — узел, а не флаг.
   *
   * **Почему он живёт в РЯДУ ПОЛЯ.** Высоту ряда задаёт `textarea` (42px), а
   * «Спросить» в том же ряду меряется 40px — значит второй элемент того же
   * порядка ряд НЕ РАСТИТ, и объявленный пол панели 140px остаётся вместе со
   * всеми тремя своими домами. Своя строка или ряд подписи в 20px сдвинули бы
   * пол и превратили починку дефекта в правку приёмочного числа.
   *
   * **Поле про сессию не знает ничего.** Владелец списка ходов — панель, она и
   * решает, есть ли элемент вообще: на первом вопросе сессии `AskSessionTurns`
   * возвращает `null`, и ряд остаётся ровно таким, каким был.
   */
  readonly turnsTrigger?: ReactNode
  /**
   * Пара охвата. `null` — «неизвестна»: агрегат не приехал или отказал.
   *
   * Три состояния, а не два, и третье обязано существовать: `AskSpan` с нулём
   * означает «корпус пуст» — утверждение о клиенте, которое нельзя делать, пока
   * ответа от сервера нет.
   */
  readonly span: AskSpan | null
  /** Ход идёт: кнопка становится «Остановить». */
  readonly busy: boolean
  readonly onAsk: (question: string) => void
  readonly onStop: () => void
  /** Предустановленный вопрос: кладётся в поле, фокусирует его, НЕ отправляет. */
  readonly preset?: PresetQuestion | null
  readonly className?: string
}

export function AskField({
  span,
  busy,
  onAsk,
  onStop,
  preset = null,
  turnsTrigger = null,
  className,
}: AskFieldProps) {
  const [text, setText] = useState('')
  const [focused, setFocused] = useState(false)
  const fieldId = useId()
  const field = useRef<HTMLTextAreaElement>(null)

  /*
    Текст КЛАДЁТСЯ, фокус переходит, отправки НЕ происходит.

    Фокус несущий: поле стоит ниже блока «Сделки», и текст, появившийся в нём
    беззвучно, человек, нажавший кнопку, не увидит — он смотрит на кнопку.
    Зависимость — СЧЁТЧИК, а не текст: см. докстроку {@link PresetQuestion}.
  */
  useEffect(() => {
    if (preset === null) return
    setText(preset.text)
    field.current?.focus()
  }, [preset?.nonce, preset?.text])

  const trimmed = text.trim()
  const tooLong = text.length > ASK_QUESTION_MAX_LENGTH
  const canAsk = trimmed.length > 0 && !tooLong

  const ask = () => {
    if (!canAsk) return
    onAsk(trimmed)
    setText('')
  }

  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Escape') {
      /*
        Esc снимает фокус и НЕ отменяет поток. Отмена — явное действие явной
        кнопки: клавиша, убивающая сорок секунд генерации мимоходом, — ловушка,
        а не удобство (§ Клавиатура).
      */
      event.currentTarget.blur()
      return
    }
    if (event.key !== 'Enter' || event.shiftKey) return
    event.preventDefault()
    ask()
  }

  /*
    Правая половина строки (C) несёт ровно одно из трёх, и приоритет назван
    здесь, потому что спецификация описывает подсказку и счётчик по отдельности,
    а на 400 знаках при фокусе они претендуют на одно место.

    Ошибка старше счётчика, счётчик старше подсказки: ошибка требует действия,
    счётчик меняется на каждом знаке и потому сообщает новое, а подсказка
    статична — к четырёмстам знакам человек её уже прочитал. Все три живут в
    ОДНОЙ половине, поэтому смена приоритета макет не двигает.
  */
  const aside = tooLong
    ? FIELD_ERROR_TOO_LONG(ASK_QUESTION_MAX_LENGTH)
    : text.length >= ASK_COUNTER_FROM
      ? `${text.length} / ${ASK_QUESTION_MAX_LENGTH}`
      : focused
        ? ASK_KEYBOARD_HINT
        : ''

  const spanText = span === null ? null : askSpanCopy(span)

  return (
    <div className={cn('flex flex-col gap-s', className)}>
      <Label htmlFor={fieldId} className="text-label font-normal text-foreground">
        {ASK_FIELD_LABEL}
      </Label>

      <div className="flex items-start gap-s">
        {/*
          Разворачивающий элемент прошлых вопросов стоит ПЕРВЫМ в ряду, и это
          порядок табуляции, а не композиция: § Accessibility Contract объявляет
          «прошлые вопросы → «Новый диалог» → поле → «Спросить»», и элемент,
          несущий первые два входа, обязан стоять раньше поля.
        */}
        {turnsTrigger}

        {/*
          Своя `textarea` с токенами проекта, а не компонент реестра: тот
          приходит с чужой шкалой и чужой палитрой, и нормализующий проход над
          ним длиннее, чем сам элемент. Та же причина и то же решение, что у
          `NoteComposer`.

          Одна строка по умолчанию, до четырёх по мере набора: вопрос из одного
          предложения — основной случай, а поле в четыре строки на пустой панели
          съедало бы ленту под ней.
        */}
        <textarea
          id={fieldId}
          ref={field}
          data-slot="ask-question"
          rows={1}
          value={text}
          placeholder={ASK_FIELD_PLACEHOLDER}
          aria-invalid={tooLong || undefined}
          onChange={(event) => setText(event.target.value)}
          onFocus={() => setFocused(true)}
          onBlur={() => setFocused(false)}
          onKeyDown={onKeyDown}
          className={cn(
            'min-h-10 max-h-[96px] flex-1 resize-none rounded-md border border-border-strong',
            'bg-muted px-s py-sm text-body text-foreground outline-hidden',
            'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
            'focus-visible:ring-offset-card',
          )}
        />

        {busy ? (
          <Button type="button" variant="outline" data-slot="ask-stop" onClick={onStop}>
            {ASK_CTA_STOP}
          </Button>
        ) : (
          <Button
            type="button"
            variant="outline"
            data-slot="ask-submit"
            disabled={!canAsk}
            onClick={ask}
          >
            {ASK_CTA}
          </Button>
        )}
      </div>

      {/*
        Служебная строка. Высота фиксирована высотой строки Label (20px), чтобы
        смена содержимого половин не меняла высоту панели: пол 136px считается
        именно с этой строкой на месте.
      */}
      <div
        data-slot="ask-service-row"
        className="flex h-[20px] items-center justify-between gap-s"
      >
        <span
          data-slot="ask-span"
          data-state={span === null ? 'unknown' : span.event_count > 0 ? 'range' : 'empty'}
          className="num min-w-0 text-label text-muted-foreground"
        >
          {spanText}
        </span>
        <span
          data-slot="ask-service-aside"
          className={cn(
            'num shrink-0 text-label',
            tooLong ? 'text-destructive' : 'text-muted-foreground',
          )}
        >
          {aside}
        </span>
      </div>
    </div>
  )
}

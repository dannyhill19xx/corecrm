/**
 * Строка состояния Экрана 41 — ОДИН компонент на ЧЕТЫРЕ раздела: очереди,
 * каналы, движок, регулярные проходы (§ Component Inventory).
 *
 * Дословный довод `StagePicker`, `ExportButton`, `ChannelStub` и `ParseReport`:
 * четыре копии разошлись бы на первом новом сегменте. Если какому-то разделу
 * понадобится пятый сегмент, правится ЭТОТ файл, а второй компонент не
 * заводится.
 *
 * **Компонент не решает, что показать: он печатает то, что ему дали.** Пропы —
 * УЖЕ СОБРАННЫЕ строки, а не сырые поля ответа. Компонент, который сам решал
 * бы, печатать ли сегмент, немедленно стал бы вторым местом, где живёт правило
 * «сегмент, которого нет, не рисуется», — первое место (и единственное) —
 * мэппер `toHealthView` в `HealthSettings.tsx`.
 *
 * **Анатомия — `MessengerSettings.tsx` дословно:** список без ховера и без
 * кнопок, хайрлайн снизу строки, `py-s`. Высота выведена, а не назначена
 * (§ Новые динамические высоты): 12 + 24 (название) + 4 + 20 (слово · хвост)
 * + 4 + 20 (числа) + 12 = 96; без чисел третьей строки нет ВОВСЕ — пол 72;
 * причина заглушки в две строки — потолок 116.
 *
 * **Состояние не кодируется ничем, кроме слова** (§ Color): ни цветом, ни
 * глифом, ни весом, ни атрибутом. Слово «Стоит» набрано тем же кеглем, весом и
 * цветом, что «Работает», — громкость состояния, закодированная начертанием,
 * была бы той же тепловой шкалой, только шрифтом. Компоненту поэтому вообще не
 * передаётся КЛЮЧ состояния — только его слово.
 */

import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { HEALTH_ROW_ACCESSIBLE } from '@/lib/copy'

export interface HealthRowProps {
  /** Название строки: подпись компонента, подпись канала или «Движок». Не обрезается. */
  readonly name: string
  /** Слово состояния — уже переведённое из ключа сервера. */
  readonly state: string
  /**
   * То, что стоит на месте даты: «последний успех …», «успеха ещё не было»,
   * «последний ответ …» либо причина заглушки канала. `null` — сегмента нет.
   */
  readonly tail: string | null
  /** Числа строки — уже собранные сегменты («ожидают 12», «0 ходов за сутки»). */
  readonly counts: readonly string[]
}

export function HealthRow({ name, state, tail, counts }: HealthRowProps) {
  const [firstCount] = counts

  return (
    <li data-testid="health-row" className="flex flex-col gap-xs border-b border-border py-s">
      {/*
        Доступное имя — ЦЕЛИКОМ, одним узлом (§ Accessibility): «Ходы агента.
        Стоит. Ожидают 12, 0 ходов за сутки. Последний успех …». Собирается из
        ТЕХ ЖЕ сегментов, что видимая строка, единственной функцией `copy.ts`;
        разделитель « · » диктор не читает, поэтому там он становится точкой.

        Текстом `sr-only`, а не `aria-label` на `li` (WR-47 ревью фазы 11): на
        некликабельном `listitem` NVDA и JAWS в режиме обзора его не объявляют и
        читают детей, а VoiceOver читает его ВДОБАВОК к детям. Видимые сегменты
        поэтому скрыты от диктора — форма имени контура в `AppShell.tsx`.
        Абсолютно позиционированный `sr-only` во флекс-потоке не участвует:
        высоты строки (96 / 72 / 116) он не меняет и зазора не добавляет.
      */}
      <span className="sr-only">{HEALTH_ROW_ACCESSIBLE(name, state, counts, tail)}</span>

      <span
        aria-hidden="true"
        data-slot="health-row-name"
        className="text-body font-semibold text-foreground"
      >
        {name}
      </span>

      <span
        aria-hidden="true"
        data-slot="health-row-state"
        className="num text-label text-muted-foreground"
      >
        {tail === null ? state : [state, tail].join(PROVENANCE_SEPARATOR)}
      </span>

      {/*
        Чисел нет — третьей строки нет ВОВСЕ, а не пустая: «0 за сутки» у
        неподключённого было бы числом о том, чего нет (правило `ProvenanceLine`).
      */}
      {firstCount === undefined ? null : (
        <span
          aria-hidden="true"
          data-slot="health-row-counts"
          className="num text-label text-muted-foreground"
        >
          {counts.join(PROVENANCE_SEPARATOR)}
        </span>
      )}
    </li>
  )
}

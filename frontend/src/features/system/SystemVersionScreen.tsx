/**
 * Экран «О системе»: версии, состояние индекса и состояние модели.
 *
 * **Владелец этого экрана — данный файл, и это не косметика.** Содержимое
 * перенесено сюда целиком из `app/App.tsx`, где его завёл план 01-01: `App.tsx`
 * с волны 3 монтирует роутер и больше ничего не показывает. Без переноса
 * must-have плана 01-01 — «браузер открывает страницу, которая показывает
 * версию схемы из реальной БД» — перестал бы существовать, а вместе с ним
 * исчезла бы наблюдаемая проверка OPS-04 и профиля сборки (OPS-02, план 01-05
 * отдаёт `build_profile` в том же ответе).
 *
 * ## Фаза 2: состояние индекса приезжает СЮДА, а не на новый экран (D-32)
 *
 * Версии движка, эмбеддера, нарезки и системного промпта плюс число фрагментов,
 * число пропущенных взаимодействий и время последней сборки живут там же, где
 * уже живут профиль сборки и версия схемы. Отдельный экран «состояние индекса»
 * был бы вторым местом, куда идут с тем же вопросом — «что у нас поднято и чем
 * оно собрано», — и разошёлся бы с первым в день, когда одно из полей поправят.
 *
 * ## Моноширинный — ровно четыре строки версий
 *
 * Это единственный адрес моноширинного во всём продукте (§ Typography; белый
 * список правила 7 в `test/design-lint.test.ts` несёт этот файл письменной
 * причиной). Имя класса в пояснении не пишется намеренно: критерий приёмки
 * плана 02-17 считает его вхождения ГРЕПОМ, и объяснение, попавшее в счёт,
 * сделало бы «моношириных строк ровно четыре» неправдой на ровном месте.
 * Версии человек сверяет ПОСИМВОЛЬНО с отчётом эвала или с логом, а Inter
 * «причёсывает» разницу между 0 и O, между 1 и l. Класс написан на каждой из
 * четырёх строк отдельно, а не вынесен в общую константу, и это намеренно:
 * общая константа сделала бы пятую моношириную строку правкой в одну строку и
 * невидимой в диффе.
 *
 * **Числа и даты моноширинными НЕ набираются.** Им хватает табличных цифр Inter
 * (`.num`), а моно сделало бы их похожими на код — та же ошибка, которую фаза 1
 * назвала поимённо про ИНН.
 *
 * ## Строка «Модель» — настройка, словами (D-55; P11-07 в редакции 2026-11-08)
 *
 * Цветовой индикатор состояния сервиса — это `Intent`-цвет Blueprint,
 * отвергнутый § 0.5. Цветная точка вдобавок ничего не сообщает человеку,
 * который её не различает, и ничего не оставляет в скриншоте, отправленном
 * администратору.
 *
 * Слова строки — «Подключение настроено» / «Подключение не настроено», а не
 * «Модель отвечает» / «Модель не отвечает»: ручка `/api/system/version`
 * объявляет, задан ли путь к модели в поставке, и не пробует саму модель
 * (решение владельца 14 фазы 11, доводы — в `api/system.py`). Слова
 * наблюдения печатает строка движка вкладки настроек, которая модель пробует
 * (план `11-25`); одно предложение — один смысл на двух экранах.
 *
 * ## «Взаимодействий без клиента» стоит РЯДОМ с «Фрагментов в индексе» (D-10)
 *
 * Взаимодействие без клиента в фазе 2 класть некуда (tenant-store не строится,
 * D-08), и оно пропускается. Молчаливый пропуск — ровно тот дефект, где
 * «дырявая история» становится неотличимой от «модель не нашла»: человек
 * спрашивает, получает отказ и не может узнать, что часть корпуса вообще не
 * индексировалась. Число видно, даже когда оно ноль, — и ноль показывается
 * нулём, а не прочерком: прочерк означает «неизвестно».
 *
 * ## Ни одна строка не считает клиентов (правка P2-5)
 *
 * Прежняя редакция спецификации предлагала строку «Клиентов с индексом». Она
 * удалена как утечка против D-18 фазы 1: `/system` защищён только входом, не
 * ролью, и менеджер, видящий двух клиентов, узнавал бы из неё, что клиентов
 * существует минимум три. Заменена на «Индекс обновлён» — операционную метрику
 * того же назначения, не считающую ни одной сущности.
 *
 * Отсутствие объявляется вслух: `null` показывается прочерком (`EMPTY_VALUE`),
 * а не пустой ячейкой. Пустая ячейка читается как «данные не загрузились».
 */

import { useQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'

import { ErrorState } from '@/components/ErrorState'
import { Skeleton } from '@/components/ui/skeleton'
import { fetchSystemVersion } from '@/lib/api'
import {
  EMPTY_VALUE,
  SYSTEM_APP_VERSION,
  SYSTEM_BUILD_PROFILE,
  SYSTEM_CHUNK_COUNT,
  SYSTEM_CHUNK_VERSION,
  SYSTEM_EMBEDDER,
  SYSTEM_ENGINE_VERSION,
  SYSTEM_INDEX_UPDATED,
  SYSTEM_MODEL,
  SYSTEM_MODEL_CONFIGURED,
  SYSTEM_MODEL_NOT_CONFIGURED,
  SYSTEM_NO_SCHEMA,
  SYSTEM_ORPHAN_INTERACTIONS,
  SYSTEM_PROMPT_VERSION,
  SYSTEM_SCHEMA_VERSION,
  SYSTEM_TITLE,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { cn } from '@/lib/utils'

/**
 * Разделитель разрядов — неразрывный пробел, его ставит `Intl`.
 *
 * Объявлен здесь, а не взят у `FieldValue`: там формат настроен под ПРОИЗВОЛЬНОЕ
 * число кастомного поля (`maximumFractionDigits: 20`), здесь считаются штуки.
 * Общий помощник пришлось бы параметризовать дробной частью, и умолчание у него
 * однажды уехало бы не в ту сторону.
 */
const COUNT_FORMAT = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 })

/** Число штук либо прочерк. Ноль — это ЧИСЛО, и он остаётся нулём (D-10). */
function count(value: number | null | undefined): string {
  return value === null || value === undefined ? EMPTY_VALUE : COUNT_FORMAT.format(value)
}

/** Непустая строка либо прочерк. */
function text(value: string | null | undefined): string {
  return value ? value : EMPTY_VALUE
}

interface RowProps {
  label: string
  children: ReactNode
  /** Начертание значения: табличные цифры, моноширинный или ничего. */
  valueClassName?: string
  testId?: string
  pending: boolean
}

/**
 * Пара «подпись / значение» плотной полосой.
 *
 * Зазор ВНУТРИ пары — 4px (`gap-xs`), между парами — 8px (`gap-sm`, задан на
 * списке). § 0.5: «4px между строками ОДНОЙ записи · 8px между записями в
 * списке данных», и строки версий на этом экране названы там поимённо.
 */
function Row({ label, children, valueClassName, testId, pending }: RowProps) {
  return (
    <div className="flex flex-col gap-xs">
      <dt className="text-muted-foreground">{label}</dt>
      <dd className={cn('text-foreground', valueClassName)} data-testid={testId}>
        {pending ? <Skeleton className="h-4 w-[16ch]" /> : children}
      </dd>
    </div>
  )
}

export function SystemVersionScreen() {
  const version = useQuery({ queryKey: ['system-version'], queryFn: () => fetchSystemVersion() })

  if (version.isError) {
    return (
      <ErrorState
        detail={version.error instanceof Error ? version.error.message : undefined}
        onRetry={() => {
          void version.refetch()
        }}
      />
    )
  }

  const pending = version.isPending
  const data = version.data

  return (
    <section className="flex flex-col gap-lg">
      <h1 className="text-display font-semibold text-foreground">{SYSTEM_TITLE}</h1>

      <dl className="flex max-w-[72ch] flex-col gap-sm text-label">
        <Row
          label={SYSTEM_SCHEMA_VERSION}
          valueClassName="num"
          testId="schema-version"
          pending={pending}
        >
          {data?.schema_version ?? SYSTEM_NO_SCHEMA}
        </Row>

        <Row label={SYSTEM_APP_VERSION} valueClassName="num" testId="app-version" pending={pending}>
          {text(data?.app_version)}
        </Row>

        <Row label={SYSTEM_BUILD_PROFILE} testId="build-profile" pending={pending}>
          {text(data?.build_profile)}
        </Row>

        <Row
          label={SYSTEM_ENGINE_VERSION}
          valueClassName="font-mono"
          testId="engine-version"
          pending={pending}
        >
          {text(data?.engine)}
        </Row>

        <Row
          label={SYSTEM_EMBEDDER}
          valueClassName="font-mono"
          testId="embedder"
          pending={pending}
        >
          {text(data?.embedder)}
        </Row>

        <Row
          label={SYSTEM_CHUNK_VERSION}
          valueClassName="font-mono"
          testId="chunk-version"
          pending={pending}
        >
          {text(data?.chunk_version)}
        </Row>

        <Row
          label={SYSTEM_PROMPT_VERSION}
          valueClassName="font-mono"
          testId="prompt-version"
          pending={pending}
        >
          {text(data?.prompt_version)}
        </Row>

        {/*
          Порядок этих двух строк несущий, а не косметический: D-10 требует,
          чтобы число пропущенных стояло РЯДОМ с числом фрагментов. Уехав в
          конец списка, оно исполняло бы требование формально и не исполняло
          практически — человек, читающий сверху вниз, до него не доходит.
        */}
        <Row
          label={SYSTEM_CHUNK_COUNT}
          valueClassName="num"
          testId="chunk-count"
          pending={pending}
        >
          {count(data?.chunk_count)}
        </Row>

        <Row
          label={SYSTEM_ORPHAN_INTERACTIONS}
          valueClassName="num"
          testId="orphan-interactions"
          pending={pending}
        >
          {count(data?.interactions_without_client)}
        </Row>

        <Row
          label={SYSTEM_INDEX_UPDATED}
          valueClassName="num"
          testId="index-updated"
          pending={pending}
        >
          {formatDateTime(data?.index_built_at) ?? EMPTY_VALUE}
        </Row>

        {/*
          P11-07 в редакции 2026-11-08 (решение владельца 14): экран ОБЪЯВЛЯЕТ
          настройку — задан ли путь к модели в поставке (`ask_available()`), —
          и говорит об этом своими словами. Живость модели — строка движка
          вкладки «Здоровье» (проба `11-25`). Ни одного цвета (D-55, § 0.5).
        */}
        <Row label={SYSTEM_MODEL} testId="model-state" pending={pending}>
          {data?.model === 'available' ? SYSTEM_MODEL_CONFIGURED : SYSTEM_MODEL_NOT_CONFIGURED}
        </Row>
      </dl>
    </section>
  )
}

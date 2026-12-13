/**
 * Оболочка приложения: верхняя панель 56px, левая навигация 240px, контент.
 *
 * Размеры — контракт § Layout & Shell, а не подбор. Сайдбар 280px из вывода
 * Stitch — зафиксированный дефект, и он назван в спецификации отдельным
 * запретом.
 *
 * **Панель и сайдбар не скроллятся, контентная область скроллится сама.** Иначе
 * лента истории на 2000 записей уносит вместе с собой поиск и навигацию —
 * ровно та проблема, ради которой в карточке клиента появилась липкая шапка.
 *
 * **Ни хлебных крошек, ни футера, ни колокольчиков.** Перечислено запретом в
 * § БЛОК B: каждый из этих элементов по отдельности безобиден, вместе они и
 * есть «типовая CRM».
 *
 * Поиск — видимое поле с плейсхолдером и подсказкой сочетания клавиш, а не одна
 * иконка: знакомая форма ведёт к незнакомому, но более быстрому механизму.
 *
 * **Поле не вводит текст — оно открывает палитру.** Это не упрощение: искать в
 * двух местах разными механизмами означало бы две реализации границы видимости,
 * а D-18 требует, чтобы пустая выдача везде выглядела дословно одинаково. Поле
 * поэтому объявлено `readOnly`, а не `disabled`: `disabled` выводит его из
 * порядка табуляции, то есть поиск стал бы недостижим с клавиатуры.
 *
 * **Имя контура стоит справа от вордмарка, а не в нём** (`11-UI-SPEC`
 * § Достройка A, P11-13). Вопрос «в каком я контуре» задаётся там, где
 * работают: у человека с двумя открытыми контурами верхняя панель —
 * единственное место, видимое на всех экранах. `TenantLogo` — слот бренда
 * заказчика (`PLAT-03`), и имя контура в него не кладётся: «чей это продукт» с
 * «чей это контур» в одном узле разошлись бы в день подмены бренда. С фазы 12
 * бренд приходит в слот ДАННЫМИ (`me.logo`, P12-13), а имя контура стоит рядом
 * при любом состоянии слота — и тогда, когда логотип несёт то же имя (P12-29):
 * у одного заказчика бывает несколько контуров с одним логотипом.
 *
 * - Значение — `me.tenant_name` из того же состояния сессии, что даёт аватару
 *   имя человека. Второго запроса нет: вторая ручка за одним фактом — ровно то,
 *   что узел `11-11` запрещает.
 * - Подпись, а не заголовок: `h1` на экранах уже есть, второй уровень
 *   заголовков в панели разрушил бы структуру страницы. Акцента ноль.
 * - Диктор читает «Контур {…}» (`TENANT_NAME_ACCESSIBLE`): голое название рядом
 *   с вордмарком звучало бы второй частью названия продукта. Разделитель `·` —
 *   разметка с `aria-hidden`, иначе прочитался бы как «точка».
 * - **Обрезки нет ни одной.** Длину держит команда заведения (32 знака,
 *   `CONTOUR_NAME_MAX`, план `11-06`), а не экран: правило 9 линта не
 *   ослабляется, и фронтенд длину не чинит.
 */

import { Search } from 'lucide-react'
import { useLayoutEffect, useState } from 'react'

import { NavSidebar } from '@/components/NavSidebar'
import { PROVENANCE_SEPARATOR } from '@/components/ProvenanceLine'
import { RouteOfDay } from '@/components/RouteOfDay'
import { type HistoryTarget, SearchPalette } from '@/components/SearchPalette'
import { TenantLogo } from '@/components/TenantLogo'
import { Avatar, AvatarFallback } from '@/components/ui/avatar'
import { Button } from '@/components/ui/button'
import { signOut, useSession } from '@/features/auth/session'
import { accentIsValid, applyTenantAccent, clearTenantAccent } from '@/features/theme/tenantAccent'
import {
  CTA_SIGN_OUT,
  SEARCH_PLACEHOLDER,
  SEARCH_SHORTCUT,
  TENANT_NAME_ACCESSIBLE,
} from '@/lib/copy'
import { initials } from '@/components/Monogram'

export interface AppShellProps {
  readonly children?: React.ReactNode
  readonly onSignedOut?: () => void
  /**
   * Куда вести по выбору в палитре. Оболочка не навигирует сама — маршрут даёт
   * колбэк.
   *
   * Второй аргумент несёт цель внутри карточки: строка группы «В истории» ведёт
   * не просто в карточку, а в конкретный фрагмент или событие — тем же
   * deep-link, что и ссылка из ответа (D-69).
   */
  readonly onOpenClient?: (clientId: string, target?: HistoryTarget) => void
}

export function AppShell({ children, onSignedOut, onOpenClient }: AppShellProps) {
  const [collapsed, setCollapsed] = useState(false)
  const [paletteOpen, setPaletteOpen] = useState(false)
  const me = useSession((state) => state.me)
  const accent = me?.accent

  /*
    Акцент заказчика на корне документа (фаза 12, P12-02) — форма
    `ResponsibleEditor.tsx`: запись в теле эффекта, снятие в его очистке.

    Очистка закрывает ОБА пути, которыми человек уходит из оболочки. Выход:
    `signOut` обнуляет сессию раньше перехода на `/login`, зависимость
    сменилась — очистка сработала. Размонтирование: 401 или переход на экран
    входа снимают оболочку целиком. Отдельной ветки «вернуть акцент скелета»
    нет и не нужно: умолчание стоит в `index.css` под носителями.

    `useLayoutEffect`, а не `useEffect`: акцент стоит до первого кадра. Иначе
    первый кадр каждого входа — скелета, второй — заказчика.

    НЕ на подписке к сессии. Ответ на вход делает сессию `authenticated`
    раньше, чем маршрут уходит с экрана входа (`refreshSession`), и кнопка
    «Войти» на кадр-другой окрасилась бы акцентом заказчика — бренд на экране
    входа, который решение B2 запрещает. Оболочку монтирует только защищённый
    маршрут, поэтому «оболочка смонтирована» и есть «человек внутри».

    Перехода цвета на корне нет (§ Motion): событием это не является.
  */
  useLayoutEffect(() => {
    if (!accentIsValid(accent)) return
    const root = document.documentElement
    applyTenantAccent(root, accent)
    return () => {
      clearTenantAccent(root)
    }
  }, [accent])

  return (
    <div className="flex h-screen flex-col overflow-hidden bg-background text-foreground">
      {/* Верхняя панель ровно 56px. */}
      <header
        className="flex h-[56px] shrink-0 items-center gap-xl border-b border-border bg-card px-lg"
        data-slot="top-bar"
      >
        {/*
          Вордмарк и имя контура — ОДИН артефакт («где я»), поэтому свой ряд с
          плотным зазором 12px, а не зазор панели 32px. `shrink-0`: ряд не
          сжимается, свободное растяжение панели берёт распорка справа.
        */}
        <div className="flex shrink-0 items-center gap-s">
          <TenantLogo logo={me?.logo ?? null} />
          {me ? (
            <>
              <span aria-hidden="true" className="text-label text-muted-foreground">
                {PROVENANCE_SEPARATOR}
              </span>
              <span
                data-testid="tenant-name"
                className="text-label whitespace-nowrap text-muted-foreground"
              >
                <span className="sr-only">{TENANT_NAME_ACCESSIBLE(me.tenant_name)}</span>
                <span aria-hidden="true">{me.tenant_name}</span>
              </span>
            </>
          ) : null}
        </div>

        {/* Поле поиска ровно 240px. */}
        <div className="relative w-[240px]">
          <Search
            aria-hidden="true"
            className="pointer-events-none absolute top-1/2 left-s size-4 -translate-y-1/2 text-muted-foreground"
          />
          {/*
            ПАЛИТРА ОТКРЫВАЕТСЯ НАЖАТИЕМ, А НЕ ФОКУСОМ, И ЭТО НАЙДЕНО ЗАМЕРОМ
            В БРАУЗЕРЕ (план `10-27`, задача А контракта фазы 10).

            Было `onFocus={() => setPaletteOpen(true)}`, и следствие оказалось
            не косметическим, а полным отказом клавиатурного ввода ВО ВСЁМ
            ПРОДУКТЕ. Замер (`deals-keyboard.spec.ts`, прогон 2026-09-28):

              tab1  → фокус на поле поиска → палитра ОТКРЫЛАСЬ (модальный
                      Dialog, ловушка фокуса) → activeElement = поле палитры;
              Esc   → палитра закрылась, фокус упал на BODY;
              tab2  → снова поле поиска → снова палитра;
              tab3, tab4 → то же.

            То есть человек, идущий по странице ТАБУЛЯЦИЕЙ, не мог дойти НИ ДО
            ОДНОГО управляющего элемента НИ НА ОДНОМ экране — первая же
            остановка табуляции открывала модальное окно и возвращала его туда
            же после закрытия. Дефект жил с фазы 1 и не был пойман ни одним
            узлом за девять фаз, потому что ни один сценарий не ходил по
            странице `Tab`'ом: сценарии брали элемент селектором.

            Афорданса при этом НЕ потеряна и не обменяна на доступность: поле
            открывает палитру нажатием (указателем) и `Enter`/`Space`
            (клавиатурой), подпись `⌘K` стоит рядом и работает откуда угодно
            (`SearchPalette.tsx`). Открытие ПО ФОКУСУ в контракте фаз 1–9 не
            объявлено ни одной строкой — это была деталь реализации.

            Кольцо фокуса — тот же набор классов, что у кнопки (`button.tsx`),
            цвет берёт токен `--ring`, то есть акцент (фаза 12, § Color: «кольцо
            фокуса на поле поиска и на „Выйти“»). До плана `12-16` здесь стоял
            один `outline-hidden`: поле достижимо табуляцией, а фокус на нём был
            невидим.
          */}
          <input
            type="search"
            readOnly
            aria-haspopup="dialog"
            aria-expanded={paletteOpen}
            placeholder={SEARCH_PLACEHOLDER}
            onClick={() => setPaletteOpen(true)}
            onKeyDown={(event) => {
              if (event.key !== 'Enter' && event.key !== ' ') return
              // Без этого `Space` прокрутил бы страницу под открывшейся палитрой.
              event.preventDefault()
              setPaletteOpen(true)
            }}
            className="h-9 w-full cursor-pointer rounded-md border border-border bg-card pr-10 pl-8 text-label text-foreground placeholder:text-muted-foreground outline-hidden focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2 focus-visible:ring-offset-background"
          />
          <kbd className="pointer-events-none absolute top-1/2 right-s -translate-y-1/2 text-label text-muted-foreground num">
            {SEARCH_SHORTCUT}
          </kbd>
        </div>

        <div className="flex-1" />

        {me ? (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              void signOut().then(() => onSignedOut?.())
            }}
          >
            {CTA_SIGN_OUT}
          </Button>
        ) : null}

        <Avatar>
          <AvatarFallback>{initials(me?.display_name ?? '')}</AvatarFallback>
        </Avatar>
      </header>

      <div className="flex min-h-0 flex-1">
        <NavSidebar collapsed={collapsed} onToggle={() => setCollapsed((value) => !value)} />

        <div className="flex min-w-0 flex-1 flex-col">
          {/* «Маршрут дня» не скроллится вместе с контентом: это указатель, а
              не часть страницы (редизайн «Метро»). */}
          <RouteOfDay />
          {/* Контентная область: собственный скролл и падинг 32px. */}
          <main className="min-w-0 flex-1 overflow-y-auto p-xl">{children}</main>
        </div>
      </div>

      {/* Палитра живёт в оболочке, а не на экране списка: ⌘K обязано работать
          отовсюду, в том числе с карточки клиента. */}
      <SearchPalette
        open={paletteOpen}
        onOpenChange={setPaletteOpen}
        onSelect={(clientId, target) => onOpenClient?.(clientId, target)}
      />
    </div>
  )
}

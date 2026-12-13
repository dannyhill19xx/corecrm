/**
 * Левая навигация. Ровно 240px, свёрнутая — 72px.
 *
 * **Фон — `--background`, тот же, что у страницы, а не `--card`.** Это прямой
 * запрет из § БЛОК A: сайдбар отделён от контента хайрлайном 1px, а не шагом
 * тона. Вывод Stitch дважды приезжал с `#1C1C1C` и шириной 280px — оба дефекта
 * названы в спецификации поимённо.
 *
 * **Активный пункт: фон `--card` плюс вертикальная полоса 2px акцентом.** Это
 * третье из пяти мест § Accent reserved for. Подпись активного пункта красится
 * `--foreground`, а не акцентом: акцентом красится индикатор, не текст.
 *
 * **Icon-only — не умолчание.** Свёрнутый рельс существует, но по умолчанию
 * навигация с подписями: порог входа у продукта и так высокий, а иконка без
 * подписи — это ребус (§ 0.3, правило 3).
 *
 * ## Семь пунктов после фазы 10
 *
 * «Что происходит» · «Клиенты» · «Разбор» · «Задачи» · «Настройки»
 * (§ Экран 18). Фаза 10 вставляет «Сделки» третьим по счёту, после
 * «Клиентов», и «Отчёты» шестым, перед «Настройками» (P10-31, порядок
 * объяснён у самих строк `ITEMS`). Ни у одного из двух новых пунктов
 * счётчика нет. Первый пункт — он же цель корневого маршрута: вход в систему
 * ведёт на ленту, а не на таблицу со стадиями (UI-01, три места редиректа
 * перечислены в `app/routes.tsx`). Место «Задач» четвёртым предсказано ещё
 * БЛОКОМ B фазы 1 («Клиенты · Задачи · Настройки»).
 *
 * ## Счётчики — ОДНА форма A-11 на три пункта, а не три похожие
 *
 * Нейтральный бейдж: фон `--muted`, текст `--foreground`, Label 13/600, `.num`,
 * потолок «99+», при нуле скрыт. Точка-индикатор читалась бы как статус, а
 * «статус цветом/формой» — прямой anti-feature. Бейдж не является фокус-стопом
 * и не читается вторым голосом: он `aria-hidden`, а число входит в ДОСТУПНОЕ
 * ИМЯ пункта («Разбор, 12 писем не разобрано»).
 *
 * **Каждое число обязано значить одно и то же всегда** (P6-24), и это не
 * пожелание, а то, ради чего у пункта заведён отдельный узел с ЧИСЛОМ:
 *
 * | пункт | что считает | чего НЕ считает |
 * |---|---|---|
 * | Что происходит | ждущих решения (`awaiting_decision`) | длину ленты и «появилось с прошлого раза» |
 * | Разбор | неопознанных писем | ничего сверх |
 * | Задачи | сегодняшние ПЛЮС просроченные | закрытые и будущие |
 *
 * Счётчик, взятый из длины ленты, никогда не был бы нулём — то есть стал бы
 * счётчиком непрочитанной почты, на который перестают смотреть через неделю.
 *
 * **Ключ счётчика ленты — `since = null`, и это не упрощение.** Ручка
 * `/api/agent/feed/new` отвечает двумя числами; второе (`appeared`) осмысленно
 * только относительно того, что человек УЖЕ видит, а навигация не видит ничего
 * и знать этого не может. Ключ с `null` совпадает с ключом ленты на её первом
 * запросе, поэтому на самом экране «Что происходит» лишнего обращения нет.
 *
 * Обновление — поллинг раз в минуту плюс invalidate после команд каждой из
 * очередей (решения записаны в `features/triage/api.ts` и
 * `features/activity/api.ts`).
 */

import { useQuery } from '@tanstack/react-query'
import {
  Activity,
  BarChart3,
  Building2,
  Columns3,
  Inbox,
  ListTodo,
  PanelLeftClose,
  PanelLeftOpen,
  Settings,
} from 'lucide-react'
import { Link, useRouterState } from '@tanstack/react-router'

import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { ACTIVITY_KEY_COUNTS, fetchAgentFeedCounts } from '@/features/activity/api'
import { fetchTodayTasks, TASKS_KEY_TODAY } from '@/features/tasks/api'
import {
  fetchTriageCount,
  TRIAGE_COUNT_REFETCH_MS,
  TRIAGE_KEY_COUNT,
} from '@/features/triage/api'
import {
  ACTIVITY_NAV_ACCESSIBLE,
  NAV_ACTIVITY,
  NAV_CLIENTS,
  NAV_DEALS,
  NAV_LABEL,
  NAV_REPORTS,
  NAV_SETTINGS,
  NAV_TASKS,
  NAV_TRIAGE,
  SIDEBAR_COLLAPSE,
  SIDEBAR_EXPAND,
  TASKS_NAV_ACCESSIBLE,
  TRIAGE_COUNT_BADGE,
  TRIAGE_NAV_ACCESSIBLE,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

/**
 * Период фонового поллинга счётчиков — ОДИН на все три.
 *
 * Псевдоним, а не второе число: три счётчика одной формы, обновляющиеся с
 * разной частотой, различались бы «свежестью» без единой причины, которую можно
 * было бы назвать человеку. Равенство делает переиспользование проверяемым.
 */
export const NAV_COUNT_REFETCH_MS = TRIAGE_COUNT_REFETCH_MS

/** Пункт со счётчиком помечен слотом; пункт без счётчика его не имеет. */
export type CountSlot = 'activity' | 'triage' | 'tasks'

interface NavItem {
  readonly to:
    | '/activity'
    | '/clients'
    | '/deals'
    | '/triage'
    | '/tasks'
    | '/reports'
    | '/settings'
  readonly label: string
  readonly icon: typeof Building2
  /**
   * Цвет линии раздела (редизайн «Метро»): станция пункта красится им, по нему
   * человек узнаёт раздел раньше, чем прочтёт подпись. Токены — `index.css`.
   */
  readonly line: string
  readonly slot?: CountSlot
  /** Доступное имя пункта со счётчиком: число входит в него через `plural`. */
  readonly accessible?: (count: number) => string
}

/** Порядок — § Экран 18, дословно. Он же порядок чтения экрана сверху вниз. */
const ITEMS: readonly NavItem[] = [
  {
    to: '/activity',
    label: NAV_ACTIVITY,
    icon: Activity,
    line: 'var(--color-line-activity)',
    slot: 'activity',
    accessible: ACTIVITY_NAV_ACCESSIBLE,
  },
  { to: '/clients', label: NAV_CLIENTS, icon: Building2, line: 'var(--color-line-clients)' },
  /*
    «Сделки» встают ПОСЛЕ «Клиентов» и до «Разбора»: порядок чтения экрана —
    что произошло → чей это клиент → что мы ему продаём → разобрать почту →
    что сегодня. Глиф `Columns3` называет ФОРМУ доски (колонки), а не предмет
    продажи: предметов у заказчиков разные, а колонки — одни.

    Счётчика у пункта НЕТ (P10-31), и это решение, а не пропуск: число в
    навигации обязано значить одно и то же всегда и означает БЛОКИРОВКУ
    (P6-24). Число сделок не ноль никогда и ничего не блокирует — вынесенное
    в навигацию, оно стало бы счётчиком непрочитанной почты. Поэтому у пункта
    нет ни `slot`, ни `accessible`: доступное имя РАВНО подписи.

  */
  { to: '/deals', label: NAV_DEALS, icon: Columns3, line: 'var(--color-line-deals)' },
  {
    to: '/triage',
    label: NAV_TRIAGE,
    icon: Inbox,
    line: 'var(--color-line-triage)',
    slot: 'triage',
    accessible: TRIAGE_NAV_ACCESSIBLE,
  },
  {
    to: '/tasks',
    label: NAV_TASKS,
    icon: ListTodo,
    line: 'var(--color-line-tasks)',
    slot: 'tasks',
    accessible: TASKS_NAV_ACCESSIBLE,
  },
  /*
    «Отчёты» встают ШЕСТЫМИ — после «Задач» и перед «Настройками»: это
    читающая поверхность НАД всем остальным ряда, и её место в конце, но не
    позади настроек. Позиции 1–5 не сдвинуты: перестановка ради тематической
    группировки стоила бы мышечной памяти всем, кто уже работает, ради выгоды
    одного нового пункта (тот же довод, каким «Воронка» встала последней
    вкладкой настроек).

    Адрес — `/reports`, а НЕ `/reports/funnel`: активный пункт вычисляется
    префиксом адреса, и ссылка на конкретный срез гасила бы подсветку на двух
    вкладках из трёх. Сам `/reports` — редирект, форма `settingsRoute`.

    ОГОВОРКА О ГЛИФЕ, ПОЛНЫМ ПРЕДЛОЖЕНИЕМ (§ Component Inventory). Запрет
    § 0.1 адресован ВЕЛИЧИНЕ, закодированной длиной штриха, а не статическому
    глифу постоянной формы: три столбика иконки `BarChart3` имеют одну и ту же
    высоту при любых данных, не считаются ни от какого числа и ничего не
    кодируют — они называют РАЗДЕЛ, ровно как `Columns3` называет форму доски,
    а не предмет продажи. Запрещённой эта же иконка стала бы в тот день, когда
    её столбики начали бы зависеть от значения.

    Счётчика у пункта НЕТ (P10-31), и это решение, а не пропуск: число в
    навигации обязано значить одно и то же всегда и означает БЛОКИРОВКУ
    (P6-24). У отчёта блокировать нечего — он ничего не ждёт от человека.
    Поэтому у пункта нет ни `slot`, ни `accessible`: доступное имя РАВНО
    подписи.
  */
  { to: '/reports', label: NAV_REPORTS, icon: BarChart3, line: 'var(--color-line-reports)' },
  { to: '/settings', label: NAV_SETTINGS, icon: Settings, line: 'var(--color-line-settings)' },
]

export interface NavSidebarProps {
  readonly collapsed: boolean
  readonly onToggle: () => void
}

/** Нейтральный бейдж счётчика: Label 13/600, высота 20, `rounded-full`. */
function CountBadge({
  count,
  collapsed,
  slot,
}: {
  readonly count: number
  readonly collapsed: boolean
  readonly slot: CountSlot
}) {
  if (count <= 0) return null
  return (
    <span
      aria-hidden="true"
      /*
        Слот включает имя пункта. `triage-count` при этом СОХРАНЁН побайтово:
        на него смотрит браузерная спека фазы 3 (`e2e/triage.spec.ts`), и
        переименование ради единообразия сломало бы её молча.
      */
      data-slot={`${slot}-count`}
      className={cn(
        'num flex h-5 items-center justify-center rounded-full bg-muted px-xs',
        'text-label font-semibold text-foreground',
        // В рельсе 72px бейдж стоит поверх иконки и уже: min-width меньше.
        collapsed ? 'absolute -top-xs -right-s min-w-4' : 'ml-auto min-w-5',
      )}
    >
      {TRIAGE_COUNT_BADGE(count)}
    </span>
  )
}

/**
 * Счётчики трёх очередей — ОДИН источник на навигацию и «Маршрут дня».
 *
 * Ключи запросов те же, что были у навигации: react-query делит один запрос
 * между всеми подписчиками, поэтому полоса маршрута не добавляет обращений к
 * серверу. Числа значат ровно то, что записано ниже (P6-24).
 */
export function useNavCounts(): Readonly<Record<CountSlot, number>> {
  /*
    Отказ съедается молча (`retry: false` клиента): бейджа, которого нет, — это
    не сломанная навигация. Согласие с очередями держит invalidate по корням
    ['triage'] и ['activity'] в обработчиках команд плюс фоновый поллинг.
  */
  const triage = useQuery({
    queryKey: TRIAGE_KEY_COUNT,
    queryFn: fetchTriageCount,
    refetchInterval: NAV_COUNT_REFETCH_MS,
  })

  const activity = useQuery({
    queryKey: [...ACTIVITY_KEY_COUNTS, null],
    queryFn: () => fetchAgentFeedCounts(null),
    refetchInterval: NAV_COUNT_REFETCH_MS,
  })

  const tasks = useQuery({
    queryKey: TASKS_KEY_TODAY,
    queryFn: fetchTodayTasks,
    refetchInterval: NAV_COUNT_REFETCH_MS,
  })

  /*
    ЧТО ИМЕННО СЧИТАЕТ КАЖДЫЙ БЕЙДЖ — собрано в одном месте, чтобы ответ на
    вопрос «что значит это число» не приходилось собирать по разметке.

    `awaiting_decision`, а НЕ `appeared` и не длина ленты: число обязано падать
    до нуля, когда человек разобрал очередь, — иначе бейдж перестаёт что-либо
    сообщать (P6-24).
  */
  return {
    activity: activity.data?.awaiting_decision ?? 0,
    triage: triage.data?.pending ?? 0,
    tasks: (tasks.data?.today.length ?? 0) + (tasks.data?.overdue.length ?? 0),
  }
}

export function NavSidebar({ collapsed, onToggle }: NavSidebarProps) {
  const counts = useNavCounts()
  const pathname = useRouterState({ select: (state) => state.location.pathname })

  return (
    <nav
      aria-label={NAV_LABEL}
      data-slot="nav-sidebar"
      className={cn(
        // Ширина — контракт § Layout & Shell, а не подбор: 240 и 72.
        'flex shrink-0 flex-col gap-xs border-r border-border bg-card py-md',
        collapsed ? 'w-[72px] px-xs' : 'w-[240px] px-s',
      )}
    >
      <ul className="relative flex flex-col gap-xs">
        {/*
          Линия метро: тонкий рельс через все станции. Только в развёрнутом
          виде — в рельсе 72px станции заменяют иконки, и линия была бы шумом.
        */}
        {collapsed ? null : (
          <span
            aria-hidden="true"
            className="pointer-events-none absolute top-5 bottom-5 left-[19px] w-[2px] rounded-full bg-border"
          />
        )}
        {ITEMS.map((item) => {
          const active = pathname === item.to || pathname.startsWith(`${item.to}/`)
          const Icon = item.icon
          const slot = item.slot
          const count = slot === undefined ? 0 : counts[slot]
          /*
            Станция пункта. Активная — залитый круг цвета линии с ореолом («вы
            здесь»), остальные — кольцо. `nav-active-rail` сохранён как имя
            индикатора активного пункта: узел навигации проверяет, что он есть
            ровно у активного, и смысл узла не изменился.
          */
          const station = active ? (
            <span
              aria-hidden="true"
              data-slot="nav-active-rail"
              className="size-4 shrink-0 rounded-full"
              style={{
                background: item.line,
                boxShadow: `0 0 0 3px var(--color-card), 0 0 0 5px color-mix(in srgb, ${item.line} 28%, transparent)`,
              }}
            />
          ) : (
            <span
              aria-hidden="true"
              className="mx-[2px] size-3 shrink-0 rounded-full border-[3px] bg-card"
              style={{ borderColor: item.line }}
            />
          )
          const link = (
            <Link
              to={item.to}
              aria-current={active ? 'page' : undefined}
              // Число входит в доступное имя пункта; при нуле — просто подпись.
              aria-label={item.accessible?.(count)}
              className={cn(
                'relative flex h-10 items-center gap-s rounded-md px-s outline-hidden',
                'text-body transition-colors duration-[120ms]',
                'focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2',
                'focus-visible:ring-offset-background',
                active
                  ? 'bg-muted font-semibold text-foreground'
                  : 'text-foreground/80 hover:bg-muted hover:text-foreground',
                collapsed && 'justify-center px-0',
              )}
            >
              {collapsed ? (
                // В рельсе — иконка цвета линии; число остаётся поверх неё.
                <span className="relative">
                  <Icon aria-hidden="true" className="size-5 shrink-0" style={{ color: item.line }} />
                  {active ? (
                    <span
                      aria-hidden="true"
                      data-slot="nav-active-rail"
                      className="absolute -bottom-s left-1/2 size-1.5 -translate-x-1/2 rounded-full"
                      style={{ background: item.line }}
                    />
                  ) : null}
                  {slot !== undefined ? <CountBadge count={count} collapsed slot={slot} /> : null}
                </span>
              ) : (
                station
              )}
              {collapsed ? <span className="sr-only">{item.label}</span> : item.label}
              {!collapsed && slot !== undefined ? (
                <CountBadge count={count} collapsed={false} slot={slot} />
              ) : null}
            </Link>
          )

          return (
            <li key={item.to} className="relative">
              {collapsed ? (
                <Tooltip>
                  <TooltipTrigger asChild>{link}</TooltipTrigger>
                  <TooltipContent side="right">{item.label}</TooltipContent>
                </Tooltip>
              ) : (
                link
              )}
            </li>
          )
        })}
      </ul>

      <div className="mt-auto">
        <Button
          variant="ghost"
          size="icon"
          onClick={onToggle}
          aria-label={collapsed ? SIDEBAR_EXPAND : SIDEBAR_COLLAPSE}
        >
          {collapsed ? <PanelLeftOpen aria-hidden="true" /> : <PanelLeftClose aria-hidden="true" />}
        </Button>
      </div>
    </nav>
  )
}

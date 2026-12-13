/**
 * Раздел «Настройки»: ряд вкладок и место под содержимое вкладки.
 *
 * **Ряд вкладок живёт ЗДЕСЬ, а не наследуется «как на предыдущем экране».**
 * § Промпты, правка P1-2: шесть промптов из восьми ссылались на другой экран
 * («the same tab row as the previous screen»), и это прямое противоречие
 * утверждению самого документа — Stitch не помнит предыдущий запрос, поэтому
 * такая ссылка означает «нарисуй как хочешь», и экраны разъезжаются. Ряд
 * продублирован внутрь Экрана 7 в спецификации и вынесен в один компонент здесь.
 *
 * **Подчёркивание активной вкладки — `--foreground`, а не акцент.** Тело
 * § Экрана 7 говорит об этом прямо («that underline is #F2F2F2, NOT the accent
 * colour»), и это согласуется с § Accent reserved for: полосой акцента
 * помечается активный пункт ЛЕВОЙ НАВИГАЦИИ, и только он. Вкладка внутри
 * раздела — не навигация приложения.
 *
 * **Обе вкладки существуют с этого плана.** Содержимое «Кастомных полей»
 * приезжает планом `01-13`; до него вкладка ведёт на честное пустое состояние с
 * названным владельцем, а не на Экран 8 «Такой записи нет». Вкладка, ведущая на
 * «такой записи нет», сообщала бы, что раздел сломан, — а он просто ещё не
 * наполнен.
 */

import { Link } from '@tanstack/react-router'
import { useEffect, useRef, type ReactNode } from 'react'

import { useSession } from '@/features/auth/session'
import { HEALTH_CAPABILITY } from '@/features/settings/health/api'
import {
  NAV_SETTINGS,
  SETTINGS_TABS_LABEL,
  SETTINGS_TAB_AGENT,
  SETTINGS_TAB_FIELDS,
  SETTINGS_TAB_HEALTH,
  SETTINGS_TAB_MAIL,
  SETTINGS_TAB_MESSENGERS,
  SETTINGS_TAB_PIPELINE,
  SETTINGS_TAB_TASK_STAGES,
  SETTINGS_TAB_TEAM,
  SETTINGS_TAB_TELEPHONY,
} from '@/lib/copy'
import { cn } from '@/lib/utils'

export type SettingsTab =
  | 'team'
  | 'fields'
  | 'mail'
  | 'agent'
  | 'messengers'
  | 'telephony'
  | 'pipeline'
  | 'task-stages'
  | 'health'

/**
 * «Почта» — третья вкладка (фаза 3, A-09): read-only наблюдаемость ящика и
 * шумовых правил. «Агент» — четвёртая (фаза 5, P5-18): кто ходит, в каком
 * режиме, чем думает и чем кончились последние ходы. Обе read-only по одному и
 * тому же доводу — конфиг наблюдаем, но не редактируется из UI, пока не
 * появилось требование его менять. Порядок — как в UI-SPEC § Экран 17:
 * «Кастомные поля» · «Команда» · «Почта» · «Агент».
 *
 * «Мессенджеры» — ПЯТАЯ вкладка (фаза 7, CHAN-10), и она добавляется В
 * СУЩЕСТВУЮЩИЙ ряд, а не рядом с ним. Третья read-only поверхность раздела по
 * тому же доводу, что «Почта» и «Агент»: канал включается конфигурацией
 * системы, и права включить его из интерфейса у процесса физически нет
 * (колоночный грант ревизии `0026`). Вкладка существует не ради симметрии —
 * канал, не подключённый вовсе, не имеет у клиентов ни одной идентичности, и
 * его заглушка видна ТОЛЬКО здесь.
 *
 * «Телефония» — ШЕСТАЯ вкладка (фаза 9, CHAN-08), и она добавляется В ТОТ ЖЕ
 * ряд по тому же доводу: канал подключается конфигурацией системы, все три
 * ручки роутера телефонии — `GET`, и пультом вкладка не является. Довод
 * «канал без идентичностей виден только здесь» действует у неё в полную силу.
 *
 * **Вкладка при этом несёт то, чего не несёт ни одна из пяти** — объявленную
 * границу компетенции продукта в правовом вопросе (P9-23). Это утверждение в
 * ДЕРЕВЕ интерфейса, а не в переписке, и дом у него ровно один.
 *
 * «Воронка» — СЕДЬМАЯ вкладка (фаза 10, DEAL-02), и она первая в ряду, кто
 * ПИШЕТ. Шесть предыдущих read-only по доводу A-09 («конфиг наблюдаем, но не
 * редактируется из UI, пока не появилось требование его менять»); здесь
 * требование есть и сформулировано критерием роадмапа дословно:
 * «администратор меняет состав и порядок стадий воронки без обращения к
 * разработчику». Поэтому у вкладки есть кнопки, и каждая из них — КОМАНДА
 * (`stage.create`, `stage.reorder`, `stage.archive`), то есть строка журнала
 * с образами «было → стало» и обратимость, а не второй путь записи.
 *
 * Вкладка встаёт ПОСЛЕДНЕЙ, а не рядом с «Кастомными полями», хотя предмет у
 * них родственный (обе правят форму домена). Порядок ряда — историческая
 * последовательность появления, и перестановка шести существующих вкладок
 * ради тематической группировки сдвинула бы мышечную память у всех, кто уже
 * работает, ради выгоды одного нового пункта.
 *
 * «Здоровье» — ВОСЬМАЯ вкладка (фаза 11, OPS-06), и она ПЕРВАЯ в ряду, которая
 * рисуется ПО ПРАВУ (P11-02). Семь предыдущих видны всем, кто вошёл; эта —
 * только тому, у кого есть `contour:read`. Довод — `D-18` и `P2-5`: числа
 * очередей, проходов и ошибок суть факты о КОНТУРЕ, а не о карточках
 * спрашивающего, и строка «Клиентов с индексом» уже была удалена ровно как
 * такая утечка. Прецедент формы — `AgentMetrics.tsx:130` («секции этому
 * человеку не полагается, и экран молчит о ней целиком»); разница масштаба —
 * там пропадала секция, здесь пропадает вкладка. Без права её нет ВОВСЕ: ни
 * отключённой, ни с подсказкой, — любая из двух сообщала бы, что поверхность
 * существует.
 *
 * **Цена названа: ряд впервые становится знающим про права.** Право читается
 * из ТОГО ЖЕ источника, что у всех поверхностей, — набора `capabilities`
 * сессии (`useSession`), а не из нового хранилища: второй источник знания о
 * правах разошёлся бы с первым молча. Набор — подсказка интерфейсу, а не
 * разрешение: решает сервер (`api/health.py`), прямой заход без права уводит
 * маршрут (`app/routes.tsx`), и вкладка по-прежнему встаёт ПОСЛЕДНЕЙ по
 * правилу порядка выше.
 *
 * «Этапы задач» — ДЕВЯТАЯ вкладка (фаза 12.2, TASK-05), и она ПЕРВАЯ, что
 * встаёт НЕ последней (B1, P12.2-21): сразу после «Воронки», а «Здоровье»
 * сдвигается на девятое место. Цена названа: правило порядка выше («порядок
 * появления») нарушено ради пары, собранной по предмету, — обе вкладки правят
 * этапы работы (стадии сделок и этапы задач), и человек ищет вторую рядом с
 * первой. Сдвигается ровно одна вкладка — «Здоровье», видимая только с
 * `contour:read`, то есть мышечная память большинства не тронута. Видна всем,
 * кто видит настройки (как «Воронка»); кнопки на ней — только у администратора.
 *
 * **Ряд не переносится на вторую строку НИКОГДА** (P12.2-21, блокирующая
 * задача Г). Оценка 2026-12-07: ~970 px подписей и полей против 976 px
 * доступных при 1280 — запас в несколько пикселей, а вес 600 у активной
 * вкладки шире. Перенос подписи «Кастомные поля» в две строки сломал бы ряд
 * высотой 40 на всех вкладках. Поэтому ряд — `whitespace-nowrap` и
 * прокручивается внутри себя (`overflow-x-auto`), а активная вкладка при
 * монтировании прокручена в видимую часть: человек, пришедший по ссылке на
 * девятую вкладку, видит, где он. Браузерное доказательство (ширины числами
 * при 1280×720) — за планом `12.2-14`.
 */
const TABS: ReadonlyArray<{
  readonly id: SettingsTab
  readonly title: string
  /** Право, без которого вкладки в ряду нет вовсе. Нет поля — вкладка видна всем вошедшим. */
  readonly capability?: string
  readonly to:
    | '/settings/fields'
    | '/settings/team'
    | '/settings/mail'
    | '/settings/agent'
    | '/settings/messengers'
    | '/settings/telephony'
    | '/settings/pipeline'
    | '/settings/task-stages'
    | '/settings/health'
}> = [
  { id: 'fields', title: SETTINGS_TAB_FIELDS, to: '/settings/fields' },
  { id: 'team', title: SETTINGS_TAB_TEAM, to: '/settings/team' },
  { id: 'mail', title: SETTINGS_TAB_MAIL, to: '/settings/mail' },
  { id: 'agent', title: SETTINGS_TAB_AGENT, to: '/settings/agent' },
  { id: 'messengers', title: SETTINGS_TAB_MESSENGERS, to: '/settings/messengers' },
  { id: 'telephony', title: SETTINGS_TAB_TELEPHONY, to: '/settings/telephony' },
  { id: 'pipeline', title: SETTINGS_TAB_PIPELINE, to: '/settings/pipeline' },
  { id: 'task-stages', title: SETTINGS_TAB_TASK_STAGES, to: '/settings/task-stages' },
  {
    id: 'health',
    title: SETTINGS_TAB_HEALTH,
    to: '/settings/health',
    capability: HEALTH_CAPABILITY,
  },
]

export interface SettingsLayoutProps {
  readonly active: SettingsTab
  readonly children: ReactNode
}

export function SettingsLayout({ active, children }: SettingsLayoutProps) {
  const capabilities = useSession((state) => state.me?.capabilities)
  const tabs = TABS.filter(
    (tab) => tab.capability === undefined || capabilities?.includes(tab.capability) === true,
  )
  const activeTab = useRef<HTMLAnchorElement | null>(null)

  // Активная вкладка — в видимой части ряда (P12.2-21). `nearest` по обеим
  // осям: ряд, который и так виден целиком, не двигается вовсе, и страница по
  // вертикали не прокручивается ради вкладки.
  useEffect(() => {
    activeTab.current?.scrollIntoView({ inline: 'nearest', block: 'nearest' })
  }, [active])

  return (
    <div data-slot="settings-layout" className="flex min-w-0 flex-col gap-lg">
      <h1 className="sr-only">{NAV_SETTINGS}</h1>

      {/* Ряд 40px на хайрлайне во всю ширину контентной области (§ Экран 7).
          Подписи не переносятся, ряд прокручивается внутри себя (P12.2-21).
          Поле `xs` с отрицательным полем той же величины — место для кольца
          фокуса 2+2: контейнер прокрутки обрезает всё, что выходит за его
          край, а раскладка ряда от этой пары не сдвигается ни на пиксель. */}
      <nav aria-label={SETTINGS_TABS_LABEL} className="border-b border-border">
        <ul
          data-slot="settings-tab-row"
          className="-m-xs flex list-none overflow-x-auto whitespace-nowrap p-xs"
        >
          {tabs.map((tab) => {
            const current = tab.id === active
            return (
              <li key={tab.id} className="shrink-0">
                <Link
                  ref={current ? activeTab : undefined}
                  to={tab.to}
                  aria-current={current ? 'page' : undefined}
                  data-slot="settings-tab"
                  className={cn(
                    'flex h-10 items-center border-b-2 px-lg text-label',
                    'outline-hidden focus-visible:ring-2 focus-visible:ring-ring',
                    'focus-visible:ring-offset-2 focus-visible:ring-offset-background',
                    current
                      ? 'border-foreground font-semibold text-foreground'
                      : 'border-transparent text-muted-foreground hover:text-foreground',
                  )}
                >
                  {tab.title}
                </Link>
              </li>
            )
          })}
        </ul>
      </nav>

      {children}
    </div>
  )
}

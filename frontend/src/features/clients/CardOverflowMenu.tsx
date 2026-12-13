/**
 * Меню «ещё» в шапке карточки клиента.
 *
 * **Отдельный файл при одном пункте меню — это не преждевременность, а
 * границы владения.** План `01-12` добавляет сюда «Дать доступ» (ACCESS-03),
 * план `01-13` — операции над полями. Если бы меню жило внутри
 * `CardHeaderActions.tsx`, каждый из них редактировал бы чужой файл, а волны
 * идут параллельно.
 *
 * `⋯` — одно из ровно трёх мест, где icon-only кнопка допустима (§ 0.3:
 * закрыть, «ещё», развернуть/свернуть). Поэтому обязательны `aria-label` и
 * минимальная цель 40×40.
 *
 * **Диалог выдачи смонтирован ЗДЕСЬ, а не в шапке карточки.** Причина —
 * та же граница владения: `CardHeaderActions.tsx` в этой волне принадлежит
 * плану `01-11`, и передать через него `onGrantAccess` означало бы править
 * чужой файл в параллельной волне. Меню владеет своим пунктом целиком, включая
 * то, что этот пункт открывает.
 *
 * **Запись подставляется, если её передали, и выбирается, если нет.** Проп
 * `subject` доезжает от карточки через шапку — то есть появится, когда владелец
 * `CardHeaderActions.tsx` прокинет две строки. До тех пор диалог открывается с
 * пикером записей, ограниченным теми же границами видимости (`GET
 * /api/clients/lookup`, D-18). Это не заглушка: путь работает целиком, просто
 * стоит одного лишнего выбора.
 */

import { MoreHorizontal } from 'lucide-react'
import { useEffect, useState } from 'react'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { useSession } from '@/features/auth/session'
import { TaskSheet } from '@/features/tasks/TaskSheet'
import {
  TemporaryAccessDialog,
  type GrantSubject,
} from '@/features/team/TemporaryAccessDialog'
import { type TeamMember, fetchTeam } from '@/features/team/api'
import { CTA_RETRY, GRANT_ACCESS_MENU_ITEM, TASK_MENU_ITEM } from '@/lib/copy'
import { toast } from 'sonner'

export const OVERFLOW_MENU_LABEL = 'Ещё'
export const OPEN_IN_NEW_TAB = 'Открыть в новой вкладке'

/** Право, без которого пункт «Дать доступ» не рендерится вовсе. */
export const GRANT_CAPABILITY = 'access_grant:create'

export interface CardOverflowMenuProps {
  /** Адрес карточки. Пункт меню открывает именно его, а не «текущую страницу». */
  readonly href: string

  /**
   * Карточка, для которой ставится задача (пункт «Поставить задачу», `06-20`).
   *
   * Не передан — пункта нет вовсе. Задача без клиента командой `task.create`
   * не создаётся (субъект-клиент, план `06-11`), и пункт, открывающий форму,
   * которую нечем отправить, был бы неработающей кнопкой.
   */
  readonly clientId?: string

  /**
   * Запись, к которой выдаётся доступ. Не передана — диалог предложит выбрать.
   * Прокидывается карточкой через `CardHeaderActions`; см. докстроку модуля.
   */
  readonly subject?: GrantSubject
}

/**
 * Пункт «Дать доступ» скрывается **отсутствием права, а не `disabled`.**
 *
 * § Экран 7 и реестр угроз требуют, чтобы у пользователя без
 * `access_grant:create` пункта не было вовсе. Отключённый пункт сообщал бы, что
 * такая операция существует и кем-то доступна, — то есть описывал бы модель
 * прав контура тому, кому её не показывают (то же решение, что у ответа 403 на
 * сервере: недостающее право в тело не попадает).
 *
 * Набор прав — **подсказка интерфейсу, а не разрешение**: решение принимает
 * `require_capability` на сервере, и спрятанный пункт защитой не является и
 * никогда ею не станет.
 */
export function CardOverflowMenu({ href, subject, clientId }: CardOverflowMenuProps) {
  const capabilities = useSession((state) => state.me?.capabilities)
  const mayGrant = capabilities?.includes(GRANT_CAPABILITY) ?? false

  const [open, setOpen] = useState(false)
  /*
    Sheet «Новая задача» смонтирован ЗДЕСЬ — по тому же доводу, по которому
    здесь же живёт диалог выдачи доступа: меню владеет своим пунктом целиком,
    включая то, что этот пункт открывает. Новой поверхности пункт не заводит —
    он открывает Sheet плана `06-18` с предзаполненным клиентом.
  */
  const [creatingTask, setCreatingTask] = useState(false)
  const [people, setPeople] = useState<readonly TeamMember[]>([])

  // Список людей запрашивается только когда диалог открыт: до этого он не нужен
  // никому, а лишний запрос на каждой карточке — это лишний запрос на каждой
  // карточке.
  useEffect(() => {
    if (!open || people.length > 0) return
    void fetchTeam()
      .then(setPeople)
      .catch(() => setPeople([]))
  }, [open, people.length])

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            variant="ghost"
            size="icon"
            aria-label={OVERFLOW_MENU_LABEL}
            data-slot="card-overflow-trigger"
            className="size-10"
          >
            <MoreHorizontal aria-hidden="true" />
          </Button>
        </DropdownMenuTrigger>

        <DropdownMenuContent align="end">
          <DropdownMenuItem
            onSelect={() => {
              // `noopener` обязателен: без него открытая вкладка получает
              // `window.opener` и может переписать адрес исходной.
              window.open(href, '_blank', 'noopener,noreferrer')
            }}
          >
            {OPEN_IN_NEW_TAB}
          </DropdownMenuItem>

          {clientId === undefined ? null : (
            /* Пометка отдельным атрибутом — тот же довод, что у «Дать доступ». */
            <DropdownMenuItem data-create-task="true" onSelect={() => setCreatingTask(true)}>
              {TASK_MENU_ITEM}
            </DropdownMenuItem>
          )}

          {mayGrant ? (
            /*
              Пометка отдельным атрибутом, а НЕ `data-slot`: `DropdownMenuItem`
              ставит `data-slot="dropdown-menu-item"` сам и разворачивает пропсы
              ПОСЛЕ него, поэтому свой `data-slot` молча затёр бы общий — и
              запрос «все пункты меню» перестал бы находить этот пункт. Отказ
              тихий: разметка выглядит правильной, а проба видит меню из одного
              пункта. Наблюдалось в браузере при приёмке этого плана.
            */
            <DropdownMenuItem data-grant-access="true" onSelect={() => setOpen(true)}>
              {GRANT_ACCESS_MENU_ITEM}
            </DropdownMenuItem>
          ) : null}
        </DropdownMenuContent>
      </DropdownMenu>

      {clientId === undefined ? null : (
        <TaskSheet
          open={creatingTask}
          onOpenChange={setCreatingTask}
          clientId={clientId}
          /*
            Список задач этот экран не показывает, перезагружать нечего:
            поставленная отсюда задача видна на «На сегодня» и в ленте клиента
            обычным путём. Отказ показывается СЛОВАМИ СЕРВЕРА, «Повторить» ведёт
            в ту же попытку — форма `TriageDetail` и `TodayScreen` дословно.
          */
          onCreated={() => setCreatingTask(false)}
          onRejected={(reason, retry) => {
            toast(reason, { action: { label: CTA_RETRY, onClick: retry } })
          }}
        />
      )}

      {mayGrant ? (
        <TemporaryAccessDialog
          open={open}
          onOpenChange={setOpen}
          subject={subject ?? null}
          people={people}
        />
      ) : null}
    </>
  )
}

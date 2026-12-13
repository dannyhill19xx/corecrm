/**
 * Правая полка карточки: реквизиты, контактные лица, кастомные поля.
 *
 * **Полка — форма, лента — контент.** Это и есть анти-CRM-ход § 0.1: обычная
 * CRM показывает форму из двадцати полей и прячет переписку, а мы делаем
 * наоборот, ничего не теряя. Ширина 360px фиксирована (§ Layout & Shell).
 *
 * **Секция «Реквизиты» правится с этого плана** (`01-15`, `CLIENT-12`).
 * Состояния «просмотр · редактирование · ошибка валидации · сохранение», их
 * разметка и единственный путь записи живут в `RequisitesEditor`; полка знает о
 * них ровно столько, сколько нужно, чтобы поставить секцию на место и передать
 * вниз просьбу перечитать карточку. Ради этой границы полка и вынесена отдельным
 * файлом — `ClientCard.tsx` от появления редактирования не переписывался.
 *
 * Цифры набираются **табличными** (`.num`), но НЕ моноширинным: § Typography
 * прямо оговаривает, что ИНН и ОГРН моно не набираются — им хватает табличных
 * цифр Inter, а моно делает их похожими на код.
 *
 * **Акцент в полке появляется только на время редактирования.** § Экран 3b
 * («There is NO accent colour anywhere in this panel») описывает состояние
 * просмотра, в котором кнопок нет вовсе; в состоянии редактирования § Accent
 * reserved for пункт 1 называет «Сохранить» поимённо. В просмотре акцентных
 * узлов в полке по-прежнему ноль — это замеряется в браузере.
 */

import type { AgentFactTarget } from '@/components/AgentFactRow'
import type { ClientCardView } from '@/features/clients/api'
import { ContactsSection } from '@/features/clients/ContactsSection'
import { CustomFieldsSection } from '@/features/clients/CustomFieldsSection'
import { REQUISITES_TITLE, RequisitesEditor } from '@/features/clients/RequisitesEditor'
import { ResponsibleEditor } from '@/features/clients/ResponsibleEditor'
import { DocumentFieldsBlock } from '@/features/documents/DocumentFieldsBlock'
import { ChannelBlock } from '@/features/messenger/ChannelBlock'
import { cn } from '@/lib/utils'

export { REQUISITES_TITLE }

export interface FactsRailProps {
  readonly client: ClientCardView
  readonly className?: string
  /** Заголовок секции реквизитов скрывается, когда полка схлопнута в `Collapsible`. */
  readonly showRequisitesHeading?: boolean
  /**
   * Эта ли копия полки сейчас на экране.
   *
   * **Проп обязательный, и умолчания у него нет намеренно.** Копий полки на
   * карточке ДВЕ, переключает их CSS, и умолчание означало бы, что место
   * монтирования может о признаке забыть и получить молча работающее не то —
   * ровно тот класс ошибки, из-за которого пересечение брейкпойнта оставляло
   * экран без единственной акцентной кнопки (`01-REVIEW § CR-02`). Потребитель
   * у полки один; у трёх редакторов ниже потребителей много, и там умолчание
   * `true` оправдано — см. их пропы.
   */
  readonly interactive: boolean
  /** Карточку перечитывает её владелец: шапка и лента живут выше полки. */
  readonly onClientChanged?: () => void
  /**
   * Довести ленту до последней сессии канала (Экран 25).
   *
   * Проп проходит полку НАСКВОЗЬ и ею не используется: наводит ленту карточка,
   * потому что лента её ребёнок, а полка про ленту ничего не знает и знать не
   * должна. Копий полки на карточке две, и обе получают один и тот же
   * обработчик — иначе блок «Каналы» на узкой ширине вёл бы в никуда.
   */
  readonly onOpenSession?: (interactionId: string) => void
  /**
   * Довести ленту до фрагмента-источника извлечённого поля (Экран 30).
   *
   * **Проп обязательный, и умолчания у него нет намеренно** — то же решение и
   * тот же довод, что у `interactive` и у пары обработчиков блока «Каналы»:
   * копий полки на карточке ДВЕ, переключает их CSS, и копия без обработчика
   * показала бы строку поля не кнопкой ровно на той ширине, где её и нажимают.
   *
   * Отличие от `onOpenSession`, который необязателен: у канала БЫВАЕТ строка
   * без переписки, то есть законное «вести некуда». У извлечённого поля такого
   * состояния не существует — ссылка есть у КАЖДОЙ строки по построению
   * (`D-18`), и необязательный проп заставил бы завести ветку под исход,
   * которого нет.
   */
  readonly onOpenSpan: (target: AgentFactTarget) => void
}

export function FactsRail({
  client,
  className,
  showRequisitesHeading = true,
  interactive,
  onClientChanged,
  onOpenSession,
  onOpenSpan,
}: FactsRailProps) {
  return (
    <div
      data-slot="facts-rail"
      className={cn('flex flex-col gap-lg rounded-lg border border-border bg-card p-lg', className)}
    >
      <RequisitesEditor
        client={client}
        showHeading={showRequisitesHeading}
        interactive={interactive}
        onSaved={onClientChanged}
      />

      <hr className="border-t border-border" />
      {/*
        Секция «Ответственный» — СОСЕД реквизитов, а не их часть, и это не вкус.
        Заголовок «Реквизиты» и кнопка «Изменить» живут внутри
        `requisites-section`, а подпись кнопки — общая строка § Copywriting.
        Вложенная секция дала бы вторую кнопку с тем же доступным именем внутри
        того же узла, к которому скоупится вся спека реквизитов, — и strict mode
        Playwright уронил бы её запросы «Изменить», а `getByRole` в юнит-тестах
        упал бы на множественном совпадении. Порядок чтения § Экрана 3b:
        реквизиты, ответственный, контактные лица, кастомные поля.
      */}
      <ResponsibleEditor client={client} interactive={interactive} onSaved={onClientChanged} />

      {/*
        Блок «Каналы» — между «Реквизитами» и «Контактными лицами»
        (`07-UI-SPEC` § Экран 25). Он САМ решает, существовать ли: каналов у
        клиента может не быть ни одного, и тогда нет ни блока, ни разделителя
        перед ним — поэтому хайрлайн стоит ВНУТРИ блока, а не снаружи, как у
        соседей. Разделитель, оставшийся от несуществующего блока, читался бы
        как секция, которую забыли наполнить.
      */}
      <ChannelBlock
        clientId={client.id}
        onOpenSession={onOpenSession}
        className="border-t border-border pt-lg"
      />

      {/*
        Блок «Из документов» — между «Каналами» и «Контактными лицами»
        (`08-UI-SPEC` § Экран 30). Порядок чтения полки: сначала кто это, потом
        чем с ним говорить, потом что известно из бумаг, потом кто конкретно с
        той стороны. Хайрлайн — ВНУТРИ блока, по той же причине, что у
        «Каналов»: извлечённых полей может не быть ни одного, и тогда нет ни
        блока, ни разделителя перед ним.
      */}
      <DocumentFieldsBlock
        clientId={client.id}
        onOpenSpan={onOpenSpan}
        className="border-t border-border pt-lg"
      />

      <hr className="border-t border-border" />
      <ContactsSection contacts={client.contacts} />

      <hr className="border-t border-border" />
      {/*
        Секция получает идентификатор карточки и просьбу перечитать её — с
        плана `01-13` кастомные поля правятся так же, как реквизиты, и тем же
        единственным путём записи. Сохранения при этом ДВА независимых: единица
        отката — действие, а объединять две формы в одно действие план `01-15`
        прямо запретил в своей «готовности к следующей фазе».
      */}
      <CustomFieldsSection
        extensions={client.extensions}
        clientId={client.id}
        interactive={interactive}
        onSaved={onClientChanged}
      />
    </div>
  )
}

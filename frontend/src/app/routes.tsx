/**
 * Дерево маршрутов.
 *
 * **Владение и порядок.** Этот план заводит `/login` (без оболочки), `/` с
 * редиректом на `/clients`, защищённый layout-маршрут и `/system`. Последующие
 * планы регистрируют свои маршруты **в этом же файле**, каждый в своей волне,
 * поэтому параллельной записи не возникает:
 *
 *   • 01-07 (волна 4) — `/clients` и `/clients/$clientId`
 *   • 01-09 (волна 6) — splat `$` на `NotFoundScreen` (Экран 8)
 *   • 01-12 (волна 7) — `/settings` (редирект), `/settings/team` и РЕГИСТРАЦИЯ
 *     `/settings/fields` с пустым состоянием
 *   • 01-13 (волна 8) — содержимое `/settings/fields`: одна строка, `component`
 *
 * **`/settings/fields` зарегистрирован здесь намеренно, вопреки исходному
 * разделению.** Ряд вкладок § Экрана 7 обязан вести на обе вкладки, а
 * типизированный `Link` не принимает адрес, отсутствующий в дереве маршрутов, —
 * то есть без регистрации экран «Команда» не прошёл бы `tsc`. Волна 8 идёт
 * после слияния этой, поэтому параллельной записи не возникает.
 *
 * **Фильтры списка живут в адресе, а не в состоянии компонента.** `q` и
 * `responsible` — параметры поиска маршрута, поэтому суженный список
 * пересылается ссылкой и переживает перезагрузку. Побочная выгода: пустое
 * состояние «Ничего не найдено» достижимо и проверяемо, хотя палитру команд
 * (⌘K) подключает только план 01-09.
 *
 * **Охрана маршрутов.** `beforeLoad` защищённого layout спрашивает сессию у
 * сервера. Гость, открывший защищённый адрес, получает экран входа, а не пустую
 * оболочку: последнее — это интерфейс, который выглядит работающим и не
 * работает.
 */

import { createRootRoute, createRoute, Outlet, redirect } from '@tanstack/react-router'
import { useState } from 'react'
import { toast } from 'sonner'

import type { AgentFactTarget } from '@/components/AgentFactRow'
import { AppShell } from '@/components/AppShell'
import { NotFoundScreen } from '@/components/NotFoundScreen'
import { ActivityFeed } from '@/features/activity/ActivityFeed'
import { AgentSettings } from '@/features/agent/AgentSettings'
import { LoginScreen } from '@/features/auth/LoginScreen'
import { ensureSession, refreshSession, useSession } from '@/features/auth/session'
import { ClientCard } from '@/features/clients/ClientCard'
import { ClientList } from '@/features/clients/ClientList'
import { StageBoard } from '@/features/deals/StageBoard'
import { DuplicateList } from '@/features/duplicates/DuplicateList'
import { MergeDialog } from '@/features/duplicates/MergeDialog'
import type { DuplicateCandidate } from '@/features/duplicates/api'
import { IMPORT_CAPABILITY } from '@/features/import/api'
import { ImportPreview } from '@/features/import/ImportPreview'
import { ImportScreen } from '@/features/import/ImportScreen'
import { ActivitySlice } from '@/features/reports/ActivitySlice'
import { FunnelSlice } from '@/features/reports/FunnelSlice'
import { LoadSlice } from '@/features/reports/LoadSlice'
import { ReportsLayout } from '@/features/reports/ReportsLayout'
import { SettingsLayout } from '@/features/settings/SettingsLayout'
import { CustomFieldsAdmin } from '@/features/settings/fields/CustomFieldsAdmin'
import { HEALTH_CAPABILITY } from '@/features/settings/health/api'
import { HealthSettings } from '@/features/settings/health/HealthSettings'
import { MailSettings } from '@/features/settings/mail/MailSettings'
import { MessengerSettings } from '@/features/settings/messengers/MessengerSettings'
import { PipelineSettings } from '@/features/settings/pipeline/PipelineSettings'
import { TaskStageSettings } from '@/features/settings/task-stages/TaskStageSettings'
import { TelephonySettings } from '@/features/settings/telephony/TelephonySettings'
import { SystemVersionScreen } from '@/features/system/SystemVersionScreen'
import { TodayScreen } from '@/features/tasks/TodayScreen'
import { TeamScreen } from '@/features/team/TeamScreen'
import { TriageScreen } from '@/features/triage/TriageScreen'
import type { TriageTab } from '@/features/triage/api'
import { CTA_RETRY, IMPORT_DONE_LINK, IMPORT_DONE_TOAST, MERGED_TOAST } from '@/lib/copy'

/**
 * ВХОД В СИСТЕМУ ВЕДЁТ НА «ЧТО ПРОИСХОДИТ», И МЕСТ ЭТОГО РЕШЕНИЯ РОВНО ТРИ.
 *
 * UI-01 читается буквально: «вход в систему — „что происходит“, а не таблица со
 * стадиями». Но «вход» — это не одна точка кода, а три, и общего кода у них нет
 * ПО ПОСТРОЕНИЮ маршрутизатора:
 *
 *   1. `beforeLoad` экрана входа — вошедший открыл `/login` (закладка, вторая
 *      вкладка, кнопка «назад»);
 *   2. `onSignedIn` того же экрана — человек только что ввёл пароль;
 *   3. `beforeLoad` корневого `/` — открыт адрес контура без пути.
 *
 * Первые два живут на экране входа по разные стороны аутентификации, третий —
 * на корне приложения. Свести их к одному месту нечем: два из трёх исполняются
 * ДО того, как известен исход входа, а третий — вместо экрана. Поэтому
 * константа не помогла бы: расходится не адрес, а решение о переходе.
 *
 * Отсюда и форма проверки: узел на КАЖДЫЙ из трёх, а не один на «редиректы
 * ведут куда надо». Правка одного места из трёх даёт «вошёл — попал не туда»
 * ровно на одном пути, и находят это глазами через месяц.
 *
 * `/clients` при этом остаётся обычным рабочим маршрутом: список клиентов
 * никуда не делся, он перестал быть входом.
 */
const ENTRY_POINT = '/activity' as const

const rootRoute = createRootRoute({ component: Outlet })

/** Экран входа. Единственный маршрут вне оболочки. */
const loginRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/login',
  beforeLoad: async () => {
    // Вошедшему на экране входа делать нечего. МЕСТО 1 из 3 (см. ENTRY_POINT).
    if (await ensureSession()) throw redirect({ to: ENTRY_POINT })
  },
  component: LoginRoute,
})

function LoginRoute() {
  const navigate = loginRoute.useNavigate()
  return (
    <LoginScreen
      onSignedIn={() => {
        // МЕСТО 2 из 3. Оно отдельное от места 1 потому, что исполняется по
        // другую сторону аутентификации: там сессия уже была, здесь она только
        // что появилась.
        void navigate({ to: ENTRY_POINT })
      }}
    />
  )
}

/**
 * Защищённый layout. Всё, что внутри, требует сессии и живёт в оболочке.
 *
 * `id`, а не `path`: маршрут не добавляет сегмента в адрес, он добавляет
 * условие и обрамление.
 */
const appRoute = createRoute({
  getParentRoute: () => rootRoute,
  id: 'app',
  beforeLoad: async () => {
    if (!(await ensureSession())) throw redirect({ to: '/login' })
  },
  component: AppLayout,
})

function AppLayout() {
  const navigate = appRoute.useNavigate()
  return (
    <AppShell
      onSignedOut={() => {
        void navigate({ to: '/login' })
      }}
      onOpenClient={(clientId, target) => {
        // Цель внутри карточки едет параметрами адреса, а не состоянием: ссылка
        // из палитры обязана быть той же, что ссылка из ответа, а состояние
        // нельзя ни скопировать, ни переслать (D-69).
        void navigate({
          to: '/clients/$clientId',
          params: { clientId },
          search: { span: target?.span, event: target?.event },
        })
      }}
    >
      <Outlet />
    </AppShell>
  )
}

/**
 * Корень приложения — не экран, а решение, куда идти. МЕСТО 3 из 3.
 *
 * Здесь UI-01 виден яснее всего: до фазы 6 корень вёл на `/clients`, то есть
 * продукт открывался таблицей со стадиями. Теперь он открывается тем, что
 * произошло.
 */
const indexRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/',
  beforeLoad: () => {
    throw redirect({ to: ENTRY_POINT })
  },
})

/**
 * Список клиентов. Фильтры — параметры поиска маршрута.
 *
 * `validateSearch` намеренно **отбрасывает** всё, что не строка, вместо того
 * чтобы падать: адрес приходит извне, и «сломанная ссылка» должна показывать
 * список, а не белый экран. Валидация значений по существу (курсор, права)
 * живёт на сервере, где она чего-то стоит.
 */
const clientsRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/clients',
  validateSearch: (search: Record<string, unknown>): ClientsSearch => ({
    q: typeof search.q === 'string' && search.q.trim() ? search.q : undefined,
    responsible:
      typeof search.responsible === 'string' && search.responsible ? search.responsible : undefined,
  }),
  component: ClientsRoute,
})

interface ClientsSearch {
  readonly q?: string
  readonly responsible?: string
}

function ClientsRoute() {
  const navigate = clientsRoute.useNavigate()
  const search = clientsRoute.useSearch()
  return (
    <ClientList
      query={{ q: search.q, responsible: search.responsible }}
      onOpen={(clientId) => {
        void navigate({ to: '/clients/$clientId', params: { clientId } })
      }}
      onResponsibleChange={(responsible) => {
        // Фильтр живёт в адресе, а не в состоянии компонента: суженный список
        // пересылается ссылкой и переживает перезагрузку.
        void navigate({ to: '/clients', search: { q: search.q, responsible } })
      }}
      onImport={() => {
        void navigate({ to: '/clients/import' })
      }}
    />
  )
}

/**
 * Цель глубокой ссылки на карточку (D-36).
 *
 * `span` — фрагмент, на который ссылается ответ: лента отдаётся окном ВОКРУГ
 * события, событие раскрывается, фрагмент подсвечивается. `event` — то же самое
 * без подсветки: он нужен строкам обычного поиска, у которых спана нет. `deal` —
 * сделка, строку которой подсвечивает блок «Сделки»: этим адресом карточка
 * доски ведёт на карточку клиента (`10-UI-SPEC § P10-10`, план `10-21`).
 *
 * **Все три необязательны и независимы**, поэтому это три параметра, а не один
 * с префиксом: адрес пересылают, и разбирать `span:...` руками пришлось бы в
 * каждом месте, которое эту ссылку строит. Третий член семьи заведён ТОЙ ЖЕ
 * грамматикой и тем же разбором намеренно: третья грамматика адреса — это
 * третий способ читать одно и то же.
 */
export interface ClientCardSearch {
  readonly span?: string
  readonly event?: string
  readonly deal?: string
}

/**
 * **Не строка — отбрасывается молча**, тем же способом, что `q` и
 * `responsible` у списка. Адрес приходит извне: ссылку пересылают в переписке,
 * её режут почтовые клиенты, её правят руками. Падение на разборе параметра
 * дало бы белый экран вместо карточки — то есть потерю ВСЕЙ записи из-за
 * испорченного хвоста адреса.
 *
 * Проверки по существу здесь нет намеренно: существует ли фрагмент, жив ли он
 * после перенарезки и виден ли он спрашивающему — знает только сервер, и промах
 * он отдаёт одной строкой на все три случая (D-18, правило 3). Регулярка на
 * форму идентификатора добавила бы второе место, где эта ссылка «не подошла», и
 * второй текст рядом с единственным разрешённым.
 *
 * Функция объявлена отдельно, а не встроена в маршрут: разбор адреса, который
 * приходит от кого угодно, проверяется узлами напрямую, а не через отрисовку
 * всего экрана.
 */
export function validateClientCardSearch(search: Record<string, unknown>): ClientCardSearch {
  const asId = (value: unknown): string | undefined =>
    typeof value === 'string' && value.trim() ? value : undefined
  return { span: asId(search.span), event: asId(search.event), deal: asId(search.deal) }
}

/**
 * Карточка клиента. Идентификатор — сегмент адреса, поэтому ссылка глубокая.
 *
 * Новых маршрутов фаза 2 не заводит: два параметра поиска — единственная правка
 * адресного пространства во всей фазе.
 */
const clientCardRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/clients/$clientId',
  validateSearch: validateClientCardSearch,
  component: ClientCardRoute,
})

function ClientCardRoute() {
  const navigate = clientCardRoute.useNavigate()
  const { clientId } = clientCardRoute.useParams()
  const search = clientCardRoute.useSearch()
  return (
    <ClientCard
      clientId={clientId}
      /*
        Параметра нет — блок в обычном виде. Значение `undefined` до карточки
        доезжает как есть: подставлять сюда «какую-нибудь» сделку значило бы
        подсвечивать строку, которую человек не просил.
      */
      deal={search.deal}
      onBackToClients={() => {
        void navigate({ to: '/clients' })
      }}
      /*
        «Что дальше» блока «Коротко» уводит в задачу. Переход принадлежит
        МАРШРУТУ, а не карточке: адрес `/tasks?task=…` и его разбор объявлены
        здесь же, и карточка о них знать не обязана.
      */
      onOpenTask={(taskId) => {
        void navigate({ to: '/tasks', search: { task: taskId } })
      }}
    />
  )
}

/**
 * Экран 37 — загрузка клиентов из файла (`/clients/import`, фаза 10, `DATA-03`).
 *
 * **Это МАРШРУТ, а не поверхность над списком, и разница названа.** Загрузка
 * документа (Экран 27) живёт поверхностью внутри карточки, потому что её исход
 * — запись в ленте тут же. Исход этой загрузки — предпросмотр, который решение
 * 7 владельца поселило строкой в базе СО СРОКОМ; состояние, переживающее
 * перезагрузку в базе и не переживающее её на экране, — решение, исполненное
 * наполовину (`P10-17`).
 *
 * **Статический сегмент `import` ранжируется ВЫШЕ параметра `$clientId`**, то
 * есть `/clients/import` не перехватывается карточкой клиента. Свойство
 * маршрутизатора, а не наше, поэтому на него стоит узел
 * (`ImportPreview.test.tsx`): правило ранжирования правит библиотека, а не мы.
 *
 * **Состояние 13 — Экран 8, а не пустая оболочка.** Нет права `client:import`
 * — маршрут отвечает СУЩЕСТВУЮЩИМ экраном «Такой записи нет», тем же, что
 * несуществующий адрес (D-18, правило 4): различие двух текстов само сообщало
 * бы, что поверхность есть, просто не для вас. Решение при этом принимает
 * сервер — спрятанный маршрут защитой не является и никогда ею не станет.
 */
const clientsImportRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/clients/import',
  component: ClientsImportRoute,
})

function ClientsImportRoute() {
  const navigate = clientsImportRoute.useNavigate()
  const mayImport = useSession((state) => state.me?.capabilities.includes(IMPORT_CAPABILITY))

  if (mayImport !== true) {
    return (
      <NotFoundScreen
        onBackToClients={() => {
          void navigate({ to: '/clients' })
        }}
      />
    )
  }

  return (
    <ImportScreen
      onCreated={(importId) => {
        void navigate({ to: '/clients/import/$importId', params: { importId } })
      }}
      onCancel={() => {
        void navigate({ to: '/clients' })
      }}
    />
  )
}

/**
 * Экран 37, шаг 2 — предпросмотр по своему адресу.
 *
 * **`$importId` — параметр ПУТИ, а не поиска, и это решение о природе
 * предмета:** предпросмотр есть РЕСУРС со сроком жизни, а не фильтр над
 * экраном. Параметром поиска адресуются сужения списка (`q`, `responsible`) и
 * подсветки (`span`, `event`, `deal`) — то, что можно снять, оставшись на том
 * же экране. Снять `importId` нельзя: без него экрана нет вовсе.
 *
 * Отсюда и главное свойство: адрес ПЕРЕЖИВАЕТ ПЕРЕЗАГРУЗКУ и пересылается
 * ссылкой, потому что переживает её сама строка предпросмотра — в базе, со
 * своим сроком. Истечение срока при этом не превращает адрес в `404`: сервер
 * отдаёт просроченную строку наравне с живой намеренно, а экран ГОВОРИТ, что
 * предпросмотра больше нет и что делать дальше.
 *
 * **Тост поднимает ВЛАДЕЛЕЦ МАРШРУТА, а не экран** (форма `dealsRoute` и
 * `settingsPipelineRoute`): тост — поверхность приложения, и экран,
 * поднимающий его сам, стал бы вторым местом, где решается, как продукт
 * сообщает об исходе.
 *
 * **Ссылка «Показать кандидатов-дублей» в тосте ВКЛЮЧЕНА планом `10-24`**, и
 * это закрытие обещания, данного планом `10-23`: тогда её не рисовали, потому
 * что маршрута `/clients/duplicates` не существовало, а ссылка в никуда хуже
 * отсутствующей — её нажмут, и Экран 8 прочитается как поломка только что
 * удавшейся загрузки. Маршрут появился в этом же плане, и узел, стороживший её
 * отсутствие, снят тем же коммитом.
 */
const clientsImportPreviewRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/clients/import/$importId',
  component: ClientsImportPreviewRoute,
})

function ClientsImportPreviewRoute() {
  const navigate = clientsImportPreviewRoute.useNavigate()
  const { importId } = clientsImportPreviewRoute.useParams()
  const mayImport = useSession((state) => state.me?.capabilities.includes(IMPORT_CAPABILITY))

  if (mayImport !== true) {
    return (
      <NotFoundScreen
        onBackToClients={() => {
          void navigate({ to: '/clients' })
        }}
      />
    )
  }

  return (
    <ImportPreview
      importId={importId}
      onApplied={(created) => {
        void navigate({ to: '/clients' })
        /*
          Состояние 9 Экрана 37 целиком: исход НАЗВАН числом и предлагает
          следующий шаг. Именно загрузка из файла производит дубли (`D-10-20`:
          две строки с одним адресом дают одну карточку с идентичностью и одну
          без неё), поэтому очередь кандидатов — не произвольная ссылка рядом, а
          продолжение только что сделанной работы.
        */
        toast(IMPORT_DONE_TOAST(created), {
          action: {
            label: IMPORT_DONE_LINK,
            onClick: () => {
              void navigate({ to: '/clients/duplicates' })
            },
          },
        })
      }}
      onReload={() => {
        void navigate({ to: '/clients/import' })
      }}
      onCancel={() => {
        void navigate({ to: '/clients' })
      }}
    />
  )
}

/**
 * Экран 38 — кандидаты-дубли (`/clients/duplicates`, фаза 10, `CLIENT-07/08`).
 *
 * **Статический сегмент `duplicates` ранжируется ВЫШЕ параметра `$clientId`**,
 * то есть адрес не перехватывается карточкой клиента. Свойство маршрутизатора,
 * а не наше, поэтому на него стоит узел: правило ранжирования правит
 * библиотека.
 *
 * **Состояния в адресе НЕТ, и это решение о природе экрана.** Очередь не
 * сужается фасетами и не пагинируется поиском: она ПУСТЕЕТ (`AUDIT-09`), и
 * запоминать в адресе нечего. Открытый диалог тоже не адресуется — он не
 * переживает перезагрузку по построению, и обещать ссылкой восстановление
 * увиденного значило бы обещать то, чего продукт не делает (довод `D-43`
 * дословно).
 *
 * **Права маршрут НЕ проверяет, и это отличает его от маршрутов импорта.** Там
 * право (`client:import`) открывает саму поверхность; здесь очередь читается
 * под `client:read` — тем же правом, что и список карточек, — а `client:merge`
 * решает состав ДЕЙСТВИЙ внутри строки (состояние 5). Гейт на маршруте
 * спрятал бы от менеджера экран, который он вправе видеть и на котором вправе
 * сказать «это разные».
 *
 * **Диалог Экрана 39 монтирует МАРШРУТ, а не строка очереди.** Тост исхода —
 * поверхность приложения (форма `dealsRoute` и `settingsPipelineRoute`), и оба
 * слоя владеют одним и тем же состоянием: какая пара сейчас рассматривается.
 */
const clientsDuplicatesRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/clients/duplicates',
  component: ClientsDuplicatesRoute,
})

function ClientsDuplicatesRoute() {
  const [pair, setPair] = useState<DuplicateCandidate | null>(null)

  return (
    <>
      <DuplicateList onMerge={setPair} onRejected={(reason) => toast(reason)} />
      {/*
        `key` включает обе стороны: открыть диалог по ДРУГОЙ паре обязано
        перезапросить сухой прогон, а не показать числа предыдущей. Форма — та
        же, что у панели ленты в карточке клиента.
      */}
      {pair === null ? null : (
        <MergeDialog
          key={`${pair.left.id}:${pair.right.id}`}
          candidate={pair}
          open
          onOpenChange={(next) => {
            if (!next) setPair(null)
          }}
          onMerged={(keptName) => {
            setPair(null)
            toast(MERGED_TOAST(keptName))
          }}
          onRejected={(reason) => {
            setPair(null)
            toast(reason)
          }}
        />
      )}
    </>
  )
}

/**
 * Раздел «Настройки». Сам по себе экраном не является — он решает, куда идти.
 *
 * Редирект, а не пустое состояние: у раздела есть содержимое (вкладки), и
 * показывать «Настроек пока нет» поверх работающего экрана «Команда» значило бы
 * сообщать неправду. `EMPTY_SETTINGS` перестал использоваться и остаётся в
 * `copy.ts` — строку удаляет тот план, который убедится, что она не нужна
 * никому.
 */
const settingsRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings',
  beforeLoad: () => {
    throw redirect({ to: '/settings/team' })
  },
})

/** Экран 7 — дерево подчинения, панель человека и временный доступ. */
const settingsTeamRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings/team',
  component: SettingsTeamRoute,
})

function SettingsTeamRoute() {
  const navigate = settingsTeamRoute.useNavigate()
  return (
    <TeamScreen
      onOpenClient={(clientId) => {
        void navigate({ to: '/clients/$clientId', params: { clientId } })
      }}
    />
  )
}

/**
 * Экран 6 — кастомные поля. Маршрут зарегистрирован планом `01-12`, содержимое
 * приехало планом `01-13`; правка — ровно одна строка `component`, как и было
 * обещано.
 *
 * Регистрация не могла ждать: ряд вкладок § Экрана 7 обязан вести на обе
 * вкладки, а типизированный `Link` `@tanstack/react-router` не принимает адрес,
 * которого нет в дереве маршрутов, — то есть без этой строки экран «Команда» не
 * прошёл бы `tsc`. Альтернатива «пусть ведёт в никуда» отдала бы вкладке
 * splat-маршрут, то есть Экран 8 «Такой записи нет»: вкладка, сообщающая, что
 * раздела не существует, хуже вкладки, честно говорящей, что он пуст.
 */
const settingsFieldsRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings/fields',
  component: () => (
    <SettingsLayout active="fields">
      <CustomFieldsAdmin />
    </SettingsLayout>
  ),
})

/**
 * Экран 15 — «Настройки → Почта» (фаза 3, CHAN-05). Строго read-only (A-09):
 * наблюдаемость ящика и шумовых правил, ноль акцентных заливок (A-05).
 * Состояния в адресе нет — на вкладке нечего выбирать и нечего листать.
 */
const settingsMailRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings/mail',
  component: () => (
    <SettingsLayout active="mail">
      <MailSettings />
    </SettingsLayout>
  ),
})

/**
 * Экран 26 — «Настройки → Мессенджеры» (фаза 7, CHAN-10). Пятая вкладка и
 * ТРЕТЬЯ строго read-only поверхность раздела: ни тумблера, ни кнопки
 * «Проверить связь», ни счётчика сообщений — это конфиг, а не пульт (тот же
 * довод A-09, по которому read-only сделаны «Почта» и «Агент»).
 *
 * Состояния в адресе нет: на вкладке нечего выбирать и нечего листать — каналов
 * фазы ровно два, и оба показаны всегда.
 */
const settingsMessengersRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings/messengers',
  component: () => (
    <SettingsLayout active="messengers">
      <MessengerSettings />
    </SettingsLayout>
  ),
})

/**
 * Экран 33 — «Настройки → Телефония» (фаза 9, CHAN-08). ШЕСТАЯ вкладка и
 * ЧЕТВЁРТАЯ строго read-only поверхность раздела: ни тумблера, ни кнопки
 * «Проверить связь», ни редактора текста уведомления — это конфиг, а не пульт
 * (тот же довод A-09, по которому read-only сделаны «Почта», «Агент» и
 * «Мессенджеры»).
 *
 * **Регистрация несущая ровно так же, как у «Мессенджеров»:** без маршрута
 * вкладку перехватил бы splat, и шестая вкладка вела бы на Экран 8 «Такой
 * записи нет» — то есть сообщала бы, что раздела не существует. Цена здесь даже
 * выше: этот адрес — единственный дом объявленной границы компетенции продукта
 * в правовом вопросе (P9-23), и без него утверждение осталось бы в документе.
 *
 * Состояния в адресе нет: на вкладке нечего выбирать и нечего листать — канал
 * ровно один и он показан всегда.
 */
const settingsTelephonyRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings/telephony',
  component: () => (
    <SettingsLayout active="telephony">
      <TelephonySettings />
    </SettingsLayout>
  ),
})

/**
 * Экран 36 — «Настройки → Воронка» (фаза 10, DEAL-02). СЕДЬМАЯ вкладка и
 * ПЕРВАЯ в разделе, которая пишет: шесть предыдущих read-only по доводу A-09,
 * а здесь требование менять состав сформулировано критерием роадмапа дословно
 * («администратор меняет состав и порядок стадий воронки без обращения к
 * разработчику, и изменение применяется сразу»).
 *
 * **Регистрация несущая ровно так же, как у «Мессенджеров» и «Телефонии»:**
 * без маршрута вкладку перехватил бы splat, и седьмая вкладка вела бы на
 * Экран 8 «Такой записи нет» — то есть сообщала бы, что раздела не
 * существует. Вдобавок типизированный `Link` `@tanstack/react-router` не
 * принимает адрес, которого нет в дереве маршрутов: без этой строки не прошёл
 * бы `tsc` у самого ряда вкладок.
 *
 * **Состояния в адресе нет, и это решение, а не пропуск.** На вкладке нечего
 * выбирать и нечего листать: список стадий короткий и показан целиком, а слой
 * «Новая стадия» и диалог «Убрать стадию» — эфемерные поверхности одного
 * решения. Адрес открытого диалога переживал бы перезагрузку и предлагал бы
 * убрать стадию, которой к тому моменту может не быть.
 *
 * **Тост поднимает ВЛАДЕЛЕЦ МАРШРУТА, а не экран** (форма `dealsRoute`): тост
 * — поверхность приложения, и экран, поднимающий его сам, стал бы вторым
 * местом, где решается, как продукт сообщает об исходе.
 */
const settingsPipelineRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings/pipeline',
  component: () => (
    <SettingsLayout active="pipeline">
      <PipelineSettings onRemoved={(message) => toast(message)} />
    </SettingsLayout>
  ),
})

/**
 * Экран 43 — «Настройки → Этапы задач» (фаза 12.2, TASK-05). ДЕВЯТАЯ вкладка,
 * в ряду — сразу после «Воронки» (B1, P12.2-21).
 *
 * Регистрация несущая ровно так же, как у «Воронки»: без маршрута вкладку
 * перехватил бы splat (Экран 8 «Такой записи нет»), а типизированный `Link`
 * ряда не прошёл бы `tsc`. Права на ЧТЕНИЕ у вкладки нет отдельного: её видит
 * каждый, кто видит настройки, а кнопки — только администратор (`task_stage:*`);
 * решает сервер (`client:read` на ручке, права команд — в шине).
 *
 * Состояния в адресе нет — довод «Воронки» дословно: слой и диалог —
 * эфемерные поверхности одного решения. Тост уборки поднимает ВЛАДЕЛЕЦ
 * МАРШРУТА, а не экран.
 */
const settingsTaskStagesRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings/task-stages',
  component: () => (
    <SettingsLayout active="task-stages">
      <TaskStageSettings onRemoved={(message) => toast(message)} />
    </SettingsLayout>
  ),
})

/**
 * Экран 41 — «Настройки → Здоровье» (фаза 11, OPS-06, CHAN-12). ВОСЬМАЯ
 * вкладка и ПЕРВАЯ в ряду, которая полагается не каждому вошедшему: числа
 * очередей, проходов и ошибок — факты о КОНТУРЕ, а не о карточках
 * спрашивающего (`D-18`, P11-02).
 *
 * **Прямой заход без права — редирект на `/settings/team` тем же приёмом,
 * что у голого `/settings`** (`beforeLoad` + `throw redirect`). Экрана «сюда
 * вам нельзя» НЕТ, и это решение: он сообщил бы о существовании поверхности,
 * которую `D-18` прячет, — ровно поэтому вкладки нет и в ряду. Второй механизм
 * редиректа в этом файле был бы вторым правилом, и два разошлись бы на третьем.
 *
 * Сессия к этому моменту уже прочитана охраной `appRoute` (`beforeLoad`
 * родителя исполняется раньше), и `ensureSession` отдаёт её без запроса.
 * Набор прав — подсказка, а не защита: решает сервер, который отвечает `403`
 * ДО обращения к базе (`api/health.py`).
 *
 * **Регистрация несущая**, как у «Мессенджеров», «Телефонии» и «Воронки»: без
 * маршрута вкладку перехватил бы splat, а типизированный `Link` ряда не
 * прошёл бы `tsc`. Состояния в адресе нет: на вкладке нечего выбирать.
 */
const settingsHealthRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings/health',
  beforeLoad: async () => {
    const me = await ensureSession()
    if (me?.capabilities.includes(HEALTH_CAPABILITY) !== true) {
      throw redirect({ to: '/settings/team' })
    }
  },
  component: SettingsHealthScreen,
})

/**
 * 403 на открытой вкладке (права сессии устарели) — тот же исход, что у прямого
 * захода без права (WR-41 ревью фазы 11): права перечитываются, чтобы ряд
 * перестал рисовать вкладку, и человек уходит на `/settings/team`. До правки
 * вкладка оставалась подсвеченной над пустой областью, без объяснения.
 */
function SettingsHealthScreen() {
  const navigate = settingsHealthRoute.useNavigate()
  return (
    <SettingsLayout active="health">
      <HealthSettings
        onForbidden={() => {
          void refreshSession()
          void navigate({ to: '/settings/team' })
        }}
      />
    </SettingsLayout>
  )
}

/**
 * Экран 17 — «Настройки → Агент» (фаза 5, P5-18). Четвёртая вкладка и вторая
 * строго read-only поверхность раздела: ни тумблера, ни кнопки. Режим агента
 * снимается фазой 6, и вкладка пультом не является (тот же довод A-09, по
 * которому read-only сделана «Почта»).
 *
 * Состояния в адресе нет: на вкладке нечего выбирать и нечего листать —
 * двадцать строк журнала это список, а не лента.
 */
const settingsAgentRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/settings/agent',
  component: SettingsAgentRoute,
})

function SettingsAgentRoute() {
  const navigate = settingsAgentRoute.useNavigate()
  return (
    <SettingsLayout active="agent">
      <AgentSettings
        onOpenRun={(clientId, eventId) => {
          // `?event=` только там, где запись есть. У исхода «предложений нет»
          // её не существует по построению, и параметр, поставленный «на всякий
          // случай», отправил бы карточку искать событие, которого нет.
          void navigate({
            to: '/clients/$clientId',
            params: { clientId },
            search: { event: eventId ?? undefined },
          })
        }}
      />
    </SettingsLayout>
  )
}

/**
 * Экран 40 — отчёты (`/reports/*`, фаза 10, REPORT-01/02/03).
 *
 * **Сам `/reports` экраном не является — он решает, куда идти**, форма
 * `settingsRoute` дословно. Редирект, а не пустое состояние: у раздела есть
 * содержимое, и «Отчётов пока нет» поверх работающей «Воронки» сообщало бы
 * неправду. Пункт навигации ведёт СЮДА, а не на конкретный срез: иначе
 * подсветка активного пункта гасла бы на двух вкладках из трёх — она
 * считается префиксом адреса.
 *
 * **Три подмаршрута, а не один с параметром.** Срез — это РЕСУРС со своим
 * составом полей, а не фильтр над экраном: у «Нагрузки» нет даже периода
 * (`D-10-16`), и общий адрес с параметром обещал бы, что все три принимают
 * одно и то же состояние.
 *
 * **Состояния в адресе нет, и это решение.** Границы периода сейчас живут в
 * состоянии среза: умолчание объявлено СЕРВЕРОМ, и экран печатает границы ИЗ
 * ОТВЕТА. Параметры `since`/`until` в адресе сделали бы срез пересылаемым
 * ссылкой — выгода настоящая, но она требует второго дома умолчания на
 * фронте, а он и есть то, от чего `10-13` уходил. Развилка названа здесь,
 * чтобы следующий читатель решал её осознанно.
 */
const reportsRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/reports',
  beforeLoad: () => {
    throw redirect({ to: '/reports/funnel' })
  },
})

const reportsFunnelRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/reports/funnel',
  component: () => (
    <ReportsLayout active="funnel">
      <FunnelSlice />
    </ReportsLayout>
  ),
})

const reportsActivityRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/reports/activity',
  component: () => (
    <ReportsLayout active="activity">
      <ActivitySlice />
    </ReportsLayout>
  ),
})

const reportsLoadRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/reports/load',
  component: () => (
    <ReportsLayout active="load">
      <LoadSlice />
    </ReportsLayout>
  ),
})

/**
 * Экран 8 на любой неизвестный адрес (D-18, правило 4).
 *
 * **Маршрут обязан существовать, иначе D-18 непроверяем.** Прямая ссылка на
 * невидимую запись даёт Экран 8 из `ClientCard` (404 от API), а ссылка на
 * несуществующий адрес — отсюда. Оба обязаны показывать одно и то же, и это
 * утверждение имеет смысл только если второй экран вообще есть.
 *
 * Маршрут — ребёнок защищённого layout, поэтому Экран 8 рисуется ВНУТРИ
 * оболочки: верхняя панель и навигация остаются рабочими (§ Экран 8). Гость,
 * открывший битую ссылку, попадает на экран входа — как и на любой другой адрес.
 *
 * `$` (splat) стоит последним и ранжируется ниже статических путей, поэтому
 * `/clients` и `/settings` он не перехватывает.
 */
const notFoundRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '$',
  component: NotFoundRoute,
})

function NotFoundRoute() {
  const navigate = notFoundRoute.useNavigate()
  return (
    <NotFoundScreen
      onBackToClients={() => {
        void navigate({ to: '/clients' })
      }}
    />
  )
}

const systemRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/system',
  component: SystemVersionScreen,
})

/**
 * Экран 12 — разбор входящих (`/triage`, фаза 3, CLIENT-11).
 *
 * Вкладка и выбранное письмо живут в адресе по форме `clientsRoute`: состояние
 * пересылается ссылкой и переживает перезагрузку. `validateSearch` отбрасывает
 * не-строки молча — адрес приходит извне, и сломанный хвост не имеет права
 * ронять экран (тот же довод, что у `q`/`responsible`).
 *
 * Доступен всем ролям тенанта (A-16): неопознанное письмо не принадлежит
 * ни одному клиенту, модель видимости по клиентам к нему неприменима.
 */
interface TriageSearch {
  readonly tab: TriageTab
  readonly item?: string
}

const triageRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/triage',
  validateSearch: (search: Record<string, unknown>): TriageSearch => ({
    tab: search.tab === 'noise' ? 'noise' : 'pending',
    item: typeof search.item === 'string' && search.item.trim() ? search.item : undefined,
  }),
  component: TriageRoute,
})

function TriageRoute() {
  const navigate = triageRoute.useNavigate()
  const search = triageRoute.useSearch()
  return (
    <TriageScreen
      tab={search.tab}
      item={search.item}
      onSelect={(mailMessageId) => {
        void navigate({ to: '/triage', search: { tab: search.tab, item: mailMessageId } })
      }}
      onResolved={() => {
        // Решение исполнено: строка ушла из очереди, выбор снимается из адреса.
        void navigate({ to: '/triage', search: { tab: search.tab } })
      }}
    />
  )
}

/**
 * Экран 18 — «Что происходит» (`/activity`, фаза 6, UI-01).
 *
 * Состояния в адресе нет намеренно, и потому у маршрута нет `validateSearch`.
 * Единственное, что на экране выбирается, — переключатель «Показать
 * разобранные», а он не является ссылкой: разобранное приходит ТОЙ ЖЕ лентой и
 * не является ни другим множеством, ни другим экраном. Параметр, заведённый «на
 * будущее», был бы объявлением состояния, которого никто не читает, — то есть
 * тихой заглушкой в адресном пространстве.
 *
 * Разбирать нечего — значит и падать не на чем: `/activity?что-угодно=мусор`
 * показывает ленту, и это проверено узлом, а не выведено.
 */
const activityRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/activity',
  component: ActivityRoute,
})

/**
 * Уход на первоисточник факта ИЗ ЛЕНТЫ, которая живёт не на карточке.
 *
 * Берётся `target.href`, а не `spanId`: адрес нужен тому, кто уводит человека
 * на карточку ИЗВНЕ, — ровно то разделение, которое `HistoryFeedPanel`
 * объясняет со своей стороны (внутри уже открытой карточки лента разрешает
 * `spanId` сама, никуда не переходя). Обе величины отдаёт `AgentFactRow`,
 * потому что потребителей два и им нужно разное.
 */
function ActivityRoute() {
  const navigate = activityRoute.useNavigate()
  return (
    <ActivityFeed
      onOpenFact={(target: AgentFactTarget) => {
        void navigate({ href: target.href })
      }}
    />
  )
}

/**
 * Задача, на которой открывается «На сегодня».
 *
 * Параметр существует ради одной строки продукта: «Что дальше» блока «Коротко»
 * ведёт на `/tasks` С ФОКУСОМ НА ЗАДАЧЕ (§ Экран 22). Без него кнопка привела бы
 * на список и замолчала бы, о какой именно задаче шла речь, — то есть увела бы
 * человека из карточки в никуда.
 */
export interface TasksSearch {
  readonly task?: string
}

/**
 * **Не строка — отбрасывается молча**, той же формой и по тому же доводу, что
 * `span`/`event` карточки: адрес приходит извне, его пересылают и правят
 * руками, а падение на разборе параметра дало бы белый экран вместо списка дел.
 * Проверка по существу («такая задача есть, она видна спрашивающему, её срок
 * сегодня») живёт на сервере, где она чего-то стоит.
 *
 * Функция объявлена отдельно, а не встроена в маршрут: разбор адреса
 * проверяется узлами напрямую, а не через отрисовку всего экрана.
 */
export function validateTasksSearch(search: Record<string, unknown>): TasksSearch {
  const value = search.task
  return { task: typeof value === 'string' && value.trim() ? value : undefined }
}

/**
 * Состояние доски В АДРЕСЕ: фасет «Ответственный» и ничего сверх.
 *
 * **`?deal=` здесь НЕ заводится намеренно** (`10-UI-SPEC § 2.13`): подробность
 * сделки — БЛОК на карточке клиента, и адрес раскрытого блока принадлежит
 * карточке (план `10-21`). Параметр, заведённый «на всякий случай», — это
 * обещание поверхности, которой нет.
 *
 * **Не строка — отбрасывается молча**, той же формой и по тому же доводу, что
 * `span`/`event` карточки и `task` списка дел: адрес приходит извне, его
 * пересылают и правят руками, а падение на разборе параметра дало бы белый
 * экран вместо доски. Проверка по существу («такой человек есть, он виден
 * спрашивающему») живёт на сервере, где она чего-то стоит.
 */
export interface DealsSearch {
  readonly responsible?: string
}

export function validateDealsSearch(search: Record<string, unknown>): DealsSearch {
  const value = search.responsible
  return { responsible: typeof value === 'string' && value.trim() ? value : undefined }
}

/**
 * Экран 34 — доска стадий (`/deals`, фаза 10, DEAL-01/04, UI-02).
 *
 * Маршруты `/reports/*` (Экран 40) заведены планом `10-25` НИЖЕ, вместе с
 * пунктом навигации «Отчёты»: пункт, заведённый раньше маршрута, — обещание
 * экрана, а маршрут без пункта — просто недостижимый экран.
 */
const dealsRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/deals',
  validateSearch: validateDealsSearch,
  component: DealsRoute,
})

function DealsRoute() {
  const navigate = dealsRoute.useNavigate()
  const search = dealsRoute.useSearch()
  return (
    <StageBoard
      responsible={search.responsible}
      onResponsibleChange={(responsible) => {
        // Фильтр живёт в адресе: суженная доска пересылается ссылкой и
        // переживает перезагрузку — форма `ClientsRoute` дословно.
        void navigate({ to: '/deals', search: { responsible } })
      }}
      /*
        Тост отказа поднимает ВЛАДЕЛЕЦ МАРШРУТА, а не экран: тост —
        поверхность приложения, и экран, поднимающий его сам, стал бы вторым
        местом, где решается, как продукт сообщает об отказе. Причина —
        СЛОВАМИ СЕРВЕРА, «Повторить» ведёт в ту же попытку (форма `TasksRoute`).
      */
      onRejected={(reason, retry) => {
        toast(reason, retry ? { action: { label: CTA_RETRY, onClick: retry } } : undefined)
      }}
    />
  )
}

/** Экран 21 — «На сегодня» (`/tasks`, фаза 6, TASK-01…03). */
const tasksRoute = createRoute({
  getParentRoute: () => appRoute,
  path: '/tasks',
  validateSearch: validateTasksSearch,
  component: TasksRoute,
})

function TasksRoute() {
  const navigate = tasksRoute.useNavigate()
  const search = tasksRoute.useSearch()
  return (
    <TodayScreen
      focusTask={search.task}
      onOpenFact={(target: AgentFactTarget) => {
        void navigate({ href: target.href })
      }}
      /*
        Тост отказа поднимает ВЛАДЕЛЕЦ МАРШРУТА, а не экран: тост — поверхность
        приложения, и экран, поднимающий его сам, стал бы вторым местом, где
        решается, как продукт сообщает об отказе. Причина показывается СЛОВАМИ
        СЕРВЕРА, «Повторить» ведёт в ту же попытку — форма `TriageDetail`.
      */
      onRejected={(reason, retry) => {
        toast(reason, { action: { label: CTA_RETRY, onClick: retry } })
      }}
    />
  )
}

export const routeTree = rootRoute.addChildren([
  loginRoute,
  appRoute.addChildren([
    indexRoute,
    activityRoute,
    tasksRoute,
    clientsRoute,
    // Статический сегмент объявлен ПЕРЕД параметром пути: порядок в массиве
    // роли не играет (ранжирование делает библиотека), но читается он как
    // «сначала точный адрес, потом карточка по идентификатору».
    clientsImportRoute,
    clientsImportPreviewRoute,
    clientsDuplicatesRoute,
    clientCardRoute,
    dealsRoute,
    reportsRoute,
    reportsFunnelRoute,
    reportsActivityRoute,
    reportsLoadRoute,
    triageRoute,
    settingsRoute,
    settingsTeamRoute,
    settingsFieldsRoute,
    settingsMailRoute,
    settingsAgentRoute,
    settingsMessengersRoute,
    settingsTelephonyRoute,
    settingsPipelineRoute,
    settingsTaskStagesRoute,
    settingsHealthRoute,
    systemRoute,
    // Splat объявлен последним: он ранжируется ниже статических путей, и порядок
    // в массиве роли не играет — но читается он как «всё остальное».
    notFoundRoute,
  ]),
])

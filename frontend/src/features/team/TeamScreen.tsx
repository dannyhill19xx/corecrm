/**
 * Экран 7 целиком: дерево слева, панель выбранного человека справа.
 *
 * Экран-контейнер, а не компонент разметки: он владеет загрузкой, выбором и
 * сохранением, а `TeamTree` и `PersonPanel` остаются чистыми — это же и делает
 * их проверяемыми без сети.
 *
 * **Экран не навигирует сам.** Открытие карточки клиента из сводки выдач
 * передаётся колбэком: правило заведено планом `01-06` («Экран-компонент не
 * навигирует сам: маршрут передаёт колбэк») и держит компоненты пригодными к
 * рендеру в тесте.
 *
 * **Отказ 403 не показывается как ошибка загрузки.** У руководителя есть
 * `user:read`, у менеджера нет; если экран всё-таки открыт без права, честный
 * ответ — «нет прав», а не «не удалось загрузить» с кнопкой «Повторить»,
 * которая ничего не починит.
 */

import { useCallback, useEffect, useState } from 'react'

import { EmptyState } from '@/components/EmptyState'
import { ErrorState } from '@/components/ErrorState'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { ActiveGrants } from '@/features/team/ActiveGrants'
import { PersonPanel } from '@/features/team/PersonPanel'
import { TeamTree } from '@/features/team/TeamTree'
import { TemporaryAccessDialog } from '@/features/team/TemporaryAccessDialog'
import {
  type ActiveGrant,
  type ManagerChangeImpact,
  type TeamMember,
  TeamRequestError,
  fetchActiveGrants,
  fetchManagerImpact,
  fetchTeam,
  revokeAccess,
  setManager,
} from '@/features/team/api'
import { SettingsLayout } from '@/features/settings/SettingsLayout'
import { CTA_GRANT_ACCESS, GRANT_TITLE, type EmptyCopy } from '@/lib/copy'

/**
 * Отказ по правам — не ошибка загрузки.
 *
 * «Не удалось загрузить» с кнопкой «Повторить» здесь был бы неправдой дважды:
 * загрузка удалась, а повтор ничего не изменит. Текст не называет недостающее
 * право — имя capability описывает модель прав контура (то же решение, что на
 * стороне сервера).
 */
export const FORBIDDEN_COPY: EmptyCopy = {
  title: 'Недостаточно прав',
  body: 'Этот раздел открывает администратор контура.',
}

const FORBIDDEN = 403

export interface TeamScreenProps {
  /** Открыть карточку записи из сводки выдач. Экран сам не навигирует. */
  readonly onOpenClient?: (clientId: string) => void
}

export function TeamScreen({ onOpenClient }: TeamScreenProps = {}) {
  const [members, setMembers] = useState<readonly TeamMember[] | null>(null)
  const [grants, setGrants] = useState<readonly ActiveGrant[]>([])
  const [failed, setFailed] = useState<'load' | 'forbidden' | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [impact, setImpact] = useState<ManagerChangeImpact | null>(null)
  const [saving, setSaving] = useState(false)
  const [granting, setGranting] = useState(false)

  const loadGrants = useCallback(async () => {
    try {
      setGrants(await fetchActiveGrants())
    } catch {
      // Сводка закрыта правом `access_grant:create`, которого у части
      // пользователей нет. Отсутствие сводки — не ошибка экрана: пустой список
      // и «нет права» здесь дают один и тот же вид, и это правильно.
      setGrants([])
    }
  }, [])

  const load = useCallback(async () => {
    setFailed(null)
    try {
      const people = await fetchTeam()
      setMembers(people)
      setSelectedId((current) =>
        current && people.some((person) => person.user_id === current)
          ? current
          : (people[0]?.user_id ?? null),
      )
    } catch (error) {
      setMembers(null)
      setFailed(error instanceof TeamRequestError && error.status === FORBIDDEN
        ? 'forbidden'
        : 'load')
    }
  }, [])

  useEffect(() => {
    void load()
    void loadGrants()
  }, [load, loadGrants])

  const selected = members?.find((person) => person.user_id === selectedId) ?? null

  const previewManager = useCallback(
    async (managerId: string | null) => {
      if (!selected) return
      // Предупреждение считает сервер: только он знает границы видимости, и
      // считать их в браузере означало бы считать их дважды.
      try {
        setImpact(await fetchManagerImpact(selected.user_id, managerId))
      } catch {
        // Молча: непоказанное предупреждение хуже, чем ложная ошибка на экране,
        // ровно настолько же — поэтому сохранение всё равно спросит сервер.
        setImpact(null)
      }
    },
    [selected],
  )

  const saveManager = useCallback(
    async (managerId: string | null) => {
      if (!selected) return
      setSaving(true)
      try {
        await setManager(selected.user_id, managerId)
        setImpact(null)
        await load()
      } finally {
        setSaving(false)
      }
    },
    [load, selected],
  )

  if (failed === 'forbidden') {
    return (
      <SettingsLayout active="team">
        <EmptyState copy={FORBIDDEN_COPY} />
      </SettingsLayout>
    )
  }

  if (failed === 'load') {
    return (
      <SettingsLayout active="team">
        <ErrorState onRetry={() => void load()} />
      </SettingsLayout>
    )
  }

  return (
    <SettingsLayout active="team">
      <div className="flex min-w-0 items-start gap-xl">
        {members === null ? (
          <div className="flex min-w-0 flex-1 flex-col gap-sm" data-slot="team-skeleton">
            {[0, 1, 2, 3].map((row) => (
              <Skeleton key={row} className="h-[60px] w-full" />
            ))}
          </div>
        ) : (
          <TeamTree
            className="min-w-0 flex-1"
            members={members}
            selectedId={selectedId}
            onSelect={setSelectedId}
          />
        )}

        {selected && members ? (
          <PersonPanel
            person={selected}
            people={members}
            impact={impact}
            saving={saving}
            onManagerPreview={(managerId) => void previewManager(managerId)}
            onManagerSave={(managerId) => void saveManager(managerId)}
          />
        ) : null}
      </div>

      {/* Временный доступ — сводный вид (§ Экран 7). Выдача с карточки клиента
          и отсюда открывает один и тот же диалог. */}
      <section data-slot="temporary-access" className="flex flex-col gap-md">
        <div className="flex items-center justify-between gap-md border-t border-border pt-lg">
          <h2 className="text-heading font-semibold text-foreground">{GRANT_TITLE}</h2>
          {/* Единственная акцентная кнопка экрана (§ Accent reserved for, п. 1):
              в дереве и в панели акцента нет вовсе. */}
          <Button type="button" variant="accent" onClick={() => setGranting(true)}>
            {CTA_GRANT_ACCESS}
          </Button>
        </div>

        <ActiveGrants
          grants={grants}
          onOpenSubject={onOpenClient}
          onRevoke={(grant) => {
            void revokeAccess(grant.grant_id, grant.subject_id).finally(() => void loadGrants())
          }}
        />
      </section>

      <TemporaryAccessDialog
        open={granting}
        onOpenChange={setGranting}
        subject={null}
        people={members ?? []}
        onGranted={() => void loadGrants()}
      />
    </SettingsLayout>
  )
}

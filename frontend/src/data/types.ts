/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean | object | null | undefined
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
  /** 该模块挂接的 S19 实测确认工作流面板类型。 */
  workflow?: 'signal' | 'commcheck' | 'dismantle' | null
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
  entry?: EntryRow | null
  data?: Record<string, unknown> | null
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}

/** S19 工作流案例快照（字段宽松，后端按台账返回）。 */
export type CaseSnapshot = Record<string, any>

export type WorkflowResponse = {
  ok: boolean
  message?: string
  found?: boolean
  created?: boolean
  eligible?: boolean
  case?: CaseSnapshot | null
  entry?: EntryRow
  receipt?: Record<string, any>
  credential?: Record<string, any>
  conditions?: Record<string, any>
  items?: CaseSnapshot[]
  total?: number
}

/**
 * 灾民安置·在住家庭离场流转 API。
 * 对应后端 /api/evacuation/*，业务冲突以 200 + ok:false 返回，由页面提示。
 */
import { request } from './client'

export type EvacResponse<T = unknown> = {
  ok: boolean
  message: string
  data: T
}

export type EvacFamily = {
  id: number
  family_no: string
  family_name: string
  affiliate_id: number
  member_count: number
  status: string
  registered_at: string
  register_operator: string
  waitlist_rank: number | null
  remark: string
  在场人数: number
  已离场人数: number
  在场床位: string[]
  active_order_id: number | null
  active_order_no: string | null
}

export type EvacMember = {
  id: number
  family_id: number
  name: string
  identity_no: string
  bed_no: string | null
  status: string
  admitted_at: string | null
  left_at: string | null
  readmit_from_member_id: number | null
  remark: string
}

export type EvacOrder = {
  id: number
  order_no: string
  family_id: number
  affiliate_id: number
  family_no: string
  family_name: string
  status: string
  version: number
  operator: string
  shift_operator: string
  created_at: string
  updated_at: string
  registered_member_ids: number[]
  processed_member_ids: number[]
  released_beds: string[]
  released_count: number
  pending_member_ids: number[]
  remark: string
}

export type EvacBed = {
  id: number
  bed_no: string
  affiliate_id: number
  status: string
  member_id: number | null
  family_id: number | null
  released_at: string | null
  remark: string
}

export type BedEvent = {
  id: number
  seq: number
  bed_no: string | null
  affiliate_id: number
  event_type: string
  member_id: number | null
  family_id: number | null
  order_no: string | null
  operator: string
  occurred_at: string
  remark: string
}

export type EvacTransfer = {
  id: number
  affiliate_id: number
  target_shelter_id: number
  target_shelter_name: string
  headcount: number
  available_beds_at_request: number
  operator: string
  requested_at: string
  accept_result: string | null
  accepted_at: string | null
  accept_operator: string | null
  status: string
  remark: string
}

export type EvacReadmission = Record<string, unknown>

async function getJson<T>(path: string): Promise<EvacResponse<T>> {
  const response = await request(path)
  if (!response.ok) throw new Error('离场流转接口请求失败')
  return (await response.json()) as EvacResponse<T>
}

async function postJson<T>(path: string, body: Record<string, unknown>): Promise<EvacResponse<T>> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  if (!response.ok) throw new Error('离场流转接口请求失败')
  return (await response.json()) as EvacResponse<T>
}

// ---- 查询 ----
export const listFamilies = (affiliateId = 1) =>
  getJson<EvacFamily[]>(`/api/evacuation/families?affiliate_id=${affiliateId}`)

export const getFamilyDetail = (familyId: number) =>
  getJson<{ family: EvacFamily; members: EvacMember[]; active_order: EvacOrder | null; orders: EvacOrder[] }>(
    `/api/evacuation/families/${familyId}`,
  )

export const listOrders = (status?: string) =>
  getJson<EvacOrder[]>(`/api/evacuation/orders${status ? `?status=${encodeURIComponent(status)}` : ''}`)

export const getOrderDetail = (orderId: number) =>
  getJson<{ order: EvacOrder; confirmations: BedEvent[] }>(`/api/evacuation/orders/${orderId}`)

export const getBedBoard = (affiliateId = 1) =>
  getJson<{ total: number; free: number; occupied: number; free_beds: string[]; beds: EvacBed[] }>(
    `/api/evacuation/beds?affiliate_id=${affiliateId}`,
  )

export const getWaitlist = (affiliateId = 1) =>
  getJson<EvacFamily[]>(`/api/evacuation/waitlist?affiliate_id=${affiliateId}`)

export const getBedEvents = () => getJson<BedEvent[]>('/api/evacuation/bed-events')

export const getReleasedCount = (orderNo?: string) =>
  getJson<{ released_bed_count: number; order_no: string | null }>(
    `/api/evacuation/released-count${orderNo ? `?order_no=${encodeURIComponent(orderNo)}` : ''}`,
  )

export const listReadmissions = () =>
  getJson<EvacReadmission[]>('/api/evacuation/readmissions')

export const listTransfers = () =>
  getJson<EvacTransfer[]>('/api/evacuation/transfers')

// ---- 流转动作 ----
export const registerEvacuation = (familyId: number, operator: string, registeredAt: string) =>
  postJson(`/api/evacuation/families/${familyId}/register`, {
    operator,
    registered_at: registeredAt,
  })

export const confirmExit = (payload: {
  family_id: number
  member_id: number
  operator: string
  occurred_at: string
  expected_version?: number | null
  remark?: string
}) => postJson('/api/evacuation/exit-confirm', payload)

export const handoffOrder = (orderId: number, nextOperator: string, occurredAt: string) =>
  postJson(`/api/evacuation/orders/${orderId}/handoff`, {
    next_operator: nextOperator,
    occurred_at: occurredAt,
  })

export const admitWaitlist = (familyId: number, operator: string, occurredAt: string) =>
  postJson(`/api/evacuation/waitlist/${familyId}/admit`, { operator, occurred_at: occurredAt })

export const readmitMember = (payload: {
  original_member_id: number
  operator: string
  occurred_at: string
  reason: string
}) => postJson('/api/evacuation/readmit', payload)

export const requestTransfer = (payload: {
  affiliateId: number
  target_shelter_id: number
  operator: string
  occurred_at: string
  headcount: number
}) =>
  postJson(`/api/evacuation/sites/${payload.affiliateId}/transfer-request`, {
    target_shelter_id: payload.target_shelter_id,
    operator: payload.operator,
    occurred_at: payload.occurred_at,
    headcount: payload.headcount,
  })

export const acceptTransfer = (transferId: number, acceptOperator: string, occurredAt: string) =>
  postJson(`/api/evacuation/transfers/${transferId}/accept`, {
    accept_operator: acceptOperator,
    occurred_at: occurredAt,
  })

export const closeSite = (payload: {
  affiliateId: number
  operator: string
  occurred_at: string
  transfer_id?: number | null
}) =>
  postJson(`/api/evacuation/sites/${payload.affiliateId}/close`, {
    operator: payload.operator,
    occurred_at: payload.occurred_at,
    transfer_id: payload.transfer_id ?? null,
  })

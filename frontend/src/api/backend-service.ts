import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}?${query}`)
  if (!response.ok) throw new Error('业务数据读取失败')
  return await response.json()
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
  extra: Record<string, string | number[]> = {},
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action, ...extra }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}

// ---------------------------------------------------------------- 海况交接包

export type HandoverSummary = {
  ok: boolean
  message?: string
  voyage: {
    id: number
    航次编号: string
    调查海域: string
    起止日期: string
    status: string
    海况交接依据?: Record<string, unknown> | null
  }
  current_verdict: string
  need_refetch: boolean
  severe_periods: HandoverEvidence[]
  candidates: HandoverCandidate[]
  packages: HandoverPackage[]
  requests: HandoverRequest[]
  confirmations: HandoverConfirmation[]
}

export type HandoverCandidate = {
  obs_id: number
  观测站点: string
  所属海域: string
  观测时间: string
  风速读数: string
  风向数据: string
  status: string
  same_area: boolean
  in_window: boolean
  missing: string[]
  severe: boolean
  eligible: boolean
}

export type HandoverEvidence = {
  obs_id: number
  观测站点: string
  观测时间: string
  风速读数: string
  风向数据: string
  status: string
  severe: boolean
}

export type HandoverPending = {
  obs_id: number
  观测站点: string
  观测时间: string
  missing: string[]
  status: string
}

export type HandoverPackage = {
  package_id: string
  version: number
  verdict: string
  reason: string
  window: string
  created_at: string
  stale: boolean
  stale_reason: string
  file_checksum: string
  evidence_ids: number[]
  pending_periods: HandoverPending[]
  severe_periods: HandoverEvidence[]
  request_ids: number[]
}

export type HandoverRequest = {
  id: number
  selected_ids: number[]
  auto: boolean
  ok: boolean
  package_id: string | null
  message: string
  created_at: string
}

export type HandoverConfirmation = {
  package_id: string
  version: number
  evidence_ids: number[]
  file_checksum: string
  actual_source: string
  confirmed_at: string
}

export type HandoverExportResult = {
  ok: boolean
  message: string
  request: HandoverRequest
  package: HandoverPackage | null
}

export async function loadHandover(voyageId: number): Promise<HandoverSummary> {
  const response = await request(`/api/research_voyage/${voyageId}/handover`)
  if (!response.ok) throw new Error('海况交接信息读取失败')
  return await response.json()
}

export async function exportHandover(
  voyageId: number,
  selectedIds: number[] | null,
): Promise<HandoverExportResult> {
  const response = await request(
    `/api/research_voyage/${voyageId}/handover/export`,
    {
      method: 'POST',
      body: JSON.stringify({ action: '导出海况交接包', selected_ids: selectedIds }),
    },
  )
  return await response.json()
}

export async function retryHandover(
  voyageId: number,
  requestId: number,
): Promise<HandoverExportResult> {
  const response = await request(
    `/api/research_voyage/${voyageId}/handover/requests/${requestId}/retry`,
    { method: 'POST', body: JSON.stringify({ action: '重试交接请求' }) },
  )
  return await response.json()
}

export async function verifyHandover(
  voyageId: number,
  packageId: string,
): Promise<Record<string, unknown>> {
  const response = await request(
    `/api/research_voyage/${voyageId}/handover/packages/${packageId}`,
  )
  if (!response.ok) throw new Error('交接包复核失败')
  return await response.json()
}

export async function downloadHandover(voyageId: number, packageId: string): Promise<void> {
  const response = await request(
    `/api/research_voyage/${voyageId}/handover/packages/${packageId}/download`,
  )
  if (!response.ok) throw new Error('海况交接包下载失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${packageId}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

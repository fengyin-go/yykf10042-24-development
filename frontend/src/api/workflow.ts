/** S19 信号实测确认工作流的语义化接口封装。 */
import { request } from './client'
import type { WorkflowResponse } from '@/data/types'

async function call(path: string, body?: unknown, method = 'POST'): Promise<WorkflowResponse> {
  const response = await request(path, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  return (await response.json()) as WorkflowResponse
}

export function listCases(): Promise<WorkflowResponse> {
  return call('/api/workflow/cases', undefined, 'GET')
}

export function getCase(handlingNo: string): Promise<WorkflowResponse> {
  return call(`/api/workflow/cases/${encodeURIComponent(handlingNo)}`, undefined, 'GET')
}

export function recheckCase(handlingNo: string, actor = '记录员'): Promise<WorkflowResponse> {
  return call(`/api/workflow/cases/${encodeURIComponent(handlingNo)}/recheck`, { actor })
}

export function receiveConfirmation(
  handlingNo: string,
  payload: Record<string, string | boolean | undefined>,
): Promise<WorkflowResponse> {
  return call(`/api/workflow/cases/${encodeURIComponent(handlingNo)}/receive`, payload)
}

export function issueCredential(handlingNo: string): Promise<WorkflowResponse> {
  return call(`/api/workflow/cases/${encodeURIComponent(handlingNo)}/credential`, {})
}

export function createCaseDismantle(handlingNo: string): Promise<WorkflowResponse> {
  return call(`/api/workflow/cases/${encodeURIComponent(handlingNo)}/dismantle`, {})
}

export function redeemCommCredential(
  commId: number,
  credentialNo: string,
): Promise<WorkflowResponse> {
  return call(`/api/workflow/commcheck/${commId}/redeem`, { credential_no: credentialNo })
}

export function arrangeCommRetest(commId: number, reason: string): Promise<WorkflowResponse> {
  return call(`/api/workflow/commcheck/${commId}/retest`, { reason })
}

export function resetScenario(): Promise<WorkflowResponse> {
  return call('/api/workflow/reset', {})
}

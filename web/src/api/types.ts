/** Short names for the API's response types (generated in schema.d.ts - do not edit that). */
import type { components } from './schema'

type Schemas = components['schemas']

export type Me = Schemas['Me']
export type DevUser = Schemas['DevUser']
export type AuthConfig = Schemas['AuthConfig']
export type Lookups = Schemas['Lookups']
export type Choice = Schemas['Choice']

export type ApprovalItem = Schemas['ApprovalItem']
export type ApprovalDetail = Schemas['ApprovalDetail']
export type Decision = Schemas['DecisionBody']['decision']
export type ChecklistView = Schemas['ChecklistView']

export type CaseListItem = Schemas['CaseListItem']
export type CasePage = Schemas['Page_CaseListItem_']
export type CaseDetail = Schemas['CaseDetail']
export type PlanView = Schemas['PlanView']
export type StepView = Schemas['StepView']
export type HoldView = Schemas['HoldView']
export type DocumentRef = Schemas['DocumentRef']
export type EventView = Schemas['EventView']
export type LifecycleProgress = Schemas['LifecycleProgress']

export type AgentRun = Schemas['AgentRun']
export type AgentRunDetail = Schemas['AgentRunDetail']
export type AgentDefinition = Schemas['AgentDefinitionView']

export type AttentionItem = Schemas['AttentionItem']

export type AgentStats = Schemas['AgentStats']
export type AgentRunStats = Schemas['AgentRunStats']
export type ApprovalStats = Schemas['ApprovalStats']
export type DayCount = Schemas['DayCount']
export type Tokens = Schemas['Tokens']

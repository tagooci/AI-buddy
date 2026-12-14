/** Public display contracts from contracts/openapi.yaml. Internal source fields stay on the server. */
export interface Source {
  title: string;
  section: string;
  url: string;
}

export type LeaveState = 'draft' | 'sending' | 'succeeded' | 'cancelled' | 'deleted' | 'collecting';

export interface LeaveDraft {
  id: string;
  summary: string;
  starts_at: string;
  ends_at: string;
  state: 'draft' | 'cancelled' | 'collecting';
}

export interface DraftPage { drafts: LeaveDraft[]; draft_count: number }

interface MessageBase {
  id: string;
  content: string;
  sources: Source[];
  created_at: string;
  reply_to_id?: string;
  processing_started_at?: string;
  processing_seconds?: number;
  partial?: boolean;
  error_code?: string;
  task_results?: { question: string; state: "complete" | "needs_input" | "unavailable" | "insufficient"; content: string; error_code: string | null; retryable: boolean }[];
  confirmation?: { state: LeaveState; summary?: string };
  drafts?: LeaveDraft[];
  draft_count?: number;
}

export type Message = MessageBase & (
  | { role: 'user'; status: 'processing' | 'stopping' | 'paused' | 'completed' | 'failed' }
  | { role: 'assistant'; status: 'answered' | 'needs_clarification' | 'insufficient_context' }
);

export interface HistoryPage {
  messages: Message[];
  next_before: string | null;
  has_more: boolean;
}

export interface MessagePair {
  user_message: Message & { role: 'user' };
  assistant_message?: Message & { role: 'assistant' };
}

export type PendingRequest = { client_request_id: string } & (
  | { kind: 'send'; text: string }
  | { kind: 'retry'; message_id: string }
  | { kind: 'leave'; message_id: string; decision: 'confirm' | 'cancel' }
);

export interface ChatError {
  error: { code: string; message: string; retryable: boolean };
  request_id: string | null;
  user_message_id: string | null;
}

export interface ChatView {
  messages: Message[];
  phase: 'ready' | 'loading' | 'processing';
  hasMore: boolean;
  error?: ChatError;
  canResume: boolean;
  pendingText?: string;
  sentText?: string;
  deletingDraft?: string;
  renamingDraft?: string;
}

export interface AdaptationTask {
  id: string;
  title: string;
  description: string;
  stage: number;
  stage_label: string;
  completed: boolean;
  completed_at: string | null;
}

export interface AdaptationChecklist {
  started_on: string;
  audience: 'intern' | 'mentor';
  current_stage: number;
  current_stage_label: string;
  progress: { completed: number; total: number; percent: number };
  items: AdaptationTask[];
  history: AdaptationTask[];
}

export interface DraftValues { summary: string; kind_id: string; starts_at: string; ends_at: string }
export interface DraftEditorData { values: DraftValues; options: { id: string; label: string }[] }

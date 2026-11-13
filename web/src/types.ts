/** Public display contracts from prortotype1.md. Internal source fields stay on the server. */
export interface Source {
  title: string;
  section: string;
  url: string;
}

interface MessageBase {
  id: string;
  content: string;
  sources: Source[];
  created_at: string;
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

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
  | { role: 'user'; status: 'processing' | 'completed' | 'failed' }
  | { role: 'assistant'; status: 'answered' | 'needs_clarification' | 'insufficient_context' }
);

export interface HistoryPage {
  messages: Message[];
  next_before: string | null;
  has_more: boolean;
}

export interface ChatError {
  error: { code: string; message: string; retryable: boolean };
  request_id: string | null;
  user_message_id: string | null;
}

/** Pure UI state: no request handling, persistence, or agent simulation. */
export interface ChatView {
  messages: Message[];
  phase: 'ready' | 'loading' | 'processing';
  hasMore: boolean;
  error?: ChatError;
}

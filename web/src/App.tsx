import { Chat } from './components/Chat';
import { Sidebar } from './components/Sidebar';
import type { ChatView } from './types';

// Connect Flask data here later. No fake answers or history are stored in the UI.
const initialView: ChatView = { messages: [], phase: 'ready', hasMore: false };

export function App() {
  return <div className="app-shell"><Sidebar /><Chat view={initialView} /></div>;
}

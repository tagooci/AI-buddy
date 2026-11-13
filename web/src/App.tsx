import { useEffect, useState, useSyncExternalStore } from 'react';
import { chatApi } from './api';
import { ChatStore } from './chat-store';
import { Chat } from './components/Chat';
import { Sidebar } from './components/Sidebar';

export function App() {
  const [store] = useState(() => {
    let storage: Storage | undefined;
    try { storage = window.localStorage; } catch { /* Storage is optional. */ }
    return new ChatStore(chatApi, storage);
  });
  const view = useSyncExternalStore(store.subscribe, store.getSnapshot);

  useEffect(() => {
    store.start();
    const reconnect = () => { void store.refresh(); };
    window.addEventListener('online', reconnect);
    return () => {
      store.stop();
      window.removeEventListener('online', reconnect);
    };
  }, [store]);

  return <div className="app-shell"><Sidebar onHelp={text => { void store.send(text); }} /><Chat view={view} onSend={store.send}
    onEditDraft={store.editDraft} onDeleteDraft={store.deleteDraft} onLeaveDecision={store.decideLeave} onControl={store.control} onRetry={store.retry} onRefresh={store.refresh} onLoadMore={store.loadMore} onResume={store.resume} /></div>;
}

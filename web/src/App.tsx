import { useEffect, useState, useSyncExternalStore } from 'react';
import { chatApi } from './api';
import { ChatStore } from './chat-store';
import { Chat } from './components/Chat';
import { Sidebar, type Track } from './components/Sidebar';

export function App() {
  const [mobileTab, setMobileTab] = useState<Track | 'agent'>('agent');
  const [track, setTrack] = useState<Track>('adaptation');
  const selectTab = (tab: Track | 'agent') => {
    setMobileTab(tab);
    if (tab !== 'agent') setTrack(tab);
  };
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

  return <div className="app-shell" data-mobile-tab={mobileTab}>
    <header className="mobile-header">
      <a className="brand" href="/" aria-label="Avito AI Buddy — главная">
        <img className="brand-avito" src="/avito.svg" alt="Avito" width="125" height="32" />
        <img className="brand-wordmark" src="/ai-buddy.svg" alt="AI Buddy" width="150" height="45" />
      </a>
      <nav className="mobile-tabs" aria-label="Разделы">
        {([['adaptation', 'Адаптация'], ['backend', 'Backend'], ['agent', 'Агент']] as const).map(([tab, label]) =>
          <button key={tab} className={`section-tab${mobileTab === tab ? ' selected' : ''}`}
            aria-pressed={mobileTab === tab} onClick={() => selectTab(tab)}>{label}</button>)}
      </nav>
    </header>
    <Sidebar track={track} onSelect={setTrack} /><Chat view={view} onSend={store.send}
    onEditDraft={store.editDraft} onDeleteDraft={store.deleteDraft} onLeaveDecision={store.decideLeave} onControl={store.control} onRetry={store.retry} onRefresh={store.refresh} onLoadMore={store.loadMore} onResume={store.resume} /></div>;
}

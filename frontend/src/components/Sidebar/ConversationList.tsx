import { Trash2 } from 'lucide-react';
import { useNavigate } from 'react-router';
import { toast } from 'sonner';
import { useAppStore } from '../../lib/store';
import { cn } from '../../lib/utils';
import type { Conversation } from '../../types';

interface Props {
  searchQuery: string;
}

export type ConversationGroup = { label: string; items: Conversation[] };

/** Sidebar sections by last activity, newest first: Today, Yesterday, … */
export function groupConversations(conversations: Conversation[], now: number = Date.now()): ConversationGroup[] {
  const startOfToday = new Date(now);
  startOfToday.setHours(0, 0, 0, 0);
  const today = startOfToday.getTime();
  const day = 24 * 60 * 60 * 1000;
  const buckets: ConversationGroup[] = [
    { label: 'Today', items: [] },
    { label: 'Yesterday', items: [] },
    { label: 'Previous 7 Days', items: [] },
    { label: 'Previous 30 Days', items: [] },
    { label: 'Older', items: [] },
  ];
  for (const conv of conversations) {
    const t = conv.updatedAt;
    const index = t >= today ? 0 : t >= today - day ? 1 : t >= today - 7 * day ? 2 : t >= today - 30 * day ? 3 : 4;
    buckets[index].items.push(conv);
  }
  return buckets.filter((b) => b.items.length > 0);
}

export function ConversationList({ searchQuery }: Props) {
  const navigate = useNavigate();
  const conversations = useAppStore((s) => s.conversations);
  const activeId = useAppStore((s) => s.activeId);
  const streamingConversationId = useAppStore((s) =>
    s.streamState.isStreaming ? s.streamState.conversationId : null,
  );
  const selectConversation = useAppStore((s) => s.selectConversation);
  const deleteConversation = useAppStore((s) => s.deleteConversation);
  const restoreConversation = useAppStore((s) => s.restoreConversation);

  const query = searchQuery.trim().toLowerCase();
  const filtered = query
    ? conversations.filter((c) => c.title.toLowerCase().includes(query))
    : conversations;

  if (filtered.length === 0) {
    return (
      <p className="px-3 py-6 text-center text-callout text-fg-3">
        {query ? 'No chats match your search.' : 'Your chats will appear here.'}
      </p>
    );
  }

  // Deleting is instant and undoable from the toast, so it needs no alert.
  const handleDelete = (conv: Conversation) => {
    const wasActive = conv.id === activeId;
    deleteConversation(conv.id);
    toast('Chat deleted', {
      description: conv.title,
      action: {
        label: 'Undo',
        onClick: () => restoreConversation(conv, wasActive),
      },
    });
  };

  return (
    <div className="flex flex-col gap-3 py-1">
      {groupConversations(filtered).map((group) => (
        <section key={group.label} aria-label={group.label}>
          <h3 className="px-2.5 pb-1 text-footnote font-medium text-fg-3">{group.label}</h3>
          <ul className="flex flex-col gap-px">
            {group.items.map((conv) => {
              const isActive = conv.id === activeId;
              const isStreaming = conv.id === streamingConversationId;
              return (
                <li
                  key={conv.id}
                  className={cn(
                    'group relative flex items-center rounded-md transition-colors',
                    isActive ? 'bg-fill-2' : 'hover:bg-fill-1',
                  )}
                >
                  <button
                    type="button"
                    onClick={() => {
                      selectConversation(conv.id);
                      navigate('/');
                      if (window.innerWidth < 768) useAppStore.getState().setSidebarOpen(false);
                    }}
                    aria-current={isActive ? 'page' : undefined}
                    className={cn(
                      'flex h-8 min-w-0 flex-1 items-center gap-2 rounded-md pr-8 pl-2.5 text-left text-sm',
                      isActive ? 'font-medium text-fg' : 'text-fg-2',
                    )}
                  >
                    {isStreaming && (
                      <span className="size-1.5 shrink-0 animate-pulse rounded-full bg-tint" aria-hidden="true" />
                    )}
                    <span className="truncate">{conv.title}</span>
                    {isStreaming && <span className="sr-only"> (responding)</span>}
                  </button>
                  <button
                    type="button"
                    onClick={() => handleDelete(conv)}
                    disabled={isStreaming}
                    aria-label={`Delete “${conv.title}”`}
                    title={isStreaming ? 'Stop generating before deleting this chat' : 'Delete chat'}
                    className={cn(
                      'absolute right-1 inline-flex size-6 items-center justify-center rounded text-fg-3 transition-opacity hover:bg-fill-2 hover:text-danger',
                      'opacity-0 group-hover:opacity-100 group-focus-within:opacity-100 focus-visible:opacity-100 [@media(hover:none)]:opacity-100',
                      'disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-fg-3',
                    )}
                  >
                    <Trash2 size={14} aria-hidden="true" />
                  </button>
                </li>
              );
            })}
          </ul>
        </section>
      ))}
    </div>
  );
}

import { useCallback } from 'react';
import { useNavigate } from 'react-router';
import { useAppStore } from '../lib/store';

/**
 * Start a new chat and show it. An empty chat is reused rather than stacking
 * up "New chat" entries in the sidebar.
 */
export function useNewChat(): () => void {
  const navigate = useNavigate();
  return useCallback(() => {
    const { messages, selectedModel, createConversation, requestComposerFocus } = useAppStore.getState();
    if (messages.length > 0) createConversation(selectedModel);
    navigate('/');
    requestComposerFocus();
  }, [navigate]);
}

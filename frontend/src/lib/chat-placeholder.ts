import type { Translate } from '@/lib/locale';

export interface ChatPlaceholderState {
  modelLoading: boolean;
  hasModel: boolean;
  deepResearch: boolean;
  /** Chat has the control tools, so it can create a team for the operator. */
  canCreateTeams: boolean;
  /** The model picker's shortcut, such as ⌘K. */
  modelShortcut: string;
}

/** The chat composer's placeholder. An example appears only when chat can carry it out. */
export function chatPlaceholder(state: ChatPlaceholderState, t: Translate): string {
  if (state.modelLoading) return t('Loading model…');
  if (!state.hasModel) return t('Choose a model to start ({1})', { 1: state.modelShortcut });
  if (state.deepResearch) return t('Ask a question to research across your data');
  if (state.canCreateTeams) return t('Message ALP, or try “Create a team to plan our next campaign”');
  return t('Message ALP');
}

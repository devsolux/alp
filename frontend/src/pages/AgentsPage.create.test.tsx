import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
  createManagedAgent: vi.fn(),
  previewCreateManagedAgent: vi.fn(),
  store: { state: { settings: { language: 'en' as string } } },
}));

vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof mocks.store.state) => unknown) => selector(mocks.store.state),
}));
vi.mock('@/lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api')>()),
  createManagedAgent: mocks.createManagedAgent,
  previewCreateManagedAgent: mocks.previewCreateManagedAgent,
}));

import { LanguageProvider } from '@/lib/i18n';
import { translator } from '@/lib/locale';
import type { AgentPlan } from '@/lib/api';
import { PlanReviewBody } from '@/components/agents/PlanReview';
import { createAgentChange, wizardCreateInput, type WizardState } from './AgentsPage';

const en = translator('en');

const wizard = (overrides: Partial<WizardState> = {}): WizardState => ({
  step: 2,
  templateId: 'research-monitor',
  templateData: null,
  name: '  Scout  ',
  instruction: ' Watch the news ',
  model: 'qwen3.5:4b',
  scheduleType: 'manual',
  scheduleValue: '',
  selectedTools: ['web_search'],
  tokenBudget: '',
  routerPolicy: '',
  memoryExtraction: 'structured_json',
  observationCompression: 'summarize',
  retrievalStrategy: 'hybrid_with_self_eval',
  taskDecomposition: 'hierarchical',
  maxTurns: 25,
  temperature: 0.3,
  ...overrides,
});

const createPlan: AgentPlan = {
  action: 'create',
  agent_id: null,
  expected_revision: null,
  name: 'Scout',
  agent_type: 'general',
  diff: { name: 'Scout', agent_type: 'general', config: { before: null, after: { tools: ['web_search'] } } },
  grants: [],
  warnings: ['The model isn’t installed'],
  affected: {},
  suggestions: {},
  digest: 'sha256:x',
  empty: false,
};

beforeEach(() => {
  mocks.createManagedAgent.mockReset();
  mocks.previewCreateManagedAgent.mockReset();
});

describe('wizardCreateInput', () => {
  it('builds the create request from the wizard, trimmed', () => {
    expect(wizardCreateInput(wizard())).toEqual({
      name: 'Scout',
      template_id: 'research-monitor',
      config: {
        schedule_type: 'manual',
        schedule_value: undefined,
        tools: ['web_search'],
        learning_enabled: false,
        memory_extraction: 'structured_json',
        observation_compression: 'summarize',
        retrieval_strategy: 'hybrid_with_self_eval',
        task_decomposition: 'hierarchical',
        max_turns: 25,
        temperature: 0.3,
        instruction: 'Watch the news',
        model: 'qwen3.5:4b',
      },
    });
  });

  it('adds a token budget only when one was entered', () => {
    expect(wizardCreateInput(wizard({ tokenBudget: '5000' }))?.config?.max_total_tokens).toBe(5000);
    expect(wizardCreateInput(wizard({ tokenBudget: '0' }))?.config).not.toHaveProperty('max_total_tokens');
  });

  it('refuses an empty name or a budget that isn’t a whole number', () => {
    expect(wizardCreateInput(wizard({ name: '   ' }))).toBeNull();
    expect(wizardCreateInput(wizard({ tokenBudget: '5k' }))).toBeNull();
  });
});

describe('createAgentChange', () => {
  it('previews the new agent first and creates it only on apply', async () => {
    const input = wizardCreateInput(wizard())!;
    mocks.previewCreateManagedAgent.mockResolvedValue(createPlan);
    const change = createAgentChange(input, en);

    await expect(change.preview(change.revision)).resolves.toBe(createPlan);
    expect(mocks.previewCreateManagedAgent).toHaveBeenCalledWith(input);
    expect(mocks.createManagedAgent).not.toHaveBeenCalled();

    await change.apply(createPlan);
    expect(mocks.createManagedAgent).toHaveBeenCalledWith(input);
  });

  it('shows the planned agent and names the action Create Agent', () => {
    const change = createAgentChange(wizardCreateInput(wizard())!, en);
    const html = renderToStaticMarkup(
      <LanguageProvider>
        <PlanReviewBody state={{ step: 'review', plan: createPlan }} change={change} onApply={() => {}} onReviewAgain={() => {}} onClose={() => {}} />
      </LanguageProvider>,
    );
    const text = html.replace(/<[^>]+>/g, '');
    expect(change.title).toBe('Create “Scout”?');
    expect(text).toContain('Create the agent “Scout”');
    expect(text).toContain('The model isn’t installed');
    expect(text).toContain('Create Agent');
  });
});

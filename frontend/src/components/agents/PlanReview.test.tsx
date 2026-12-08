import type { ComponentProps } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { afterEach, describe, expect, it, vi } from 'vitest';

const store = vi.hoisted(() => ({ state: { settings: { language: 'en' as string } } }));
vi.mock('@/lib/store', () => ({
  useAppStore: (selector: (state: typeof store.state) => unknown) => selector(store.state),
}));

import { LanguageProvider } from '@/lib/i18n';
import { translator } from '@/lib/locale';
import { ApiError, type AgentPlan } from '@/lib/api';
import { PlanReviewBody, planErrorMessage, type PlannedChange } from './PlanReview';

const noop = () => {};
const en = translator('en');

afterEach(() => {
  store.state.settings.language = 'en';
});

const plan = (extra: Partial<AgentPlan> = {}): AgentPlan => ({
  action: 'update',
  agent_id: 'a1',
  expected_revision: 3,
  name: 'Scout',
  agent_type: 'monitor',
  diff: { config: { model: { before: 'a', after: 'b' } } },
  grants: [],
  warnings: [],
  affected: {},
  suggestions: {},
  digest: 'sha256:x',
  empty: false,
  ...extra,
});

const change: PlannedChange = {
  title: 'Switch to b?',
  applyLabel: 'Switch Model',
  revision: 3,
  preview: async () => plan(),
  apply: async () => undefined,
};

function render(props: Partial<ComponentProps<typeof PlanReviewBody<AgentPlan>>>): string {
  return renderToStaticMarkup(
    <LanguageProvider>
      <MemoryRouter>
        <PlanReviewBody state={{ step: 'closed' }} change={change} onApply={noop} onReviewAgain={noop} onClose={noop} {...props} />
      </MemoryRouter>
    </LanguageProvider>,
  );
}

const textOf = (html: string) => html.replace(/<[^>]+>/g, '');
const buttons = (html: string) => [...html.matchAll(/<button([^>]*)>(.*?)<\/button>/g)].map(([, attrs, label]) => ({ attrs, label: textOf(label) }));

describe('PlanReviewBody', () => {
  it('announces the check and keeps Apply off until the plan is there', () => {
    const html = render({ state: { step: 'loading' } });
    expect(html).toContain('role="status"');
    expect(textOf(html)).toContain('Checking the change…');
    const apply = buttons(html).find((button) => button.label === 'Switch Model');
    expect(apply?.attrs).toContain('aria-disabled="true"');
  });

  it('lists what will change and names the action on the apply button', () => {
    const html = render({ state: { step: 'review', plan: plan({ warnings: ['The model isn’t installed'] }) } });
    expect(textOf(html)).toContain('What will change');
    expect(textOf(html)).toContain('Model: “a” → “b”');
    expect(html).toContain('aria-label="Warnings"');
    expect(textOf(html)).toContain('The model isn’t installed');
    expect(buttons(html).map((button) => button.label)).toEqual(['Cancel', 'Switch Model']);
    expect(buttons(html)[1].attrs).toContain('aria-disabled="false"');
  });

  it('offers only Close when nothing changes', () => {
    const html = render({ state: { step: 'review', plan: plan({ diff: {}, empty: true }) } });
    expect(textOf(html)).toContain('Nothing changes.');
    expect(buttons(html).map((button) => button.label)).toEqual(['Close']);
  });

  it('marks a destructive change', () => {
    const html = render({ state: { step: 'review', plan: plan({ action: 'archive', diff: {} }) }, change: { ...change, destructive: true, applyLabel: 'Archive Agent' } });
    const apply = buttons(html).find((button) => button.label === 'Archive Agent');
    expect(apply?.attrs).toMatch(/destructive/);
  });

  it('explains a revision conflict and offers to review again', () => {
    const html = render({ state: { step: 'conflict' } });
    expect(html).toContain('role="alert"');
    expect(textOf(html)).toContain('This agent was changed elsewhere');
    expect(buttons(html).map((button) => button.label)).toEqual(['Cancel', 'Review Again']);
  });

  it('shows a failed apply with the plan, so it can be tried again', () => {
    const html = render({ state: { step: 'error', message: 'Couldn’t reach the ALP server.', plan: plan() } });
    expect(textOf(html)).toContain('Model: “a” → “b”');
    expect(html).toMatch(/<p role="alert"[^>]*>Couldn’t reach the ALP server\.<\/p>/);
    expect(buttons(html)[1].attrs).toContain('aria-disabled="false"');
  });

  it('asks for the operator session when the server refused the change, with a link to sign in', () => {
    const html = render({
      state: { step: 'error', message: 'Sign in as the operator to do this.', plan: plan(), operator: 'signed-out' },
    });
    expect(textOf(html)).toContain('Model: “a” → “b”');
    expect(html).toMatch(/role="alert"[^>]*>.*Sign in as the operator to do this\./);
    expect(html).toMatch(/<a [^>]*href="\/settings#settings-operator"[^>]*>Sign In in Settings<\/a>/);
    // Once signed in, the same plan can be applied.
    expect(buttons(html)[1].attrs).toContain('aria-disabled="false"');
  });

  it('turns Apply off on a server that offers no operator sessions', () => {
    const html = render({
      state: {
        step: 'error',
        message: 'This server doesn’t offer operator sessions, so this can’t be changed from here.',
        plan: plan(),
        operator: 'unavailable',
      },
    });
    expect(textOf(html)).toContain('can’t be changed from here');
    expect(html).not.toContain('settings-operator');
    expect(buttons(html)[1].attrs).toContain('aria-disabled="true"');
  });

  it('keeps Cancel and Apply off while applying', () => {
    const html = render({ state: { step: 'applying', plan: plan() } });
    const [cancel, apply] = buttons(html);
    expect(cancel.attrs).toContain('disabled=""');
    expect(apply.attrs).toContain('aria-disabled="true"');
  });
});

describe('planErrorMessage', () => {
  it('words the errors a change can meet', () => {
    expect(planErrorMessage(new ApiError('x', { code: 'unreachable' }), en)).toContain('Couldn’t reach the ALP server');
    expect(planErrorMessage(new ApiError('x', { status: 409, code: 'agent_archived' }), en)).toBe('This agent is archived, so it can’t be changed.');
    expect(planErrorMessage(new ApiError('x', { status: 404, code: 'agent_not_found' }), en)).toBe('This agent no longer exists.');
    expect(planErrorMessage(new ApiError('Connect gmail first', { status: 409, code: 'connector_not_connected' }), en))
      .toBe('Connect the connector on the Connectors page first, then grant it.');
    expect(planErrorMessage(new ApiError('x', { status: 401, code: 'operator_required' }), en)).toBe('Sign in as the operator to do this.');
    expect(planErrorMessage(new ApiError('x', { status: 403, code: 'operator_unavailable' }), en))
      .toBe('This server doesn’t offer operator sessions, so this can’t be changed from here.');
    expect(planErrorMessage(new ApiError('Bad slot', { status: 422 }), en)).toBe('Bad slot');
    expect(planErrorMessage('nope', en)).toBe('Something went wrong. Try again.');
  });
});
